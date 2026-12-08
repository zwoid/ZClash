use crate::maps::{parse_maps, Describer, Filter, Region};
use crate::mem::MemSource;
use crate::scan::{self, Session};
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::io::{BufRead, BufReader, Write};
use std::net::{Ipv4Addr, TcpListener};
use std::time::Instant;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
const MAX_READ: usize = 64 << 20;

const HELP: &str = "\
ping
target <pid | process name> [vm|mem]     select the process to read (drops all sessions)
status
maps [filter]                            filter: all | rw | native | path:<substr> (comma separated, default all)
read <addr> <len>                        raw bytes (max 64 MiB)
scan <session> new ptr [regions=FILTER] eq <value>     every 8-byte slot holding that value
list <session> [offset] [limit]          addr, value when found, live value, location
drop <session>
quit                                     stop the helper";

enum Reply {
    Text(String),
    Bin(Vec<u8>),
    Quit,
}

struct State {
    pid: Option<i32>,
    mode: &'static str,
    src: Option<Box<dyn MemSource + Send>>,
    sessions: BTreeMap<String, Session>,
}

fn parse_u64(s: &str) -> Result<u64, String> {
    let r = match s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        Some(h) => u64::from_str_radix(h, 16),
        None => s.parse(),
    };
    r.map_err(|_| format!("bad number '{s}'"))
}

fn parse_addr(s: &str) -> Result<u64, String> {
    let h = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")).unwrap_or(s);
    u64::from_str_radix(h, 16).map_err(|_| format!("bad address '{s}'"))
}

fn find_pids(name: &str) -> Vec<i32> {
    let mut out = Vec::new();
    if let Ok(dir) = std::fs::read_dir("/proc") {
        for e in dir.flatten() {
            let Some(pid) = e.file_name().to_str().and_then(|s| s.parse::<i32>().ok()) else { continue };
            let Ok(cmd) = std::fs::read(format!("/proc/{pid}/cmdline")) else { continue };
            let first = cmd.split(|b| *b == 0).next().unwrap_or(&[]);
            if first == name.as_bytes() {
                out.push(pid);
            }
        }
    }
    out.sort();
    out
}

#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
fn open_reader(pid: i32, want: Option<&str>, probe_addr: u64) -> Result<(Box<dyn MemSource + Send>, &'static str), String> {
    use crate::mem::linux::{ProcMemReader, VmReader};
    let mut why = String::new();
    if want != Some("mem") {
        let r = VmReader { pid };
        match r.probe(probe_addr) {
            Ok(()) => return Ok((Box::new(r), "process_vm_readv")),
            Err(e) => why = format!("process_vm_readv failed (errno {e})"),
        }
        if want == Some("vm") {
            return Err(why);
        }
    }
    match ProcMemReader::open(pid) {
        Ok(r) => {
            let mut b = [0u8; 8];
            if r.read(probe_addr, &mut b) == 8 {
                Ok((Box::new(r), "/proc/pid/mem"))
            } else {
                Err(format!("{why}; /proc/{pid}/mem opened but the probe read failed"))
            }
        }
        Err(e) => Err(format!("{why}; cannot open /proc/{pid}/mem read-only: {e}")),
    }
}

#[cfg(not(all(target_os = "linux", target_arch = "x86_64")))]
fn open_reader(_pid: i32, _want: Option<&str>, _probe: u64) -> Result<(Box<dyn MemSource + Send>, &'static str), String> {
    Err("this build has no memory back end (x86_64 Linux/Android only)".into())
}

impl State {
    fn regions(&self) -> Result<Vec<Region>, String> {
        let pid = self.pid.ok_or("no target selected (use: target <pid|name>)")?;
        let text = std::fs::read_to_string(format!("/proc/{pid}/maps"))
            .map_err(|e| format!("cannot read /proc/{pid}/maps ({e}); target process is gone?"))?;
        let r = parse_maps(&text);
        if r.is_empty() {
            return Err(format!("/proc/{pid}/maps is empty; target process is gone?"));
        }
        Ok(r)
    }

    fn src(&self) -> Result<&dyn MemSource, String> {
        match self.src.as_deref() {
            Some(m) => Ok(m),
            None => Err("no target selected (use: target <pid|name>)".to_string()),
        }
    }

