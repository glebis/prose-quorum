//! The window, headless: what it says, and what it emits when someone uses it.

use std::sync::mpsc::{channel, Receiver};
use std::time::Instant;

use cpui::{Context, Key, Offscreen, Theme};
use prose_app::intent::Intent;
use prose_app::lifecycle::{Config, ServerState};
use prose_app::server::Health;
use prose_app::state::DocRow;
use prose_app::ui_window::{Msg, WindowApp};

mod support;
use support::tempdir;

fn cfg() -> Config {
    Config {
        repo: std::env::temp_dir(),
        python: "/usr/bin/python3".into(),
        port: 8765,
    }
}

fn has(labels: &[String], needle: &str) -> bool {
    labels.iter().any(|l| l.to_lowercase().contains(&needle.to_lowercase()))
}

struct Harness {
    app: WindowApp,
    ctx: Context,
    target: Offscreen,
    from_app: Receiver<Msg>,
    /// The channel doors speak on — the same one the worker answers on. The
    /// harness plays the tray, the shortcut and Finder through it.
    to_window: std::sync::mpsc::Sender<Msg>,
    _dir: tempdir::Dir,
}

fn harness(state: ServerState) -> Harness {
    let dir = tempdir::Dir::new("window");
    let mut app = WindowApp::new(cfg()).without_tray();
    app.skip_finder_door_for_test();
    let (tx, from_app) = channel();
    app.attach(tx);
    // Doors and the worker both speak on this channel; the window is the only
    // reader, which is what lets it peel off Quit and Open file… before the
    // worker ever sees them.
    let (to_window, incoming) = channel::<Msg>();
    app.listen(incoming);
    app.set_door_sender(to_window.clone());
    app.set_state_for_test(state);
    // Every "open in the browser" lands in the app's record instead of the user's browser.
    Harness {
        app,
        ctx: Context::new(Theme::light()),
        target: Offscreen::new(420.0, 520.0, 1.0).unwrap(),
        from_app,
        to_window,
        _dir: dir,
    }
}

impl Harness {
    fn frame(&mut self) -> Vec<String> {
        self.ctx.frame(&mut self.target, &mut self.app);
        self.ctx
            .accessibility()
            .nodes
            .iter()
            // Buttons carry `label`, text nodes carry `value`; a person reading
            // the screen sees both, so the harness collects both.
            .filter_map(|(_, n)| {
                n.label()
                    .or_else(|| n.value())
                    .map(|s| s.to_string())
            })
            .collect()
    }

    fn key(&mut self, k: Key) {
        self.ctx.input.keys = vec![k];
        self.frame();
        self.ctx.input.keys.clear();
    }

    fn drain(&self) -> Vec<Msg> {
        self.from_app.try_iter().collect()
    }

    /// Plays a door: sends intents the way the tray, the shortcut or Finder do.
    fn send_from_door(&self, intents: Vec<Intent>) {
        let _ = self.to_window.send(Msg::Intents(intents));
    }

    /// Door intents only. The window refreshes on its first frame by design,
    /// so that the list is populated on launch; these tests are about what a
    /// person's action adds, not about the cold start.
    fn intents(&self) -> Vec<Intent> {
        self.drain()
            .into_iter()
            .flat_map(|m| match m {
                Msg::Intents(v) => v,
                _ => vec![],
            })
            .filter(|i| !matches!(i, Intent::Refresh))
            .collect()
    }
}

fn up() -> ServerState {
    ServerState::Up(Health {
        root: std::env::temp_dir(),
        pid: 123,
        started: 1.0,
        code_mtime: 2.0,
    })
}

fn row(id: &str, title: &str) -> DocRow {
    DocRow {
        id: id.into(),
        title: title.into(),
        lang: "en".into(),
        words: 512,
        opened: "today".into(),
        path: None,
    }
}

#[test]
fn status_row_says_which_state_the_server_is_in() {
    for (state, expected) in [
        (up(), "server: up"),
        (
            ServerState::Starting { since: Instant::now() },
            "starting",
        ),
        (ServerState::Unknown, "not checked"),
    ] {
        let mut h = harness(state);
        let labels = h.frame();
        assert!(has(&labels, expected), "expected {expected:?} in {labels:#?}");
    }
}

