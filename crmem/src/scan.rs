use crate::maps::Region;
use crate::mem::{read_range, MemSource, PAGE};

const SLOT: usize = 8;

pub struct Session {
    pub value: u64,
    pub addrs: Vec<u64>,
    pub filter: String,
}

pub fn parse_value(s: &str) -> Result<u64, String> {
    let r = match s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        Some(h) => u64::from_str_radix(h, 16),
        None => s.parse(),
    };
    r.map_err(|_| format!("cannot parse value '{s}'"))
}

pub fn find(src: &dyn MemSource, regions: &[Region], value: u64, filter: &str) -> Session {
    let want = value.to_le_bytes();
    let mut addrs = Vec::new();
    for r in regions {
        let len = r.len() as usize;
        if len == 0 || len % PAGE != 0 || r.start % PAGE as u64 != 0 {
            continue;
        }
        let (data, valid) = read_range(src, r.start, len);
        for (p, ok) in valid.iter().enumerate() {
            if !*ok {
                continue;
            }
            let page = &data[p * PAGE..(p + 1) * PAGE];
            for (i, slot) in page.chunks_exact(SLOT).enumerate() {
                if slot == want {
                    addrs.push(r.start + (p * PAGE + i * SLOT) as u64);
                }
            }
        }
    }
    Session { value, addrs, filter: filter.to_string() }
}

pub struct Hit {
    pub addr: u64,
    pub stored: String,
    pub live: Option<String>,
}

pub fn list(src: &dyn MemSource, sess: &Session, offset: u64, limit: usize) -> Vec<Hit> {
    sess.addrs
        .iter()
        .skip(offset as usize)
        .take(limit)
        .map(|&addr| {
            let mut buf = [0u8; SLOT];
            let live = (src.read(addr, &mut buf) == SLOT).then(|| u64::from_le_bytes(buf).to_string());
            Hit { addr, stored: sess.value.to_string(), live }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mem::fake::FakeMem;

    const BASE: u64 = 0x7000_0000_0000;

    fn region(pages: usize) -> Vec<Region> {
        vec![Region { start: BASE, end: BASE + (pages * PAGE) as u64, perms: "rw-p".into(), offset: 0, path: String::new() }]
    }

    #[test]
    fn finds_aligned_slots_only() {
        let m = FakeMem::new(BASE, 2);
        m.put(BASE + 0x40, &77u64.to_le_bytes());
        m.put(BASE + 0x1ff8, &77u64.to_le_bytes());
        m.put(BASE + 0x104, &77u64.to_le_bytes());
        let s = find(&m, &region(2), 77, "rw");
        assert_eq!(s.addrs, vec![BASE + 0x40, BASE + 0x1ff8]);
    }

    #[test]
    fn unreadable_pages_are_skipped_not_fatal() {
        let m = FakeMem::new(BASE, 4);
        m.unreadable_pages.borrow_mut().insert(1);
        m.put(BASE + 0x1000, &77u64.to_le_bytes());
        m.put(BASE + 0x3008, &77u64.to_le_bytes());
        let s = find(&m, &region(4), 77, "rw");
        assert_eq!(s.addrs, vec![BASE + 0x3008]);
    }

    #[test]
    fn list_shows_stored_and_live() {
        let m = FakeMem::new(BASE, 1);
        m.put(BASE + 0x10, &0x1234u64.to_le_bytes());
        let s = find(&m, &region(1), parse_value("0x1234").unwrap(), "rw");
        m.put(BASE + 0x10, &5u64.to_le_bytes());
        let h = list(&m, &s, 0, 10);
        assert_eq!((h[0].addr, h[0].stored.as_str(), h[0].live.as_deref()), (BASE + 0x10, "4660", Some("5")));
        assert!(list(&m, &s, 1, 10).is_empty());
    }
}