    fn handle(&mut self, line: &str) -> Result<Reply, String> {
        let a: Vec<&str> = line.split_whitespace().collect();
        if a.is_empty() {
            return Err("empty command".to_string());
        }
        match a[0] {
            "ping" => Ok(Reply::Text(format!("crmem {VERSION} read-only"))),
            "help" => Ok(Reply::Text(HELP.to_string())),
            "quit" => Ok(Reply::Quit),
            "target" => self.cmd_target(&a[1..]),
            "status" => self.cmd_status(),
            "maps" => self.cmd_maps(a.get(1).copied().unwrap_or("all")),
            "read" => self.cmd_read(&a[1..]),
            "scan" => self.cmd_scan(&a[1..]),
            "list" => self.cmd_list(&a[1..]),
            "drop" => {
                let name = a.get(1).ok_or("usage: drop <session>")?;
                match self.sessions.remove(*name) {
                    Some(_) => Ok(Reply::Text(format!("dropped {name}"))),
                    None => Err(format!("no session '{name}'")),
                }
            }
            other => Err(format!("unknown command '{other}' (try: help)")),
        }
    }

    fn cmd_target(&mut self, a: &[&str]) -> Result<Reply, String> {
        let who = a.first().ok_or("usage: target <pid | process name> [vm|mem]")?;
        let want = a.get(1).copied();
        if let Some(w) = want {
            if w != "vm" && w != "mem" {
                return Err("back end must be 'vm' (process_vm_readv) or 'mem' (/proc/pid/mem)".into());
            }
        }
        let mut note = String::new();
        let pid = match who.parse::<i32>() {
            Ok(p) => p,
            Err(_) => {
                let pids = find_pids(who);
                match pids.len() {
                    0 => return Err(format!("no process named '{who}'")),
                    1 => pids[0],
                    _ => {
                        note = format!(" (several matches {pids:?}, using the lowest)");
                        pids[0]
                    }
                }
            }
        };
        self.pid = Some(pid);
        self.src = None;
        self.sessions.clear();
        let regions = match self.regions() {
            Ok(r) => r,
            Err(e) => {
                self.pid = None;
                return Err(e);
            }
        };
        let all = Filter::parse("all").unwrap();
        let probe = regions.iter().find(|r| all.matches(r)).map(|r| r.start).ok_or("target has no readable regions")?;
        match open_reader(pid, want, probe) {
            Ok((src, mode)) => {
                self.src = Some(src);
                self.mode = mode;
                Ok(Reply::Text(format!("pid={pid} backend={mode} regions={}{note}", regions.len())))
            }
            Err(e) => {
                self.pid = None;
                Err(e)
            }
        }
    }

    fn cmd_status(&self) -> Result<Reply, String> {
        let mut s = String::new();
        match self.pid {
            Some(pid) => {
                let alive = std::path::Path::new(&format!("/proc/{pid}/maps")).exists();
                let _ = writeln!(s, "target pid={pid} backend={} alive={alive}", self.mode);
            }
            None => s.push_str("target none\n"),
        }
        for (name, x) in &self.sessions {
            let _ = writeln!(
                s,
                "session {name} type=u64 align=8 regions={} count={}",
                x.filter,
                x.addrs.len()
            );
        }
        Ok(Reply::Text(s))
    }

    fn cmd_maps(&self, filter: &str) -> Result<Reply, String> {
        let f = Filter::parse(filter)?;
        let mut s = String::new();
        for r in self.regions()?.iter().filter(|r| f.matches(r)) {
            let _ = writeln!(s, "{:x} {:x} {} {:x} {} {}", r.start, r.end, r.perms, r.offset, r.len(), r.path);
        }
        Ok(Reply::Text(s))
    }

    fn cmd_read(&self, a: &[&str]) -> Result<Reply, String> {
        if a.len() != 2 {
            return Err("usage: read <addr hex> <len>".into());
        }
        let addr = parse_addr(a[0])?;
        let len = parse_u64(a[1])? as usize;
        if len > MAX_READ {
            return Err(format!("read is limited to {MAX_READ} bytes per request"));
        }
        let mut buf = vec![0u8; len];
        let n = self.src()?.read(addr, &mut buf);
        buf.truncate(n);
        Ok(Reply::Bin(buf))
    }

