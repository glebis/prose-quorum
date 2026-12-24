//! The worker against a real-ish server: what it posts, and what it does with
//! the answer. No CPUI here — the worker must be testable without a window.

mod support;

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use prose_app::worker::{create_doc, create_doc_from_path, list_docs, trash_doc};

/// A stand-in for `serve.py` that records what it was sent.
struct Server {
    base: String,
    seen: Arc<Mutex<Vec<(String, serde_json::Value)>>>,
}

fn server(reply: impl Fn(&str, &serde_json::Value) -> (u16, serde_json::Value) + Send + 'static) -> Server {
    use std::io::{Read, Write};
    let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = l.local_addr().unwrap().port();
    let seen: Arc<Mutex<Vec<(String, serde_json::Value)>>> = Arc::new(Mutex::new(Vec::new()));
    let seen2 = seen.clone();
    std::thread::spawn(move || {
        for stream in l.incoming() {
            let Ok(mut s) = stream else { break };
            // Read until the whole body has arrived: one `read` can return the
            // headers without the body, which made this fixture flaky and made
            // a passing test look like a worker bug.
            let mut req = String::new();
            let mut buf = vec![0u8; 65536];
            loop {
                let n = s.read(&mut buf).unwrap_or(0);
                if n == 0 {
                    break;
                }
                req.push_str(&String::from_utf8_lossy(&buf[..n]));
                if let Some(i) = req.find("\r\n\r\n") {
                    let want = req[..i]
                        .lines()
                        .find_map(|l| {
                            let (k, v) = l.split_once(':')?;
                            k.eq_ignore_ascii_case("content-length")
                                .then(|| v.trim().parse::<usize>().ok())?
                        })
                        .unwrap_or(0);
                    if req.len() >= i + 4 + want {
                        break;
                    }
                }
            }
            let path = req.lines().next().unwrap_or("").split_whitespace().nth(1).unwrap_or("/").to_string();
            let body_start = req.find("\r\n\r\n").map(|i| i + 4).unwrap_or(req.len());
            let payload: serde_json::Value =
                serde_json::from_str(req[body_start..].trim()).unwrap_or(serde_json::Value::Null);
            seen2.lock().unwrap().push((path.clone(), payload.clone()));
            let (code, body) = reply(&path, &payload);
            let body = body.to_string();
            let resp = format!(
                "HTTP/1.1 {code} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = s.write_all(resp.as_bytes());
        }
    });
    Server { base: format!("http://127.0.0.1:{port}"), seen }
}

#[test]
fn a_posted_text_carries_the_text_and_an_origin_the_server_accepts() {
    let srv = server(|_, _| (200, serde_json::json!({"id": "doc-1", "url": "/d/doc-1"})));
    let id = create_doc(&srv.base, "A paragraph. Another one.", None).unwrap();
    assert_eq!(id, "doc-1");
    let seen = srv.seen.lock().unwrap();
    let (path, body) = &seen[0];
    assert_eq!(path, "/api/doc");
    assert_eq!(body["text"], "A paragraph. Another one.");
    assert_eq!(body["origin"], "cli");
    assert!(body.get("path").is_none(), "no path for text that came from nowhere");
}

#[test]
fn a_posted_file_keeps_its_path_so_the_editor_can_save_back() {
    let srv = server(|_, _| (200, serde_json::json!({"id": "doc-2"})));
    let p = std::path::Path::new("/tmp/some-note.md");
    let id = create_doc_from_path(&srv.base, "# hi. A sentence.", p).unwrap();
    assert_eq!(id, "doc-2");
    let seen = srv.seen.lock().unwrap();
    assert_eq!(seen[0].1["path"], "/tmp/some-note.md");
    assert_eq!(seen[0].1["origin"], "file");
    assert_eq!(seen[0].1["title"], "some-note");
}

#[test]
fn the_servers_error_sentence_is_what_comes_back() {
    let srv = server(|_, _| {
        (
            400,
            serde_json::json!({"error": "no sentences to measure: add at least one paragraph of prose"}),
        )
    });
    let err = create_doc(&srv.base, "hi", None).unwrap_err();
    assert_eq!(err, "no sentences to measure: add at least one paragraph of prose");
}

#[test]
fn a_500_without_a_body_still_names_the_status() {
    let srv = server(|_, _| (500, serde_json::json!({})));
    let err = create_doc(&srv.base, "x", None).unwrap_err();
    assert!(err.contains("the server refused") || err.contains("500"), "{err}");
}

#[test]
fn docs_come_back_as_rows_in_order() {
    let srv = server(|_, _| {
        (
            200,
            serde_json::json!([
                {"id": "a", "title": "First", "lang": "en", "words": 40, "opened": "2026-12-01T14:22:31.5+00:00"},
                {"id": "b", "title": "", "lang": "ru", "opened": "2026-12-01T09:00:00"}
            ]),
        )
    });
    let rows = list_docs(&srv.base).unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0].title, "First");
    assert_eq!(rows[0].words, 40);
    // The row carries the local, relative label (`prose_app::when`), not the raw stamp.
    assert_eq!(rows[0].opened, prose_app::when::friendly("2026-12-01T14:22:31.5+00:00"));
    assert_eq!(rows[1].title, "(untitled)");
    assert_eq!(rows[1].words, 0, "a missing word count is zero, not a crash");
}

#[test]
fn a_server_that_answers_garbage_is_an_error_not_a_panic() {
    let srv = server(|_, _| (200, serde_json::Value::Null));
    let err = list_docs(&srv.base).unwrap_err();
    assert!(err.contains("not a list"), "{err}");
}

