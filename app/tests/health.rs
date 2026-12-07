use std::io::{Read, Write};
use std::net::TcpListener;
use std::time::Duration;

use prose_app::server::{health, ServerError};

fn serve_once(body: &'static str) -> String {
    let l = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = l.local_addr().unwrap();
    std::thread::spawn(move || {
        let (mut s, _) = l.accept().unwrap();
        let mut buf = [0u8; 1024];
        let _ = s.read(&mut buf);
        let resp = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{}",
            body.len(),
            body
        );
        s.write_all(resp.as_bytes()).unwrap();
    });
    format!("http://{}", addr)
}

#[test]
fn parses_health() {
    let base = serve_once(r#"{"root":"/repo","pid":42,"started":1.5,"code_mtime":99.0}"#);
    let h = health(&base, Duration::from_secs(2)).unwrap();
    assert_eq!(h.root, std::path::Path::new("/repo"));
    assert_eq!(h.pid, 42);
    assert_eq!(h.started, 1.5);
}

#[test]
fn closed_port_is_unreachable() {
    let l = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = l.local_addr().unwrap();
    drop(l);
    match health(&format!("http://{}", addr), Duration::from_millis(300)) {
        Err(ServerError::Unreachable) => {}
        other => panic!("expected Unreachable, got {:?}", other.map(|h| h.pid)),
    }
}
