//! The worker: the only thread that talks HTTP. The window never blocks on the
//! network, and the worker never touches CPUI state — it sends messages and
//! wakes the window, which is what `cpui::Waker` is for.

use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use cpui::Waker;

use crate::intent::{open_doc_url, Intent};
use crate::lifecycle::{self, Config, ServerState};
use crate::state::DocRow;
use crate::ui_window::{CheckMsg, Msg};

const HTTP_TIMEOUT: Duration = Duration::from_secs(20);
/// `ensure_running` blocks up to 5s; leave room to read the result.
const START_TIMEOUT: Duration = Duration::from_secs(8);
/// Structural rarity runs three model extraction passes on a new text; the
/// server's own cap per pass is ten minutes, but a person waiting at a panel
/// is not, so the panel gives up after five.
const SHAPE_TIMEOUT: Duration = Duration::from_secs(300);

/// The window puts its own waker here on the first frame, because a waker can
/// only come from `ui.waker()` — and until then the worker has nothing to wake.
pub type WakerSlot = Arc<Mutex<Option<Waker>>>;

pub fn waker_slot() -> WakerSlot {
    Arc::new(Mutex::new(None))
}

/// Public so the tray, the hotkey and the open-URL handler can wake the window
/// without owning the slot themselves.
pub fn wake_slot(slot: &WakerSlot) {
    wake(slot)
}

fn wake(slot: &WakerSlot) {
    if let Some(w) = slot.lock().ok().and_then(|g| g.clone()) {
        w.wake();
    }
}

/// Blocks on `rx` until the window drops its sender, then returns.
pub fn run(rx: Receiver<Msg>, tx: Sender<Msg>, waker: WakerSlot, config: Config) {
    let mut started: Option<Instant> = None;

    loop {
        let Ok(msg) = rx.recv() else { return };
        match msg {
            Msg::Intents(intents) => {
                for intent in intents {
                    handle(intent, &tx, &config, &mut started);
                    wake(&waker);
                }
            }
            // The window talking to itself; the worker has nothing to add.
            Msg::Docs(_) | Msg::State(_) | Msg::Notice(_) | Msg::Check(_) | Msg::ReloadSettings => {}
        }
    }
}