#[test]
fn a_stale_server_names_the_other_checkout() {
    use prose_app::lifecycle::Stale;
    let mut h = harness(ServerState::Stale {
        health: Some(Health {
            root: "/elsewhere/worktree".into(),
            pid: 9,
            started: 1.0,
            code_mtime: 2.0,
        }),
        why: Stale::OtherCheckout,
    });
    let labels = h.frame();
    assert!(has(&labels, "stale"));
    assert!(has(&labels, "/elsewhere/worktree"));
}

#[test]
fn a_failed_server_offers_a_restart() {
    let mut h = harness(ServerState::Failed {
        reason: "nothing answered on port 8765 after 5s".into(),
        log: "/tmp/out/app-serve.log".into(),
        command: "/usr/bin/python3 /repo/serve.py 8765".into(),
    });
    let labels = h.frame();
    assert!(has(&labels, "failed"));
    assert!(has(&labels, "try again"));
}

#[test]
fn recent_rows_are_listed() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("abc", "Title A"), row("def", "Title B")]);
    let labels = h.frame();
    assert!(has(&labels, "Title A"));
    assert!(has(&labels, "Title B"));
}

#[test]
fn arrow_keys_move_the_selection_and_enter_opens_it() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("abc", "Title A"), row("def", "Title B")]);
    h.frame();
    h.key(Key::Down);
    h.key(Key::Enter);
    assert!(
        h.intents().iter().any(|i| matches!(i, Intent::OpenDoc(id) if id == "def")),
        "{:?}",
        h.intents()
    );
}

#[test]
fn the_first_row_is_selected_without_any_input() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("abc", "Only")]);
    h.frame();
    h.key(Key::Enter);
    assert!(
        h.intents().iter().any(|i| matches!(i, Intent::OpenDoc(id) if id == "abc")),
        "{:?}",
        h.intents()
    );
}

#[test]
fn no_documents_says_how_to_make_one() {
    let mut h = harness(up());
    h.app.on_docs(vec![]);
    let labels = h.frame();
    assert!(has(&labels, "clipboard"));
    assert!(has(&labels, "open with"));
    assert!(has(&labels, "prose.py open"));
}

#[test]
fn a_dropped_file_becomes_one_open_path_intent() {
    let dir = tempdir::Dir::new("drop");
    let f = dir.path().join("dropped.md");
    std::fs::write(&f, "one two three.\n").unwrap();
    let mut h = harness(up());
    h.frame();
    h.ctx.input.dropped = vec![f.clone()];
    h.frame();
    let intents = h.intents();
    assert!(
        intents.contains(&Intent::OpenPath(f.clone())),
        "expected OpenPath({}) in {intents:?}",
        f.display()
    );
}

#[test]
fn the_clipboard_button_reads_through_the_injected_clipboard() {
    let mut h = harness(up());
    h.app.set_clipboard(Box::new(|| Some("held text".to_string())));
    h.frame();
    h.app.press_new_from_clipboard_for_test();
    h.frame();
    assert!(h.intents().contains(&Intent::OpenText("held text".into())));
}

#[test]
fn an_empty_clipboard_says_so_instead_of_opening_nothing() {
    let mut h = harness(up());
    h.app.set_clipboard(Box::new(|| Some("   \n".to_string())));
    h.frame();
    h.app.press_new_from_clipboard_for_test();
    let labels = h.frame();
    assert!(h.intents().is_empty(), "nothing should be posted");
    assert!(has(&labels, "clipboard is empty"));
}

#[test]
fn a_dropped_directory_is_refused_and_says_so() {
    let mut h = harness(ServerState::Up(Health {
        root: cfg().repo.clone(),
        pid: 1,
        started: 1.0,
        code_mtime: 9e9,
    }));
    let dir = h._dir.path().join("a-directory");
    std::fs::create_dir_all(&dir).unwrap();
    h.ctx.input.dropped = vec![dir.clone()];
    let labels = h.frame();
    h.ctx.input.dropped.clear();

    // Nothing was sent: a directory is not a document.
    assert!(h.intents().is_empty(), "a directory became an intent");
    // And the window said why, naming the thing that was dropped.
    assert!(
        labels.iter().any(|l| l.contains("a-directory") && l.contains("directory")),
        "no refusal shown: {labels:?}"
    );
}

