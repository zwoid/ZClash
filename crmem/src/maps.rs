use std::collections::HashMap;

#[derive(Clone, Debug, PartialEq)]
pub struct Region {
    pub start: u64,
    pub end: u64,
    pub perms: String,
    pub offset: u64,
    pub path: String,
}

impl Region {
    pub fn len(&self) -> u64 {
        self.end - self.start
    }
}

pub fn parse_maps(text: &str) -> Vec<Region> {
    let mut out = Vec::new();
    for line in text.lines() {
        let mut rest = line;
        let mut tok = [""; 5];
        let mut ok = true;
        for t in tok.iter_mut() {
            rest = rest.trim_start();
            if rest.is_empty() {
                ok = false;
                break;
            }
            let i = rest.find(' ').unwrap_or(rest.len());
            *t = &rest[..i];
            rest = &rest[i..];
        }
        if !ok {
            continue;
        }
        let Some((s, e)) = tok[0].split_once('-') else { continue };
        let (Ok(start), Ok(end), Ok(offset)) = (
            u64::from_str_radix(s, 16),
            u64::from_str_radix(e, 16),
            u64::from_str_radix(tok[2], 16),
        ) else {
            continue;
        };
        out.push(Region { start, end, perms: tok[1].to_string(), offset, path: rest.trim().to_string() });
    }
    out
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Mode {
    All,
    Rw,
    Native,
}

#[derive(Clone, Debug)]
pub struct Filter {
    mode: Mode,
    path_sub: Vec<String>,
    ranges: Vec<(u64, u64)>,
}

impl Filter {
    pub fn parse(s: &str) -> Result<Filter, String> {
        let mut f = Filter { mode: Mode::Rw, path_sub: Vec::new(), ranges: Vec::new() };
        for part in s.split(',').filter(|p| !p.is_empty()) {
            match part {
                "all" => f.mode = Mode::All,
                "rw" => f.mode = Mode::Rw,
                "native" => f.mode = Mode::Native,
                _ => {
                    if let Some(p) = part.strip_prefix("path:").filter(|p| !p.is_empty()) {
                        f.path_sub.push(p.to_string());
                    } else if let Some((a, b)) = part.strip_prefix("range:").and_then(|r| r.split_once('-')) {
                        match (u64::from_str_radix(a, 16), u64::from_str_radix(b, 16)) {
                            (Ok(a), Ok(b)) if a < b => f.ranges.push((a, b)),
                            _ => return Err(format!("bad address range in '{part}' (use range:<hex start>-<hex end>)")),
                        }
                    } else {
                        return Err(format!(
                            "bad region filter '{part}' (use all | rw | native | path:<substr> | range:<start>-<end>, comma separated)"
                        ));
                    }
                }
            }
        }
        Ok(f)
    }

    pub fn matches(&self, r: &Region) -> bool {
        let p = r.perms.as_bytes();
        if p.len() < 4 || p[0] != b'r' {
            return false;
        }
        if r.path.starts_with("/dev/") || r.path == "[vvar]" || r.path == "[vsyscall]" {
            return false;
        }
        let rw_private = p[1] == b'w' && p[3] == b'p';
        let ok = match self.mode {
            Mode::All => true,
            Mode::Rw => rw_private && !r.path.starts_with("[anon:dalvik-"),
            Mode::Native => {
                rw_private
                    && (r.path.is_empty()
                        || r.path == "[heap]"
                        || r.path.starts_with("[anon:scudo")
                        || r.path.starts_with("[anon:libc_malloc")
                        || r.path.starts_with("[anon:.bss")
                        || r.path.ends_with(".so"))
            }
        };
        ok && self.path_sub.iter().all(|s| r.path.contains(s.as_str()))
            && (self.ranges.is_empty() || self.ranges.iter().any(|(a, b)| r.start < *b && r.end > *a))
    }
}

pub struct Describer<'a> {
    regions: &'a [Region],
    bases: HashMap<&'a str, u64>,
}

impl<'a> Describer<'a> {
    pub fn new(regions: &'a [Region]) -> Self {
        let mut bases: HashMap<&str, u64> = HashMap::new();
        for r in regions {
            if r.path.starts_with('/') {
                let e = bases.entry(r.path.as_str()).or_insert(r.start);
                if r.start < *e {
                    *e = r.start;
                }
            }
        }
        Describer { regions, bases }
    }

    pub fn region_of(&self, addr: u64) -> Option<&'a Region> {
        let i = self.regions.partition_point(|r| r.end <= addr);
        self.regions.get(i).filter(|r| r.start <= addr)
    }

    pub fn describe(&self, addr: u64) -> String {
        match self.region_of(addr) {
            None => "unmapped".to_string(),
            Some(r) => {
                if let Some(base) = self.bases.get(r.path.as_str()) {
                    let name = r.path.rsplit('/').next().unwrap_or(&r.path);
                    format!("{}+0x{:x} {}", name, addr - base, r.perms)
                } else if r.path.is_empty() {
                    format!("anon:{:x}+0x{:x} {}", r.start, addr - r.start, r.perms)
                } else {
                    format!("{}:{:x}+0x{:x} {}", r.path, r.start, addr - r.start, r.perms)
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &str = "\
7a5a270a9000-7a5a28c80000 r-xp 00000000 08:12 655603                     /data/app/x y/lib/x86_64/libg.so
7a5a28da4000-7a5a28e4f000 rw-p 01cf3000 08:12 655603                     /data/app/x y/lib/x86_64/libg.so
7a5a30000000-7a5a30040000 rw-p 00000000 00:00 0                          [anon:scudo:primary]
7a5a31000000-7a5a31001000 ---p 00000000 00:00 0
7a5a32000000-7a5a32002000 rw-p 00000000 00:00 0
7a5a33000000-7a5a33002000 rw-s 00000000 00:05 12                         /dev/kgsl-3d0
7a5a34000000-7a5a34002000 rw-p 00000000 00:00 0                          [anon:dalvik-main space]
";

    #[test]
    fn parses_and_filters() {
        let r = parse_maps(SAMPLE);
        assert_eq!(r.len(), 7);
        assert_eq!(r[0].start, 0x7a5a270a9000);
        assert_eq!(r[1].offset, 0x01cf3000);
        assert_eq!(r[0].path, "/data/app/x y/lib/x86_64/libg.so");
        assert_eq!(r[4].path, "");

        let count = |f: &str| r.iter().filter(|x| Filter::parse(f).unwrap().matches(x)).count();
        assert_eq!(count("all"), 5);
        assert_eq!(count("rw"), 3);
        assert_eq!(count("native"), 3);
        assert_eq!(count("rw,path:libg.so"), 1);
        assert!(Filter::parse("bogus").is_err());
        assert_eq!(count("rw,range:7a5a30000000-7a5a30000001"), 1);
        assert_eq!(count("all,range:7a5a28da4000-7a5a30040000"), 2);
        assert_eq!(count("rw,range:10-20"), 0);
        assert!(Filter::parse("range:20-10").is_err());
    }

    #[test]
    fn describes_module_relative() {
        let r = parse_maps(SAMPLE);
        let d = Describer::new(&r);
        assert_eq!(d.describe(0x7a5a28da4010), "libg.so+0x1cfb010 rw-p");
        assert_eq!(d.describe(0x7a5a30000020), "[anon:scudo:primary]:7a5a30000000+0x20 rw-p");
        assert_eq!(d.describe(0x10), "unmapped");
    }
}