fn handle(
    intent: Intent,
    tx: &Sender<Msg>,
    config: &Config,
    started: &mut Option<Instant>,
) {
    match intent {
        Intent::StartServer => {
            *started = Some(Instant::now());
            let state = lifecycle::ensure_running(config);
            let _ = tx.send(Msg::State(Box::new(state)));
        }
        Intent::RestartServer => {
            *started = Some(Instant::now());
            let state = lifecycle::restart(config);
            let up = state.is_up();
            let _ = tx.send(Msg::State(Box::new(state)));
            if up {
                push_docs(tx, config);
            }
        }
        Intent::NewFromClipboard => {
            let state = ensure_up(tx, config, started);
            let ServerState::Up(_) = state else {
                let _ = tx.send(Msg::State(Box::new(state)));
                return;
            };
            // Say the server is up even when it was already up: this is what
            // clears a stale "failed" left by an earlier start attempt.
            let _ = tx.send(Msg::State(Box::new(state)));
            match crate::hotkey::clipboard_text() {
                Some(text) => open_text(tx, config, &text, None),
                None => {
                    let _ = tx.send(Msg::Intents(vec![]));
                }
            }
        }
        Intent::CheckText(text) => {
            let state = ensure_up(tx, config, started);
            let ServerState::Up(_) = state else {
                let why = lifecycle::describe(&state);
                let _ = tx.send(Msg::State(Box::new(state)));
                let _ = tx.send(Msg::Check(CheckMsg::Failed(format!("The editor server is not up: {why}"))));
                return;
            };
            let _ = tx.send(Msg::State(Box::new(state)));
            let result = post_json(&config.base(), "/api/evaluate", &serde_json::json!({ "text": text }))
                .and_then(|v| crate::check::parse_quick(&v));
            let _ = tx.send(Msg::Check(CheckMsg::Quick { text, result }));
        }
        // Minutes, not seconds: on its own thread, so opening a document
        // meanwhile is not queued behind it. Its answer wakes the window itself.
        Intent::CheckShape(text) => {
            let base = config.base();
            let tx = tx.clone();
            let waker = crate::waker_slot();
            let _ = std::thread::Builder::new().name("prose-shape".into()).spawn(move || {
                let payload = serde_json::json!({ "text": text, "label": "selection" });
                let result = post_json_within(&base, "/api/shape", &payload, SHAPE_TIMEOUT)
                    .and_then(|v| crate::check::parse_shape(&v));
                let _ = tx.send(Msg::Check(CheckMsg::Shape { text, result }));
                wake(&waker);
            });
        }
        Intent::EditSettings => {
            let file = crate::settings::path();
            let opened = crate::settings::ensure_file(&file)
                .map_err(|e| e.to_string())
                .and_then(|()| {
                    // -t: the default text editor, not whatever claims .json
                    // (often a browser, which cannot save it).
                    std::process::Command::new("/usr/bin/open")
                        .arg("-t")
                        .arg(&file)
                        .spawn()
                        .map(|_| ())
                        .map_err(|e| e.to_string())
                });
            if let Err(e) = opened {
                let _ = tx.send(Msg::Notice(format!("could not open {}: {e}", file.display())));
            }
        }
        // The window handles these two itself: the picker is CPUI's, and quit
        // is the window's own loop.
        Intent::OpenFileDialog | Intent::Quit => {}
        // Finder, not the server: works even when the server is down.
        Intent::ShowFile { path, reveal } => show_file(tx, &path, reveal),
        Intent::TrashDoc { id, title } => {
            let state = ensure_up(tx, config, started);
            let ServerState::Up(_) = state else {
                let _ = tx.send(Msg::State(Box::new(state)));
                return;
            };
            let _ = tx.send(Msg::State(Box::new(state)));
            match trash_doc(&config.base(), &id) {
                Ok(()) => {
                    let _ = tx.send(Msg::Notice(format!("Moved “{title}” to the Trash")));
                }
                Err(detail) => {
                    let _ = tx.send(Msg::Notice(format!("Could not delete “{title}”: {detail}")));
                }
            }
            push_docs(tx, config);
        }
        Intent::Refresh | Intent::OpenText(_) | Intent::OpenDoc(_) | Intent::OpenPath(_) => {
            let state = ensure_up(tx, config, started);
            let ServerState::Up(_) = state else {
                let _ = tx.send(Msg::State(Box::new(state)));
                return;
            };
            // Say the server is up even when it was already up: this is what
            // clears a stale "failed" left by an earlier start attempt.
            let _ = tx.send(Msg::State(Box::new(state)));
            match intent {
                Intent::Refresh => push_docs(tx, config),
                Intent::OpenText(text) => open_text(tx, config, &text, None),
                // The file is read here (so a directory, a binary or a missing
                // file fails before anything is posted) and sent with its path,
                // which is what gives the document a save-back target.
                Intent::OpenPath(path) => match crate::doors::read_text_file(&path)
                    .and_then(|text| create_doc_from_path(&config.base(), &text, &path))
                {
                    Ok(id) => open_in_browser(tx, config, &id),
                    Err(detail) => {
                        let _ = tx.send(Msg::Notice(crate::doors::describe_failure(
                            &path, &detail,
                        )));
                    }
                },
                Intent::OpenDoc(id) => open_in_browser(tx, config, &id),
                Intent::StartServer
                | Intent::RestartServer
                | Intent::NewFromClipboard
                | Intent::OpenFileDialog
                | Intent::Quit
                | Intent::TrashDoc { .. }
                | Intent::ShowFile { .. }
                | Intent::CheckText(_)
                | Intent::CheckShape(_)
                | Intent::EditSettings => unreachable!(),
            }
        }
    }
}

