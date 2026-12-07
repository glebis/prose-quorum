//! Prose — the way into the editor. Starts the server if it is not running,
//! lists what is stored, and opens `/d/<id>` in the browser. The editing itself
//! happens in the browser; this window is the front door, not a second editor.
//!
//! Doors into it, all of them landing in `Intent`:
//!   * `prose <file>`               argv, from a terminal or `open -a`
//!   * Open With → Prose            Finder
//!   * drop a file on the window
//!   * two global shortcuts on the selected text: open it, or check it
//!   * the menu-bar item

use std::sync::mpsc::channel;

use cpui::{Keymap, Options};
use prose_app::intent::from_argv;
use prose_app::lifecycle::config_from_env;
use prose_app::ui_window::{Command, WindowApp};
use prose_app::{waker_slot, worker};

fn main() -> anyhow::Result<()> {
    let config = config_from_env();

    // Worker → window.
    let (to_window, incoming) = channel();
    // Window → worker.
    let (to_worker, from_window) = channel();

    let mut app = WindowApp::new(config.clone());
    app.attach(to_worker.clone());
    app.listen(incoming);
    // Doors talk to the window, not the worker: the menu's Quit and "Open
    // file…" are the window's own, and only the window can act on them.
    app.set_door_sender(to_window.clone());
    app.set_waker_slot(waker_slot());
    // A cold launch from Finder or `open -a Prose file.md` arrives here, before
    // any frame has been drawn.
    app.queue_initial(from_argv(std::env::args()));

    let worker_to_window = to_window.clone();
    std::thread::Builder::new()
        .name("prose-http".into())
        .spawn(move || worker::run(from_window, worker_to_window, waker_slot(), config))?;

    // The selection doors: open in the editor, and the quick AI check. A
    // shortcut that cannot be registered (taken by another app) is reported in
    // the window rather than silently missing: a door that does not exist
    // should not look like one that does.
    let settings_file = prose_app::settings::path();
    let (settings, parse_error) = prose_app::settings::load(&settings_file);
    if let Some(why) = parse_error {
        app.report_door_failure(why);
    }
    match prose_app::hotkey::install(to_window.clone(), waker_slot(), &settings) {
        Ok((guard, failures)) => {
            app.hold_hotkey(guard);
            for why in failures {
                app.report_door_failure(format!("shortcut {why}"));
            }
        }
        Err(why) => app.report_door_failure(format!("shortcuts: {why}")),
    }
    // Saving the file is enough to change a shortcut; no restart.
    let reload_tx = to_window.clone();
    prose_app::settings::watch(settings_file, move || {
        let _ = reload_tx.send(prose_app::ui_window::Msg::ReloadSettings);
        prose_app::worker::wake_slot(&waker_slot());
    });

    // Finder, for a COLD launch. `open -a Prose note.md` with the app not running
    // delivers the file inside `finishLaunching`, before any frame: the
    // first-frame hook in `try_finder_door` is too late for that launch. The
    // observer below is installed now, before `cpui::run` builds the event loop,
    // and adds the delegate method before AppKit opens the files.
    match prose_app::open_with::install_early(to_window.clone(), waker_slot()) {
        Ok(()) => app.mark_finder_installed(),
        Err(why) => app.report_door_failure(format!("Finder Open With: {why}")),
    }

    let keymap = Keymap::new()
        .bind("mod-r", Command::Refresh)
        .bind("mod-n", Command::NewFromClipboard)
        .bind("mod-o", Command::OpenFile)
        .bind("mod-return", Command::OpenSelected);

    // 420×520 is where the spec landed: enough for a status line, three
    // buttons and about eight documents without scrolling. It resizes, so the
    // number is a default and not a decision the window enforces.
    let options = Options::new("Prose")
        .size(420.0, 520.0)
        .min_size(360.0, 320.0)
        .resizable(true)
        .keymap(keymap);

    cpui::run(options, app).map_err(|e| anyhow::anyhow!("{e}"))
}
