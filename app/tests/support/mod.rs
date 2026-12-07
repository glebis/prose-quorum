//! Test-only helpers: a fake `serve.py` that answers one health document, and
//! a temp directory that cleans up after itself.

#![allow(dead_code)]

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};

pub struct FakeServer {
    pub port: u16,
    pub hits: &'static AtomicUsize,
}

impl FakeServer {
    pub fn base(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }
}

/// Answers every request on a fresh port with the given health JSON.
pub fn fake_server(body: serde_json::Value) -> FakeServer {
    let l = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = l.local_addr().unwrap().port();
    let hits: &'static AtomicUsize = Box::leak(Box::new(AtomicUsize::new(0)));
    let body: &'static str = Box::leak(body.to_string().into_boxed_str());
    std::thread::spawn(move || {
        for stream in l.incoming() {
            let Ok(mut s) = stream else { break };
            hits.fetch_add(1, Ordering::SeqCst);
            std::thread::spawn(move || answer(&mut s, body));
        }
    });
    FakeServer { port, hits }
}

fn answer(s: &mut TcpStream, body: &str) {
    let mut buf = [0u8; 2048];
    let _ = s.read(&mut buf);
    let resp = format!(
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        body.len(),
        body
    );
    let _ = s.write_all(resp.as_bytes());
}

/// A canned HTTP response, for tests that need to look at one.
pub fn serve_body(path: &str) -> String {
    format!("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{{}} /* {path} */")
}

pub fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()
}

pub fn set_mtime(path: &Path, secs: f64) {
    let t = std::time::UNIX_EPOCH + std::time::Duration::from_secs_f64(secs);
    let ft = filetime_from(t);
    std::fs::OpenOptions::new()
        .write(true)
        .open(path)
        .unwrap();
    set_times(path, ft);
}

// `std` can read mtimes but not set them, and adding `filetime` for tests only
// is not worth a dependency: shell out to touch -t, which macOS has.
fn filetime_from(t: std::time::SystemTime) -> String {
    let secs = t
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    // 1970-01-01 + secs, in the touch(1) [[CC]YY]MMDDhhmm[.SS] form, UTC.
    let days = secs / 86_400;
    let rem = secs % 86_400;
    let (y, m, d) = civil_from_days(days as i64);
    format!(
        "{:04}{:02}{:02}{:02}{:02}.{:02}",
        y,
        m,
        d,
        rem / 3_600,
        (rem % 3_600) / 60,
        rem % 60
    )
}

fn set_times(path: &Path, stamp: String) {
    // TZ=UTC so the stamp means the same instant regardless of the machine.
    let status = std::process::Command::new("/usr/bin/env")
        .args(["TZ=UTC", "touch", "-t", &stamp])
        .arg(path)
        .status()
        .unwrap();
    assert!(status.success(), "could not set mtime on {}", path.display());
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

pub fn set_mode(path: &Path, mode: u32) {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode)).unwrap();
}

/// Stops a server a test started through the app's detached spawn, which
/// outlives the test process unless something kills it. The server writes its
/// pid to `pidfile`; dropping the reaper (also on panic) sends it SIGTERM.
/// Declare it after the temp dir so it drops first, while the pidfile exists.
pub struct Reaper(std::path::PathBuf);

impl Reaper {
    pub fn new(pidfile: std::path::PathBuf) -> Self {
        Reaper(pidfile)
    }
}

impl Drop for Reaper {
    fn drop(&mut self) {
        let Ok(pid) = std::fs::read_to_string(&self.0) else { return };
        let pid = pid.trim();
        if pid.parse::<u32>().is_ok() {
            let _ = std::process::Command::new("/bin/kill").arg(pid).status();
        }
    }
}

pub mod tempdir {
    use std::path::{Path, PathBuf};
    use std::sync::atomic::{AtomicUsize, Ordering};

    static N: AtomicUsize = AtomicUsize::new(0);

    pub struct Dir(PathBuf);

    impl Dir {
        pub fn new(tag: &str) -> Self {
            let n = N.fetch_add(1, Ordering::SeqCst);
            let p = std::env::temp_dir().join(format!(
                "prose-app-test-{tag}-{}-{n}",
                std::process::id()
            ));
            let _ = std::fs::remove_dir_all(&p);
            std::fs::create_dir_all(&p).unwrap();
            Dir(p)
        }

        pub fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }
}