/// Probes, and starts the server only if nothing is up. Never blocks longer
/// than `START_TIMEOUT`, whatever `ensure_running` decides.
fn ensure_up(tx: &Sender<Msg>, config: &Config, started: &mut Option<Instant>) -> ServerState {
    match lifecycle::evaluate(&config.base(), config) {
        ServerState::Up(h) => ServerState::Up(h),
        other => {
            if let Some(t) = *started {
                if t.elapsed() < START_TIMEOUT {
                    return ServerState::Starting { since: t };
                }
            }
            *started = Some(Instant::now());
            let state = lifecycle::ensure_running(config);
            let _ = tx.send(Msg::State(Box::new(state.clone())));
            let _ = other;
            state
        }
    }
}

fn push_docs(tx: &Sender<Msg>, config: &Config) {
    match list_docs(&config.base()) {
        Ok(rows) => {
            let _ = tx.send(Msg::Docs(rows));
        }
        Err(detail) => {
            // The list could not be read. That IS about the server, but the
            // server may still be up and merely refusing; say it as a notice so
            // one failed refresh does not paint the status line red.
            let _ = tx.send(Msg::Notice(detail));
        }
    }
}

fn open_text(tx: &Sender<Msg>, config: &Config, text: &str, path: Option<&std::path::Path>) {
    match create_doc(&config.base(), text, path) {
        Ok(id) => open_in_browser(tx, config, &id),
        Err(detail) => {
            let _ = tx.send(Msg::Notice(detail));
        }
    }
}

fn open_in_browser(tx: &Sender<Msg>, config: &Config, id: &str) {
    let url = open_doc_url(&config.base(), id);
    if let Err(e) = crate::browser::open_in_browser(&url) {
        let _ = tx.send(Msg::Notice(format!(
            "could not open the browser for {url}: {e}"
        )));
    }
    push_docs(tx, config);
}

/// `GET /api/docs` → rows. The shape is the docstore's meta plus `words`.
pub fn list_docs(base: &str) -> Result<Vec<DocRow>, String> {
    let body = get_json(base, "/api/docs")?;
    let arr = body.as_array().ok_or_else(|| "docs: not a list".to_string())?;
    Ok(arr
        .iter()
        .map(|d| DocRow {
            id: str_field(d, "id"),
            title: match str_field(d, "title") {
                t if t.is_empty() => "(untitled)".to_string(),
                t => t,
            },
            lang: str_field(d, "lang"),
            words: d.get("words").and_then(|w| w.as_u64()).unwrap_or(0),
            opened: crate::when::friendly(&str_field(d, "opened")),
            path: Some(str_field(d, "path")).filter(|p| !p.is_empty()),
        })
        .collect())
}

/// `POST /api/doc/delete` — the server moves the document's files to the
/// Trash, so this is undoable from Finder.
pub fn trash_doc(base: &str, id: &str) -> Result<(), String> {
    post_json(base, "/api/doc/delete", &serde_json::json!({ "id": id })).map(|_| ())
}

/// `open -R` selects the file in Finder; plain `open` hands it to its app.
/// A file that moved since the document was made is named, not silently skipped.
fn show_file(tx: &Sender<Msg>, path: &std::path::Path, reveal: bool) {
    if !path.exists() {
        let _ = tx.send(Msg::Notice(format!("{} is no longer there", path.display())));
        return;
    }
    let mut cmd = std::process::Command::new("/usr/bin/open");
    if reveal {
        cmd.arg("-R");
    }
    if let Err(e) = cmd.arg(path).spawn() {
        let _ = tx.send(Msg::Notice(format!("could not open Finder: {e}")));
    }
}

/// `POST /api/doc` → the new document's id.
pub fn create_doc(base: &str, text: &str, path: Option<&std::path::Path>) -> Result<String, String> {
    let mut payload = serde_json::json!({ "text": text, "origin": "cli" });
    if let Some(p) = path {
        payload["path"] = serde_json::Value::String(p.display().to_string());
        payload["title"] = serde_json::Value::String(
            p.file_stem()
                .map(|s| s.to_string_lossy().into_owned())
                .unwrap_or_else(|| "untitled".into()),
        );
    }
    let body = post_json(base, "/api/doc", &payload)?;
    let id = str_field(&body, "id");
    if id.is_empty() {
        return Err("the server accepted the document but returned no id".into());
    }
    Ok(id)
}

