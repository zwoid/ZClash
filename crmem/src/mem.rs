pub const PAGE: usize = 4096;

pub trait MemSource {
    fn read(&self, addr: u64, buf: &mut [u8]) -> usize;
}

pub fn read_range(src: &dyn MemSource, addr: u64, len: usize) -> (Vec<u8>, Vec<bool>) {
    assert!(addr % PAGE as u64 == 0 && len % PAGE == 0, "read_range needs page-aligned input");
    const CHUNK: usize = 1 << 20;
    let mut data = vec![0u8; len];
    let mut valid = vec![false; len / PAGE];
    let mut off = 0;
    while off < len {
        let n = CHUNK.min(len - off);
        let got = src.read(addr + off as u64, &mut data[off..off + n]);
        if got == n {
            valid[off / PAGE..(off + n) / PAGE].fill(true);
        } else {
            let mut o = off;
            while o < off + n {
                if src.read(addr + o as u64, &mut data[o..o + PAGE]) == PAGE {
                    valid[o / PAGE] = true;
                } else {
                    data[o..o + PAGE].fill(0);
                }
                o += PAGE;
            }
        }
        off += n;
    }
    (data, valid)
}

#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
pub mod linux {
    use super::MemSource;
    use std::arch::asm;
    use std::fs::File;
    use std::os::unix::fs::FileExt;

    #[repr(C)]
    struct IoVec {
        base: *mut u8,
        len: usize,
    }

    const SYS_PROCESS_VM_READV: isize = 310;

    pub struct VmReader {
        pub pid: i32,
    }

    impl VmReader {
        fn readv(&self, addr: u64, buf: &mut [u8]) -> isize {
            let local = IoVec { base: buf.as_mut_ptr(), len: buf.len() };
            let remote = IoVec { base: addr as *mut u8, len: buf.len() };
            let ret: isize;
            unsafe {
                asm!(
                    "syscall",
                    inlateout("rax") SYS_PROCESS_VM_READV => ret,
                    in("rdi") self.pid as isize,
                    in("rsi") &local as *const IoVec,
                    in("rdx") 1usize,
                    in("r10") &remote as *const IoVec,
                    in("r8") 1usize,
                    in("r9") 0usize,
                    lateout("rcx") _,
                    lateout("r11") _,
                    options(nostack),
                );
            }
            ret
        }

        pub fn probe(&self, addr: u64) -> Result<(), i32> {
            let mut b = [0u8; 8];
            let r = self.readv(addr, &mut b);
            if r == 8 {
                Ok(())
            } else {
                Err(if r < 0 { (-r) as i32 } else { 0 })
            }
        }
    }

    impl MemSource for VmReader {
        fn read(&self, addr: u64, buf: &mut [u8]) -> usize {
            let mut done = 0;
            while done < buf.len() {
                let r = self.readv(addr + done as u64, &mut buf[done..]);
                if r <= 0 {
                    break;
                }
                done += r as usize;
            }
            done
        }
    }

    pub struct ProcMemReader {
        file: File,
    }

    impl ProcMemReader {
        pub fn open(pid: i32) -> std::io::Result<Self> {
            Ok(ProcMemReader { file: File::open(format!("/proc/{pid}/mem"))? })
        }
    }

    impl MemSource for ProcMemReader {
        fn read(&self, addr: u64, buf: &mut [u8]) -> usize {
            let mut done = 0;
            while done < buf.len() {
                match self.file.read_at(&mut buf[done..], addr + done as u64) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => done += n,
                }
            }
            done
        }
    }
}

#[cfg(test)]
pub mod fake {
    use super::{MemSource, PAGE};
    use std::cell::RefCell;
    use std::collections::HashSet;

    pub struct FakeMem {
        pub base: u64,
        pub data: RefCell<Vec<u8>>,
        pub unreadable_pages: RefCell<HashSet<usize>>,
    }

    impl FakeMem {
        pub fn new(base: u64, pages: usize) -> Self {
            FakeMem { base, data: RefCell::new(vec![0; pages * PAGE]), unreadable_pages: RefCell::new(HashSet::new()) }
        }
        pub fn put(&self, addr: u64, bytes: &[u8]) {
            let o = (addr - self.base) as usize;
            self.data.borrow_mut()[o..o + bytes.len()].copy_from_slice(bytes);
        }
    }

    impl MemSource for FakeMem {
        fn read(&self, addr: u64, buf: &mut [u8]) -> usize {
            let data = self.data.borrow();
            let bad = self.unreadable_pages.borrow();
            let mut done = 0;
            while done < buf.len() {
                let a = addr + done as u64;
                if a < self.base || a >= self.base + data.len() as u64 {
                    break;
                }
                let o = (a - self.base) as usize;
                if bad.contains(&(o / PAGE)) {
                    break;
                }
                let n = (PAGE - o % PAGE).min(buf.len() - done);
                buf[done..done + n].copy_from_slice(&data[o..o + n]);
                done += n;
            }
            done
        }
    }
}