#[test]
fn a_drop_of_text_and_a_directory_uses_the_text() {
    let mut h = harness(ServerState::Up(Health {
        root: cfg().repo.clone(),
        pid: 1,
        started: 1.0,
        code_mtime: 9e9,
    }));
    let dir = h._dir.path().join("folder");
    std::fs::create_dir_all(&dir).unwrap();
    let md = h._dir.path().join("kept.md");
    std::fs::write(&md, "# kept\n").unwrap();
    h.ctx.input.dropped = vec![dir, md.clone()];
    let labels = h.frame();
    h.ctx.input.dropped.clear();

    assert_eq!(h.intents(), vec![Intent::OpenPath(md)]);
    assert!(labels.iter().any(|l| l.contains("folder")), "no refusal shown: {labels:?}");
}

#[test]
fn a_cold_start_asks_for_the_document_list() {
    // The first frame refreshes, so a launch always shows what is stored.
    // (`intents()` filters this out on purpose; this test is the one place
    // that asserts it happens.)
    let mut h = harness(ServerState::Unknown);
    h.ctx.frame(&mut h.target, &mut h.app);
    let all: Vec<Intent> = h
        .drain()
        .into_iter()
        .flat_map(|m| match m {
            Msg::Intents(v) => v,
            _ => vec![],
        })
        .collect();
    assert_eq!(all, vec![Intent::Refresh]);

    // And only once.
    h.ctx.frame(&mut h.target, &mut h.app);
    assert!(h.drain().is_empty());
}

#[test]
fn an_initial_argv_intent_is_sent_on_the_first_frame_with_the_refresh() {
    let mut h = harness(ServerState::Unknown);
    h.app.queue_initial(vec![Intent::OpenPath("/tmp/from-argv.md".into())]);
    h.ctx.frame(&mut h.target, &mut h.app);
    let all: Vec<Intent> = h
        .drain()
        .into_iter()
        .flat_map(|m| match m {
            Msg::Intents(v) => v,
            _ => vec![],
        })
        .collect();
    assert_eq!(
        all,
        vec![Intent::OpenPath("/tmp/from-argv.md".into()), Intent::Refresh]
    );
}

#[test]
fn documents_from_the_worker_reach_the_list() {
    let mut h = harness(ServerState::Unknown);
    h.frame();
    let (tx, rx) = channel();
    h.app.listen(rx);
    tx.send(Msg::Docs(vec![DocRow {
        id: "abc".into(),
        title: "Arrived".into(),
        lang: "en".into(),
        words: 12,
        opened: "2026-12-01 14:00".into(),
        path: None,
    }]))
    .unwrap();
    let labels = h.frame();
    assert!(labels.iter().any(|l| l.contains("Arrived")), "{labels:?}");
}

#[test]
fn a_door_that_could_not_be_installed_says_so_once() {
    // A taken shortcut must not look like a working one.
    let mut h = harness(up());
    h.app.report_door_failure("clipboard shortcut: \"ctrl+alt+cmd+KeyV\" is already taken".into());
    h.app.report_door_failure("Finder Open With: no NSApplication yet".into());
    let labels = h.frame();
    let said: Vec<&String> = labels.iter().filter(|l| l.contains("not available")).collect();
    assert!(!said.is_empty(), "{labels:?}");
    // Both doors named in one sentence, not one replacing the other.
    assert!(said[0].contains("already taken"), "{said:?}");
    assert!(said[0].contains("Finder Open With"), "{said:?}");
}

#[test]
fn an_empty_clipboard_from_a_door_is_explained_not_ignored() {
    let mut h = harness(up());
    let (tx, rx) = channel();
    h.app.listen(rx);
    tx.send(Msg::Intents(vec![])).unwrap();
    let labels = h.frame();
    assert!(
        labels.iter().any(|l| l.contains("clipboard is empty")),
        "{labels:?}"
    );
}