    fn cmd_scan(&mut self, a: &[&str]) -> Result<Reply, String> {
        const USAGE: &str = "usage: scan <session> new ptr [regions=FILTER] eq <value>";
        if a.len() < 5 || a[1] != "new" || a[2] != "ptr" {
            return Err(USAGE.into());
        }
        let name = a[0].to_string();
        let t0 = Instant::now();
        let mut filter = "rw".to_string();
        let mut i = 3;
        while let Some((k, v)) = a.get(i).and_then(|t| t.split_once('=')) {
            match k {
                "regions" => filter = v.to_string(),
                _ => return Err(format!("unknown option '{k}='")),
            }
            i += 1;
        }
        if a.get(i) != Some(&"eq") {
            return Err(USAGE.into());
        }
        let value = scan::parse_value(a.get(i + 1).ok_or(USAGE)?)?;
        let f = Filter::parse(&filter)?;
        let regions: Vec<Region> = self.regions()?.into_iter().filter(|r| f.matches(r)).collect();
        self.sessions.remove(&name);
        let sess = scan::find(self.src()?, &regions, value, &filter);
        let msg = format!("count={} regions_scanned={} ms={}", sess.addrs.len(), regions.len(), t0.elapsed().as_millis());
        self.sessions.insert(name, sess);
        Ok(Reply::Text(msg))
    }

    fn cmd_list(&self, a: &[&str]) -> Result<Reply, String> {
        let name = a.first().ok_or("usage: list <session> [offset] [limit]")?;
        let sess = self.sessions.get(*name).ok_or_else(|| format!("no session '{name}'"))?;
        let offset = a.get(1).map(|s| parse_u64(s)).transpose()?.unwrap_or(0);
        let limit = a.get(2).map(|s| parse_u64(s)).transpose()?.unwrap_or(50).min(100_000) as usize;
        let regions = self.regions()?;
        let d = Describer::new(&regions);
        let mut s = String::new();
        for h in scan::list(self.src()?, sess, offset, limit) {
            let _ = writeln!(s, "{:x} {} {} {}", h.addr, h.stored, h.live.as_deref().unwrap_or("?"), d.describe(h.addr));
        }
        Ok(Reply::Text(s))
    }
}

fn send(w: &mut impl Write, tag: &str, payload: &[u8]) -> std::io::Result<()> {
    w.write_all(format!("{tag} {}\n", payload.len()).as_bytes())?;
    w.write_all(payload)?;
    w.flush()
}

pub fn serve(port: u16) -> std::io::Result<()> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port))?;
    println!("crmem {VERSION} (read-only) listening on 127.0.0.1:{port}");
    let state = std::sync::Arc::new(std::sync::Mutex::new(State {
        pid: None,
        mode: "none",
        src: None,
        sessions: BTreeMap::new(),
    }));
    for conn in listener.incoming() {
        let Ok(stream) = conn else { continue };
        let state = state.clone();
        std::thread::spawn(move || {
            let _ = stream.set_nodelay(true);
            let Ok(rd) = stream.try_clone() else { return };
            let mut reader = BufReader::new(rd);
            let mut w = stream;
            let mut line = String::new();
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {}
                }
                let cmd = line.trim();
                if cmd.is_empty() {
                    continue;
                }
                let result = {
                    let mut st = state.lock().unwrap_or_else(|e| e.into_inner());
                    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| st.handle(cmd)))
                        .unwrap_or_else(|_| Err("internal error while handling the command (see helper log)".to_string()))
                };
                let sent = match result {
                    Ok(Reply::Quit) => {
                        let _ = send(&mut w, "OK", b"bye");
                        std::process::exit(0);
                    }
                    Ok(Reply::Text(s)) => send(&mut w, "OK", s.as_bytes()),
                    Ok(Reply::Bin(b)) => send(&mut w, "OK", &b),
                    Err(e) => send(&mut w, "ERR", e.as_bytes()),
                };
                if sent.is_err() {
                    break;
                }
            }
        });
    }
    Ok(())
}