/// `POST /api/doc` for a file the app has already read. Sending `path` is what
/// lets the editor save back to the original file; without it the document is a
/// copy that can only be downloaded.
pub fn create_doc_from_path(
    base: &str,
    text: &str,
    path: &std::path::Path,
) -> Result<String, String> {
    let payload = serde_json::json!({
        "text": text,
        "path": path.display().to_string(),
        "origin": "file",
        "title": path
            .file_stem()
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_else(|| "untitled".into()),
    });
    let body = post_json(base, "/api/doc", &payload)?;
    let id = str_field(&body, "id");
    if id.is_empty() {
        return Err("the server accepted the file but returned no id".into());
    }
    Ok(id)
}

/// A 4xx or 5xx is a normal outcome here, not a transport error: the server's
/// body carries the sentence a person needs ("no sentences to measure: …"),
/// and ureq's default of turning the status into an `Error` would throw it away.
fn agent() -> ureq::Agent {
    agent_within(HTTP_TIMEOUT)
}

fn agent_within(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        .http_status_as_error(false)
        // Pinned off rather than left to the environment. As of ureq 3.5 a
        // plain-HTTP request is never sent through a proxy, so a stray
        // `http_proxy` cannot redirect these calls today — but that is ureq's
        // behaviour, not ours, and 127.0.0.1 is this machine by definition.
        .proxy(None)
        .build()
        .new_agent()
}

fn get_json(base: &str, path: &str) -> Result<serde_json::Value, String> {
    let url = format!("{base}{path}");
    let resp = agent().get(&url).call();
    read_json(resp, &url)
}

fn post_json(
    base: &str,
    path: &str,
    payload: &serde_json::Value,
) -> Result<serde_json::Value, String> {
    post_json_within(base, path, payload, HTTP_TIMEOUT)
}

fn post_json_within(
    base: &str,
    path: &str,
    payload: &serde_json::Value,
    timeout: Duration,
) -> Result<serde_json::Value, String> {
    let url = format!("{base}{path}");
    let resp = agent_within(timeout)
        .post(&url)
        .header("Content-Type", "application/json")
        // The server refuses cross-origin POSTs, port included; this names its own origin.
        .header("Origin", base.trim_end_matches('/'))
        .send_json(payload);
    read_json(resp, &url)
}

fn read_json(
    resp: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
    url: &str,
) -> Result<serde_json::Value, String> {
    let resp = match resp {
        Ok(r) => r,
        Err(e) => return Err(format!("{url}: {e}")),
    };
    let status = resp.status().as_u16();
    let text = resp.into_body().read_to_string().unwrap_or_default();
    let value: serde_json::Value = serde_json::from_str(&text)
        .map_err(|e| format!("{url}: unreadable answer ({e})"))?;
    if status >= 400 {
        let detail = value
            .get("error")
            .and_then(|e| e.as_str())
            .unwrap_or("the server refused the request");
        return Err(detail.to_string());
    }
    Ok(value)
}

fn str_field(v: &serde_json::Value, key: &str) -> String {
    v.get(key).and_then(|x| x.as_str()).unwrap_or("").to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_untitled_document_is_labelled() {
        let arr = serde_json::json!([{ "id": "a", "title": "", "lang": "en", "opened": "" }]);
        let body: serde_json::Value = arr;
        let rows: Vec<DocRow> = body
            .as_array()
            .unwrap()
            .iter()
            .map(|d| DocRow {
                id: str_field(d, "id"),
                title: match str_field(d, "title") {
                    t if t.is_empty() => "(untitled)".to_string(),
                    t => t,
                },
                lang: str_field(d, "lang"),
                words: d.get("words").and_then(|w| w.as_u64()).unwrap_or(0),
                opened: crate::when::friendly(&str_field(d, "opened")),
                path: None,
            })
            .collect();
        assert_eq!(rows[0].title, "(untitled)");
        assert_eq!(rows[0].words, 0);
    }
}