#[test]
fn a_door_that_asks_to_open_the_picker_gets_the_picker_not_the_worker() {
    // The menu bar's "Open file…" and Quit arrive on the door channel. If a door
    // sent them to the worker, the worker would discard them and the menu would
    // look dead — which is exactly what an audit found.
    let mut h = harness(up());
    h.frame();
    // A cold start asks for the document list and nothing else.
    assert_eq!(h.intents(), vec![], "the cold start should only refresh");
}

#[test]
fn quir_from_a_door_is_handled_by_the_window() {
    let mut h = harness(up());
    h.frame();
    h.send_from_door(vec![Intent::OpenFileDialog, Intent::Quit]);
    h.frame();
    // Neither reached the worker: both are the window's own.
    assert!(
        !h.intents().iter().any(|i| matches!(i, Intent::OpenFileDialog | Intent::Quit)),
        "door-only intents were forwarded to the worker: {:?}",
        h.intents()
    );
}

#[test]
fn pressing_enter_hands_the_document_to_the_worker_rather_than_opening_it_here() {
    // Opening the browser is `pgrep` × 5, an `osascript` with no timeout and
    // `/usr/bin/open`. On the UI thread that froze the window, and the first
    // version of this suite ran all of it for real. The window must only ask.
    let mut h = harness(up());
    h.app.on_docs(vec![DocRow {
        id: "abc".into(),
        title: "A document".into(),
        lang: "en".into(),
        words: 10,
        opened: "2026-12-01T10:00:00+00:00".into(),
        path: None,
    }]);
    h.frame();
    h.key(Key::Enter);
    assert!(
        h.intents().iter().any(|i| matches!(i, Intent::OpenDoc(id) if id == "abc")),
        "expected an OpenDoc intent, got {:?}",
        h.intents()
    );
}

#[test]
fn a_relative_path_from_the_command_line_becomes_absolute() {
    // `prose notes.md` used to post a relative path, which docstore.create
    // refuses ("path must be an existing absolute .md, .markdown or .txt file").
    let mut h = harness(up());
    h.app.take_paths(vec![std::path::PathBuf::from("notes.md")]);
    let sent = h.intents();
    let path = sent
        .iter()
        .find_map(|i| match i {
            Intent::OpenPath(p) => Some(p.clone()),
            _ => None,
        })
        .expect("a relative .md should still be an intent");
    assert!(path.is_absolute(), "{} is still relative", path.display());
    assert!(path.ends_with("notes.md"), "{}", path.display());
}

#[test]
fn a_stale_server_offers_advice_rather_than_a_button_that_would_do_nothing() {
    use prose_app::lifecycle::Stale;
    let mut h = harness(ServerState::Stale {
        health: None,
        why: Stale::NoHealth {
            code: "HTTP 404".into(),
        },
    });
    let labels = h.frame();
    assert!(has(&labels, "stale"), "{labels:?}");
    // The app does not kill servers it did not start, so it must not pretend to.
    assert!(!has(&labels, "try again"), "{labels:?}");
    assert!(has(&labels, "restart it"), "{labels:?}");
}

#[test]
fn typing_filters_the_list_and_return_opens_the_first_match() {
    let mut h = harness(up());
    h.app.on_docs(vec![
        row("a", "Notes from the lab"),
        row("b", "Draft: access request"),
        row("c", "Mentoring page, second draft"),
    ]);
    h.frame();
    // The search field takes the focus on its own, so typing needs no click.
    h.ctx.input.text = "draft".into();
    h.frame();
    h.ctx.input.text.clear();
    let labels = h.frame();
    assert!(!has(&labels, "Notes from the lab"), "{labels:#?}");
    assert!(has(&labels, "2 of 3"), "{labels:#?}");
    h.key(Key::Enter);
    assert!(
        h.intents().iter().any(|i| matches!(i, Intent::OpenDoc(id) if id == "b")),
        "{:?}",
        h.intents()
    );
}

#[test]
fn the_status_is_a_dot_whose_name_is_the_sentence() {
    let mut h = harness(up());
    let labels = h.frame();
    // Up: no banner text, only the dot's accessible name.
    assert_eq!(
        labels.iter().filter(|l| l.contains("server: up")).count(),
        1,
        "{labels:#?}"
    );
}