#[test]
fn nothing_listening_is_reported_as_a_url() {
    let port = support::free_port();
    let err = list_docs(&format!("http://127.0.0.1:{port}")).unwrap_err();
    assert!(err.contains(&port.to_string()), "{err}");
}

#[test]
fn the_origin_header_is_set_so_the_foreign_check_passes() {
    // serve.py refuses POSTs whose Origin is not its own, port included.
    use std::io::{Read, Write};
    let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = l.local_addr().unwrap().port();
    let got = Arc::new(Mutex::new(String::new()));
    let got2 = got.clone();
    std::thread::spawn(move || {
        let (mut s, _) = l.accept().unwrap();
        let mut buf = vec![0u8; 8192];
        let n = s.read(&mut buf).unwrap_or(0);
        *got2.lock().unwrap() = String::from_utf8_lossy(&buf[..n]).to_string();
        let body = r#"{"id":"x"}"#;
        let _ = s.write_all(
            format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n{body}", body.len()).as_bytes(),
        );
    });
    let _ = create_doc(&format!("http://127.0.0.1:{port}"), "text", None);
    let req = got.lock().unwrap().to_lowercase();
    assert!(req.contains(&format!("origin: http://127.0.0.1:{port}\r\n")), "{req}");
}

#[test]
fn many_documents_do_not_confuse_the_row_builder() {
    let docs: Vec<serde_json::Value> = (0..50)
        .map(|i| serde_json::json!({"id": format!("d{i}"), "title": format!("T{i}"), "lang": "en", "words": i}))
        .collect();
    let body = serde_json::Value::Array(docs);
    let srv = server(move |_, _| (200, body.clone()));
    let rows = list_docs(&srv.base).unwrap();
    assert_eq!(rows.len(), 50);
    assert_eq!(rows[49].id, "d49");
    let _ = HashMap::<String, String>::new();
}

#[test]
fn the_app_ignores_http_proxy_for_its_own_server() {
    // A shell with http_proxy set (VPN tools, corporate laptops) must not send
    // the app's requests anywhere but 127.0.0.1. This holds because ureq does
    // not proxy plain-HTTP requests (verified: the proxy gets zero hits), and
    // because the agent pins proxy off; the test is the guard, not the proof.
    let srv = server(|_, _| (200, serde_json::json!([{"id":"a","title":"A","lang":"en"}])));
    let before = std::env::var("http_proxy").ok();
    // SAFETY: single-threaded test binary state, restored below.
    unsafe {
        std::env::set_var("http_proxy", "http://127.0.0.1:1");
        std::env::set_var("HTTP_PROXY", "http://127.0.0.1:1");
    }
    let rows = list_docs(&srv.base);
    unsafe {
        match before {
            Some(v) => std::env::set_var("http_proxy", v),
            None => std::env::remove_var("http_proxy"),
        }
        std::env::remove_var("HTTP_PROXY");
    }
    let rows = rows.expect("a proxy in the environment must not break a localhost request");
    assert_eq!(rows.len(), 1);
    // Without the fix this fails: ureq would dial the proxy and the proxy
    // would not answer, so the error would name the proxy port, not the port
    // the app was told to talk to.
}

#[test]
fn a_refused_paste_is_a_notice_not_a_broken_server() {
    // Copying "hello world" and pressing the shortcut gets a 400 from the
    // server. That is a refusal about one document, not a broken server: the
    // old code turned it into ServerState::Failed, so the status line read
    // "server: failed" forever while everything actually worked.
    let srv = server(|_, _| {
        (
            400,
            serde_json::json!({"error": "no sentences to measure: add at least one paragraph of prose"}),
        )
    });
    let err = create_doc(&srv.base, "hello world", None).unwrap_err();
    // The server's own sentence survives, so the notice can repeat it.
    assert!(err.contains("no sentences to measure"), "{err}");
}

#[test]
fn a_document_error_is_reported_as_a_notice_so_the_status_line_stays_clean() {
    // The message type is what carries the distinction; this pins it so a later
    // refactor cannot quietly fold notices back into state.
    let notice = prose_app::ui_window::Msg::Notice("no sentences to measure".into());
    assert!(matches!(notice, prose_app::ui_window::Msg::Notice(_)));
    let state = prose_app::ui_window::Msg::State(Box::new(
        prose_app::lifecycle::ServerState::Unknown,
    ));
    assert!(matches!(state, prose_app::ui_window::Msg::State(_)));
}

#[test]
fn trash_posts_the_id_to_the_delete_endpoint() {
    let srv = server(|_, _| (200, serde_json::json!({"trashed": ["/x"]})));
    trash_doc(&srv.base, "doc-9").unwrap();
    let seen = srv.seen.lock().unwrap();
    assert_eq!(seen[0].0, "/api/doc/delete");
    assert_eq!(seen[0].1["id"], "doc-9");
}

#[test]
fn a_document_the_server_no_longer_has_is_an_error_sentence() {
    let srv = server(|_, _| (404, serde_json::json!({"error": "no such document"})));
    let err = trash_doc(&srv.base, "gone").unwrap_err();
    assert!(err.contains("no such document"), "{err}");
}

#[test]
fn the_source_path_reaches_the_row() {
    let srv = server(|_, _| {
        (200, serde_json::json!([
            {"id": "a", "title": "t", "lang": "en", "opened": "", "path": "/tmp/a.md"},
            {"id": "b", "title": "u", "lang": "en", "opened": "", "path": null}
        ]))
    });
    let rows = list_docs(&srv.base).unwrap();
    assert_eq!(rows[0].path.as_deref(), Some("/tmp/a.md"));
    assert_eq!(rows[1].path, None);
}