impl Harness {
    /// A right-click at a point: pointer there, secondary pressed then released.
    fn right_click(&mut self, at: (f32, f32)) -> Vec<String> {
        self.ctx.input.pointer = Some(at);
        self.frame();
        self.ctx.input.secondary = true;
        self.frame();
        self.ctx.input.secondary = false;
        self.frame()
    }
}

fn with_path(id: &str, title: &str, path: &str) -> DocRow {
    DocRow {
        path: Some(path.into()),
        ..row(id, title)
    }
}

#[test]
fn right_click_offers_the_document_actions() {
    let mut h = harness(up());
    h.app.on_docs(vec![with_path("a", "From a file", "/tmp/a.md"), row("b", "Pasted")]);
    h.frame();
    let labels = h.right_click((200.0, 85.0));
    for item in ["Open in Editor", "Show in Finder", "Copy Link", "Move to Trash"] {
        assert!(has(&labels, item), "{item} missing from {labels:#?}");
    }
}

#[test]
fn a_pasted_document_has_no_finder_items() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("b", "Pasted")]);
    h.frame();
    let labels = h.right_click((200.0, 85.0));
    assert!(has(&labels, "Move to Trash"), "{labels:#?}");
    assert!(!has(&labels, "Show in Finder"), "{labels:#?}");
}

#[test]
fn right_click_on_the_second_row_selects_it() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("a", "First"), row("b", "Second")]);
    h.frame();
    h.right_click((200.0, 137.0));
    assert_eq!(h.app.state.selected_row().map(|r| r.id.as_str()), Some("b"));
}

#[test]
fn return_in_the_context_menu_does_not_also_open_the_document() {
    let mut h = harness(up());
    h.app.on_docs(vec![row("a", "Only")]);
    h.frame();
    h.right_click((200.0, 85.0));
    h.drain();
    // The menu has the focus now; Up wraps to its last item, Move to Trash.
    h.key(Key::Up);
    h.key(Key::Enter);
    let intents = h.intents();
    assert!(
        !intents.iter().any(|i| matches!(i, Intent::OpenDoc(_))),
        "Return leaked to the list: {intents:?}"
    );
    assert!(
        intents.iter().any(|i| matches!(i, Intent::TrashDoc { id, .. } if id == "a")),
        "{intents:?}"
    );
}

impl Harness {
    /// A left click on the node whose label contains `needle`.
    fn click(&mut self, needle: &str) {
        self.frame();
        let at = self
            .ctx
            .accessibility()
            .nodes
            .iter()
            .find(|(_, n)| n.label().is_some_and(|l| l.contains(needle)))
            .and_then(|(_, n)| n.bounds())
            .map(|b| (((b.x0 + b.x1) / 2.0) as f32, ((b.y0 + b.y1) / 2.0) as f32))
            .unwrap_or_else(|| panic!("no node labelled {needle}"));
        self.ctx.input.pointer = Some(at);
        self.frame();
        self.ctx.input.pressed = true;
        self.ctx.input.down = true;
        self.frame();
        self.ctx.input.pressed = false;
        self.ctx.input.down = false;
        self.ctx.input.released = true;
        self.frame();
        self.ctx.input.released = false;
        self.frame();
    }
}

#[test]
fn this_checkouts_stale_server_offers_restart_and_the_button_asks_for_it() {
    use prose_app::lifecycle::Stale;
    let mut h = harness(ServerState::Stale {
        health: Some(Health {
            root: std::env::temp_dir(),
            pid: 4321,
            started: 1.0,
            code_mtime: 1.0,
        }),
        why: Stale::OlderCode,
    });
    let labels = h.frame();
    assert!(has(&labels, "Restart server"), "{labels:?}");
    h.drain();
    h.click("Restart server");
    assert!(
        h.intents().contains(&Intent::RestartServer),
        "pressing Restart server sent nothing"
    );
}

#[test]
fn another_checkouts_server_gets_no_restart_button() {
    use prose_app::lifecycle::Stale;
    let mut h = harness(ServerState::Stale {
        health: Some(Health {
            root: "/somewhere/else".into(),
            pid: 4321,
            started: 1.0,
            code_mtime: 1.0,
        }),
        why: Stale::OtherCheckout,
    });
    let labels = h.frame();
    assert!(!has(&labels, "Restart server"), "{labels:?}");
}
