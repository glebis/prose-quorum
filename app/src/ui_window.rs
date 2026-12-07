//! The one window: which server, which documents, and the three ways to make a
//! new one. Everything it can do fits on one screen on purpose — the editor is
//! the browser's job.

use std::sync::mpsc::Sender;

use cpui::{App, IconName, Key, Options, Rect, Style, Theme, Ui, Window};


use crate::check::{CheckState, Lean, ShapeState};
use crate::intent::Intent;
use crate::lifecycle::{self, ServerState};
use crate::state::{refuse_non_text, AppState, DocRow};

cpui::actions! {
    /// The window's commands. Declared here, not in `main.rs`, because the
    /// window is what reads them (`ui.action(..)`).
    pub enum Command {
        Refresh = "refresh",
        NewFromClipboard = "new-from-clipboard",
        OpenFile = "open-file",
        OpenSelected = "open-selected",
    }
}

/// Messages the window and the worker exchange. The worker answers with the same channel.
#[derive(Debug)]
pub enum Msg {
    Intents(Vec<Intent>),
    Docs(Vec<DocRow>),
    State(Box<ServerState>),
    /// Something about one document or one gesture, not about the server.
    /// Keeping these apart matters: a refused paste is not a broken server, and
    /// reporting it as one left the status line red until the app was restarted.
    Notice(String),
    /// The check panel: opening it, and the answers that fill it in.
    Check(CheckMsg),
    /// The settings file changed on disk: re-register the shortcuts.
    ReloadSettings,
}

#[derive(Debug)]
pub enum CheckMsg {
    /// A check shortcut fired. `return_to` is the app to give the focus back
    /// to; `at` is where the panel goes (top-left coordinates), when known.
    Open { return_to: Option<i32>, at: Option<(f64, f64)> },
    /// No selection, a server that refused: the sentence fills the panel.
    Failed(String),
    /// macOS refused ⌘C: the panel offers the way to System Settings.
    NeedsAccess,
    /// The grant arrived while the panel was up.
    AccessGranted,
    Quick { text: String, result: Result<crate::check::Quick, String> },
    /// Carries the text it measured: a slow answer for an earlier selection
    /// must not be shown under a newer one.
    Shape { text: String, result: Result<crate::check::Shape, String> },
}

type Clipboard = Box<dyn Fn() -> Option<String>>;

pub struct WindowApp {
    pub state: AppState,
    tx: Option<Sender<Msg>>,
    /// Doors (tray, hotkey, Finder) send here, not to the worker: the window is
    /// the only place that knows `Quit` and `Open file…` are its own to handle.
    door_tx: Option<Sender<Msg>>,
    /// Whether this process owns a menu-bar extra. Off by default so tests and
    /// `--no-tray` runs do not put an icon in the menu bar.
    with_tray: bool,
    clipboard: Clipboard,
    /// Set by the toolbar; drained by `ui` so a button press and a hotkey take
    /// the same path.
    new_from_clipboard: bool,
    open_file: bool,
    refresh: bool,
    restart: bool,
    /// The banner's "Restart server": stop this checkout's stale server, start anew.
    restart_stale: bool,
    /// Intents from argv or a cold-launch Open With, sent on the first frame:
    /// the window is the only place that has a waker, so it must be the one to
    /// start the conversation.
    initial: Vec<Intent>,
    sent_initial: bool,
    /// Whether the search field had the focus on the last frame; decides who
    /// owns the arrow keys and Return (see `ui`).
    search_focused: bool,
    waker_slot: Option<crate::worker::WakerSlot>,
    /// Worker → window. Drained at the top of every frame.
    incoming: Option<std::sync::mpsc::Receiver<Msg>>,
    /// Guards for the doors that must stay registered for the app's lifetime
    /// (the global shortcut unhooks itself when dropped). Held here so no door
    /// is dropped on the frame that installed it.
    hotkey: Option<crate::hotkey::HotkeyGuard>,
    /// Doors that could not be installed, said once when the window opens.
    door_failures: Vec<String>,
    /// The menu-bar extra, installed on the first frame (never earlier: a tray
    /// created before the app finishes launching may never appear).
    tray: Option<crate::tray::TrayGuard>,
    /// What the tray menu was last built from, so it is not rebuilt on every
    /// frame — `muda` menu construction is not free.
    /// What the menu was last built from: the documents the menu lists, the
    /// status line and the total count. Comparing this rather than just the
    /// length is what makes a renamed document or a reordered list actually
    /// redraw — an earlier version keyed on `docs.len()` and the first id's
    /// length, so a rename was invisible until something else changed.
    tray_shown: Option<TrayKey>,
    /// A door asked to quit (the menu bar). Drained in `ui`, where there is a
    /// `ui` to quit with.
    quit_requested: bool,
    /// The Finder door is attempted once: after the event loop exists there is
    /// nothing to retry.
    finder_tried: bool,
    /// The check panel's content; `None` when it is closed.
    check: Option<CheckState>,
    /// The app to hand the focus back to when the panel closes.
    check_return_to: Option<i32>,
    /// Where to open the panel; taken by the next frame of any window.
    check_open_at: Option<Option<(f64, f64)>>,
    /// Whether the panel has been floated and given the keyboard yet.
    check_raised: bool,
    /// Whether the panel window is open. Kept apart from `check`, which a late
    /// answer could otherwise refill after the panel closed.
    check_open: bool,
    /// The app to give the focus back to, once the panel has actually closed:
    /// asking while it is still the key window loses to AppKit picking the
    /// next Prose window.
    pending_focus_return: Option<i32>,
    /// Tests and previews draw the panel in the main window: an offscreen
    /// context has only one.
    panel_in_main: bool,
}

/// Everything the menu bar shows, cheap to compare and complete enough that any
/// visible change produces a different value.
#[derive(Debug, Clone, PartialEq, Eq)]
struct TrayKey {
    status: String,
    shortcuts: Vec<(crate::hotkey::Action, String)>,
    /// The five entries the menu actually lists, as (id, title).
    listed: Vec<(String, String)>,
    total: usize,
}

impl TrayKey {
    fn of(docs: &[DocRow], state: &ServerState, shortcuts: Vec<(crate::hotkey::Action, String)>) -> Self {
        TrayKey {
            status: crate::tray::status_label(state),
            shortcuts,
            listed: docs
                .iter()
                .take(crate::tray::RECENT_COUNT)
                .map(|d| (d.id.clone(), d.title.clone()))
                .collect(),
            total: docs.len(),
        }
    }
}

impl WindowApp {
    pub fn new(config: crate::lifecycle::Config) -> Self {
        WindowApp {
            state: AppState::new(config),
            door_tx: None,
            with_tray: true,
            tx: None,
            clipboard: Box::new(read_system_clipboard),
            new_from_clipboard: false,
            open_file: false,
            refresh: false,
            restart: false,
            restart_stale: false,
            initial: Vec::new(),
            sent_initial: false,
            search_focused: false,
            waker_slot: None,
            incoming: None,
            hotkey: None,
            door_failures: Vec::new(),
            tray: None,
            tray_shown: None,
            quit_requested: false,
            finder_tried: false,
            check: None,
            check_return_to: None,
            check_open_at: None,
            check_raised: false,
            check_open: false,
            pending_focus_return: None,
            panel_in_main: false,
        }
    }

    /// Doors that fire before the window exists (argv, a cold launch from
    /// Finder) hand their work here.
    pub fn queue_initial(&mut self, intents: Vec<Intent>) {
        self.initial.extend(intents);
    }

    /// Turns the menu-bar extra off. Used by tests, and by `--no-tray` when the
    /// icon is in the way (recording a demo of the window, for instance).
    pub fn without_tray(mut self) -> Self {
        self.with_tray = false;
        self
    }

    /// Where doors send. Falls back to the worker channel only if no door
    /// channel was set — which happens in tests that drive intents directly.
    fn sender(&self) -> Sender<Msg> {
        self.door_tx
            .clone()
            .or_else(|| self.tx.clone())
            .expect("the window must be attached before ui()")
    }

    /// Doors report to the window, which peels off `Quit` and `Open file…` and
    /// forwards the rest to the worker.
    pub fn set_door_sender(&mut self, tx: Sender<Msg>) {
        self.door_tx = Some(tx);
    }

    /// The Finder door needs a delegate, and the delegate only exists once the
    /// event loop is running — so this is attempted on the first frame and
    /// reported like any other door that refuses to open.
    /// Tests have no NSApplication, so the Finder door is skipped rather than
    /// reported as a failure on every harness run.
    pub fn skip_finder_door_for_test(&mut self) {
        self.finder_tried = true;
    }

    /// `main` installed the cold-launch hook before the event loop; the window
    /// only reports whether that worked and must not install a second one.
    pub fn mark_finder_installed(&mut self) {
        self.finder_tried = true;
        if let Some(why) = crate::open_with::early_failure() {
            self.door_failures.push(format!("Finder Open With: {why}"));
        }
    }

    pub fn try_finder_door(&mut self) {
        if self.finder_tried {
            return;
        }
        self.finder_tried = true;
        // The DOOR channel, not the worker's: Finder's paths must pass through
        // the window like the drop and the picker do, so a directory or a PDF is
        // refused with a sentence instead of being posted to the server.
        let tx = self.sender();
        if let Err(why) = crate::open_with::install(tx, crate::waker_slot()) {
            self.door_failures.push(format!("Finder Open With: {why}"));
        }
    }

    /// Puts `state` in the check panel and draws the panel instead of the
    /// list, for previews of a window that headless rendering cannot open.
    pub fn show_panel_for_test(&mut self, state: CheckState) {
        self.check = Some(state);
        self.check_open = true;
        self.check_raised = true;
        self.panel_in_main = true;
    }

    pub fn hold_hotkey(&mut self, guard: crate::hotkey::HotkeyGuard) {
        self.hotkey = Some(guard);
    }

    /// The settings file changed: register the new combinations, and say which
    /// did not take. The menu bar picks the change up through `TrayKey`.
    fn reload_settings(&mut self) {
        let settings = match crate::settings::load_for_reload(&crate::settings::path()) {
            Ok(s) => s,
            Err(why) => {
                self.door_failures.extend(why);
                return;
            }
        };
        if let Some(guard) = &mut self.hotkey {
            let failures = guard.apply(&settings);
            if failures.is_empty() {
                let live: Vec<String> = guard
                    .active()
                    .iter()
                    .map(|(a, spec)| format!("{} {}", a.label(), crate::settings::symbols(spec)))
                    .collect();
                self.state.notice = Some(if live.is_empty() {
                    "shortcuts off".into()
                } else {
                    format!("shortcuts: {}", live.join(", "))
                });
            }
            self.door_failures.extend(failures);
        }
    }

    fn on_check(&mut self, msg: crate::ui_window::CheckMsg) {
        match msg {
            CheckMsg::Open { return_to, at } => {
                // A second press while the panel is up keeps the first app to
                // return to: by now the "frontmost app" may be Prose itself.
                if !self.check_open {
                    self.check_return_to = return_to;
                }
                self.check_open = true;
                self.check = Some(CheckState::Measuring);
                self.check_open_at = Some(at);
                self.check_raised = false;
            }
            // Answers for a panel that was closed meanwhile are dropped.
            _ if !self.check_open => {}
            CheckMsg::Failed(why) => self.check = Some(CheckState::Failed(why)),
            CheckMsg::NeedsAccess => self.check = Some(CheckState::NeedsAccess { granted: false }),
            CheckMsg::AccessGranted => {
                if let Some(CheckState::NeedsAccess { granted }) = &mut self.check {
                    *granted = true;
                }
            }
            CheckMsg::Quick { text, result } => {
                self.check = Some(match result {
                    Ok(quick) => CheckState::Ready { text, quick, shape: ShapeState::NotAsked },
                    Err(why) => CheckState::Failed(why),
                });
            }
            CheckMsg::Shape { text: measured, result } => {
                if let Some(CheckState::Ready { text, shape, .. }) = &mut self.check {
                    if *text != measured {
                        return;
                    }
                    *shape = match result {
                        Ok(s) => ShapeState::Done(s),
                        Err(why) => ShapeState::Failed(why),
                    };
                }
            }
        }
    }

    /// The panel is closing (Esc, the close button, or "Open in editor").
    fn close_check(&mut self, give_back_focus: bool) {
        self.check = None;
        self.check_open = false;
        self.check_raised = false;
        if let Some(pid) = self.check_return_to.take() {
            if give_back_focus {
                self.pending_focus_return = Some(pid);
            }
        }
    }

    /// The floating panel. Its own window, so it can sit next to the text being
    /// read; it shares this `App`, so the state is the window's.
    fn check_ui(&mut self, ui: &mut Ui<'_>) {
        if !self.check_raised {
            self.check_raised = crate::float::raise();
            if !self.check_raised {
                ui.request_repaint();
            }
        }
        if ui.key_pressed(Key::Escape) {
            self.close_check(true);
            ui.close_window();
            return;
        }
        let t = ui.theme();
        let check_keys = self
            .hotkey
            .as_ref()
            .and_then(|h| h.active().into_iter().find(|(a, _)| *a == crate::hotkey::Action::CheckSelection))
            .map(|(_, spec)| crate::settings::symbols(&spec))
            .unwrap_or_else(|| "the shortcut".into());
        let mut shape_asked: Option<String> = None;
        let mut open_text: Option<String> = None;
        let mut close = false;

        ui.container(Style::column().w_fill().h_fill().p(16).gap(10)).children(|ui| match &self.check {
            None | Some(CheckState::Measuring) => {
                ui.row().gap(8).items_center().children(|ui| {
                    ui.spinner().size(14);
                    ui.text("Measuring the selection…").muted();
                });
            }
            Some(CheckState::Failed(why)) => {
                ui.text("Can’t check this").font_semibold();
                ui.text(why).text_sm().muted();
            }
            Some(CheckState::NeedsAccess { granted: false }) => {
                ui.text("Allow Prose to read your selection").font_semibold();
                ui.text("Prose copies the selected text with ⌘C and then puts your clipboard back. macOS only allows that for apps you switch on under Accessibility.")
                    .text_sm()
                    .muted();
                if ui.button("Open Accessibility Settings").icon(IconName::ExternalLink).primary().clicked() {
                    crate::float::open_accessibility_settings();
                }
                ui.text("Switch Prose on in the list. If it is on and this screen stays, select Prose, remove it with −, and press the shortcut again to add it back.")
                    .text_sm()
                    .muted();
                ui.row().gap(8).items_center().children(|ui| {
                    ui.spinner().size(12);
                    ui.text("Waiting for access…").text_sm().muted();
                });
            }
            Some(CheckState::NeedsAccess { granted: true }) => {
                ui.row().gap(8).items_center().children(|ui| {
                    ui.canvas(10, 10).paint(|p| {
                        let (w, h) = p.size();
                        p.rounded(Rect::new(0.0, 0.0, w, h), w / 2.0, t.success);
                    });
                    ui.text("Access granted").font_semibold();
                });
                ui.text(format_args!(
                    "Select some text in any app and press {} again.",
                    check_keys
                ))
                .text_sm()
                .muted();
            }
            Some(CheckState::Ready { text, quick, shape }) => {
                let m = &quick.metrics;
                let v = crate::check::verdict(m);
                let signals = crate::check::signals(m);
                let tone = match v.lean {
                    Lean::AiLike => t.danger,
                    Lean::Mixed => t.warning,
                    Lean::HumanLike => t.success,
                    Lean::TooShort => t.muted_foreground,
                };

                // The diagnosis: a tinted band, the one bold thing on the panel.
                ui.container(Style::column().w_fill().gap(4).p(12).rounded(10).bg(t.background.mix(tone, 0.10)))
                    .children(|ui| {
                        ui.row().gap(8).items_center().children(|ui| {
                            ui.canvas(10, 10).paint(|p| {
                                let (w, h) = p.size();
                                p.rounded(Rect::new(0.0, 0.0, w, h), w / 2.0, tone);
                            });
                            ui.text(&v.headline).text_size(19).font_semibold();
                        });
                        for line in &v.reasons {
                            ui.text(line).text_sm();
                        }
                    });

                // The tells: what fired, then what stayed within the human
                // range. A selection too short to measure shows none — a list
                // of empty gauges would be decoration.
                if v.lean != Lean::TooShort {
                    let (fired, clear): (Vec<_>, Vec<_>) = signals.iter().partition(|s| s.fired);
                    ui.container(Style::column().w_fill().gap(12).pt(4)).children(|ui| {
                        for s in &fired {
                            signal_row(ui, s, &t);
                        }
                        if !clear.is_empty() {
                            if !fired.is_empty() {
                                ui.text("Within the human range").text_sm().muted();
                            }
                            for s in &clear {
                                signal_row(ui, s, &t);
                            }
                        }
                    });
                }

                match shape {
                    ShapeState::Running => {
                        ui.row().gap(8).items_center().children(|ui| {
                            ui.spinner().size(12);
                            ui.text("Reading the structure, 3 passes…").text_sm().muted();
                        });
                    }
                    ShapeState::Done(s) => {
                        ui.text(format_args!(
                            "Structure: rarer than {:.0}% of the pool (passes {:.0}–{:.0}). Higher reads more human.",
                            s.pct, s.lo, s.hi
                        ))
                        .text_sm();
                    }
                    ShapeState::Failed(why) => {
                        ui.text(format_args!("Structure check failed: {why}")).text_sm().muted();
                    }
                    ShapeState::NotAsked => {}
                }

                // Pushes the footer to the bottom when a short state leaves room.
                ui.container(Style::column().w_fill().h_fill()).children(|_| {});
                ui.separator();
                ui.container(Style::row().w_fill().gap(8).items_center()).children(|ui| {
                    ui.text(format_args!("{} words · {}", m.words, quick.lang.to_uppercase()))
                        .text_sm()
                        .muted()
                        .w_fill();
                    if matches!(shape, ShapeState::NotAsked) {
                        match crate::check::shape_available(quick) {
                            Ok(()) => {
                                if ui.button("Check structure").small().ghost()
                                    .tooltip("Structural rarity against 95 human and AI texts. Three model passes: about a minute, and it costs a little.")
                                    .clicked()
                                {
                                    shape_asked = Some(text.clone());
                                }
                            }
                            // No button that cannot work; the reason is in the
                            // tooltip of the word count instead.
                            Err(_) => {}
                        }
                    }
                    if ui.button("Open in editor").small().primary().clicked() {
                        open_text = Some(text.clone());
                    }
                });
            }
        });
        if matches!(self.check, Some(CheckState::Failed(_) | CheckState::NeedsAccess { .. })) {
            ui.container(Style::row().w_fill().px(16).pb(16)).children(|ui| {
                if ui.button("Close").small().clicked() {
                    close = true;
                }
            });
        }

        if let Some(text) = shape_asked {
            if let Some(CheckState::Ready { shape, .. }) = &mut self.check {
                *shape = ShapeState::Running;
            }
            self.send(vec![Intent::CheckShape(text)]);
        }
        if let Some(text) = open_text {
            // The browser takes the focus; handing it back would undo that.
            self.close_check(false);
            self.send(vec![Intent::OpenText(text)]);
            ui.close_window();
        } else if close {
            self.close_check(true);
            ui.close_window();
        }
    }

    /// A door that did not open. Shown as the status notice, because the person
    /// who expected that door needs to hear that it is not there.
    pub fn report_door_failure(&mut self, why: String) {
        self.door_failures.push(why);
    }

    pub fn set_waker_slot(&mut self, slot: crate::worker::WakerSlot) {
        self.waker_slot = Some(slot);
    }

    /// Where results arrive. Drained on every frame, so a wake is all the
    /// worker needs to make them visible.
    pub fn listen(&mut self, rx: std::sync::mpsc::Receiver<Msg>) {
        self.incoming = Some(rx);
    }

    fn drain_incoming(&mut self) {
        let Some(rx) = &self.incoming else { return };
        let msgs: Vec<Msg> = rx.try_iter().collect();
        for m in msgs {
            match m {
                Msg::Docs(docs) => self.state.on_docs(docs),
                Msg::Notice(text) => self.state.notice = Some(text),
                Msg::Check(c) => self.on_check(c),
                Msg::ReloadSettings => self.reload_settings(),
                Msg::State(s) => {
                    let was_up = matches!(self.state.state, ServerState::Up(_));
                    self.state.on_state(*s);
                    if !was_up && matches!(self.state.state, ServerState::Up(_)) {
                        // The server just came up: anything waiting can go.
                        let queued = self.state.take_queued();
                        self.send(queued);
                    }
                }
                Msg::Intents(intents) if intents.is_empty() => {
                    // A door fired and had nothing to open (an empty clipboard).
                    // Silence would look like a broken shortcut.
                    self.state.notice =
                        Some("the clipboard is empty — copy a paragraph first".into());
                }
                Msg::Intents(intents) => {
                    // Two intents are the window's own: quitting, and opening
                    // the file picker (a CPUI dialog, not a worker job).
                    let mut for_worker = Vec::with_capacity(intents.len());
                    for intent in intents {
                        match intent {
                            Intent::Quit => self.quit_requested = true,
                            Intent::OpenFileDialog => self.open_file = true,
                            other => for_worker.push(other),
                        }
                    }
                    self.send(for_worker);
                }
            }
        }
    }

    /// Builds or refreshes the menu-bar extra. Runs on the first frame and
    /// whenever the document list or the server state changed, and never before
    /// the app has a window: the audit found trays created too early can fail to
    /// appear at all on macOS.
    fn sync_tray(&mut self, want_tray: bool) {
        if !want_tray {
            return;
        }
        let shortcuts = self.hotkey.as_ref().map(|h| h.active()).unwrap_or_default();
        let key = TrayKey::of(&self.state.docs, &self.state.state, shortcuts.clone());
        if self.tray.is_some() && self.tray_shown.as_ref() == Some(&key) {
            return;
        }
        let entries = crate::tray::rebuild_menu_with(&self.state.docs, &self.state.state, &shortcuts);
        match &self.tray {
            Some(guard) => {
                if let Err(why) = guard.tray().set_entries(&entries) {
                    self.door_failures.push(format!("menu bar: {why}"));
                }
            }
            None => {
                match crate::tray::install(&entries, self.sender(), crate::waker_slot()) {
                    Ok(guard) => self.tray = Some(guard),
                    Err(why) => self.door_failures.push(format!("menu bar: {why}")),
                }
            }
        }
        self.tray_shown = Some(key);
    }

    fn install_waker(&mut self, ui: &Ui<'_>) {
        if let Some(slot) = &self.waker_slot {
            if let Ok(mut g) = slot.lock() {
                if g.is_none() {
                    *g = Some(ui.waker());
                }
            }
        }
    }

    pub fn attach(&mut self, tx: Sender<Msg>) {
        self.tx = Some(tx);
    }

    /// Records where documents were opened instead of opening them.

    pub fn set_clipboard(&mut self, read: Clipboard) {
        self.clipboard = read;
    }

    pub fn set_state_for_test(&mut self, state: ServerState) {
        self.state.on_state(state);
    }

    pub fn on_docs(&mut self, docs: Vec<DocRow>) {
        self.state.on_docs(docs);
    }

    /// The button and the hotkey both land here.
    pub fn press_new_from_clipboard_for_test(&mut self) {
        self.new_from_clipboard = true;
    }

    fn send(&self, intents: Vec<Intent>) {
        if intents.is_empty() {
            return;
        }
        if let Some(tx) = &self.tx {
            let _ = tx.send(Msg::Intents(intents));
        }
    }

    /// Opening is the worker's job. Doing it here ran `pgrep` × 5, an
    /// `osascript` with no timeout and `/usr/bin/open` — up to minutes of frozen
    /// window, and, the first time, a macOS Automation prompt nobody could
    /// answer because the app was blocked. The tray already did it this way.
    fn open_selected(&mut self) {
        let Some(id) = self.state.selected_row().map(|r| r.id.clone()) else {
            self.state.notice = Some("nothing selected".into());
            return;
        };
        self.send(vec![Intent::OpenDoc(id)]);
    }

    fn new_document_from_clipboard(&mut self) {
        match (self.clipboard)() {
            Some(text) if !text.trim().is_empty() => self.send(vec![Intent::OpenText(text)]),
            _ => self.state.notice = Some("the clipboard is empty".into()),
        }
    }

    fn take_dropped(&mut self, ui: &Ui<'_>) {
        let dropped = ui.dropped_files().to_vec();
        if dropped.is_empty() {
            return;
        }
        self.take_paths(dropped);
    }

    /// A drop and the file picker take the same path: classify, send what can
    /// open, name what cannot in one sentence. Ten rejected files must not
    /// produce ten toasts, and a picker that ignores a PDF looks broken.
    /// Relative paths become absolute: `docstore.create` refuses anything else
    /// (docstore.py:91), and a path relative to the shell that launched the app
    /// means nothing to the server.
    pub fn take_paths(&mut self, paths: Vec<std::path::PathBuf>) {
        let mut intents = Vec::new();
        let mut refused = Vec::new();
        for p in paths {
            let p = p
                .is_absolute()
                .then_some(p.clone())
                .or_else(|| std::env::current_dir().ok().map(|cwd| cwd.join(&p)))
                .unwrap_or(p);
            match refuse_non_text(&p) {
                Some(why) => refused.push(why),
                None => intents.push(Intent::OpenPath(p)),
            }
        }
        if !refused.is_empty() {
            self.state.notice = Some(if refused.len() == 1 {
                refused.remove(0)
            } else {
                format!("{} files skipped: {}", refused.len(), refused.join("; "))
            });
        }
        self.send(intents);
    }

    fn status_line(&self) -> String {
        let base = lifecycle::describe(&self.state.state);
        // Say what the person can do. The app restarts only its own checkout's
        // server, and only one that reports its pid; anything else gets advice.
        match &self.state.state {
            ServerState::Stale { why: crate::lifecycle::Stale::OtherCheckout, .. } => {
                format!("{base}. Stop it there, or open this checkout with PROSE_REPO")
            }
            ServerState::Stale { why: crate::lifecycle::Stale::OlderCode, health: Some(_) } => {
                format!("{base}. Restart it to load the new code")
            }
            ServerState::Stale { why: crate::lifecycle::Stale::OlderCode, .. } => {
                format!("{base}. Restart it, then press Refresh")
            }
            ServerState::Stale { why: crate::lifecycle::Stale::NoHealth { .. }, .. } => {
                format!("{base}. Restart it, then press Refresh")
            }
            _ => base,
        }
    }
}

impl App for WindowApp {
    fn close_requested(&mut self, window: Window) -> bool {
        if window == Window::named("check") {
            self.close_check(true);
        }
        true
    }

    fn ui(&mut self, ui: &mut Ui<'_>) {
        self.install_waker(ui);
        self.drain_incoming();
        self.try_finder_door();
        let want_tray = self.with_tray;
        self.sync_tray(want_tray);
        if !self.door_failures.is_empty() {
            let why = self.door_failures.join("; ");
            self.state.notice = Some(format!("not available: {why}"));
            self.door_failures.clear();
        }
        if !self.sent_initial {
            self.sent_initial = true;
            let mut first = std::mem::take(&mut self.initial);
            first.push(Intent::Refresh);
            self.send(first);
        }

        let panel = Window::named("check");
        if !ui.is_window_open(panel) {
            if let Some(pid) = self.pending_focus_return.take() {
                crate::float::return_focus(pid);
            }
        }
        if let Some(at) = self.check_open_at.take() {
            let (w, h) = crate::hotkey::PANEL_SIZE;
            let mut options = Options::new(crate::float::PANEL_TITLE).size(w, h).resizable(false);
            if let Some((x, y)) = at {
                options = options.position(x, y);
            }
            ui.open_window(panel, options);
        }
        if ui.window() == panel || self.panel_in_main {
            self.check_ui(ui);
            return;
        }

        // While the search field has the focus it claims Up, Down and Return
        // for its own cursor. In a one-line field those do nothing a person
        // would miss, and here they mean "move through the results" and "open
        // this one", as in any launcher — so the raw keys are read then. Any
        // other time (a context menu open, a button focused) the claim stands,
        // or Return in the menu would also open the document.
        let mut keys = Vec::new();
        for k in [Key::Down, Key::Up, Key::Enter] {
            let pressed = if self.search_focused {
                ui.input().keys.contains(&k)
            } else {
                ui.key_pressed(k)
            };
            if pressed {
                keys.push(k);
            }
        }
        for k in keys {
            match k {
                Key::Down => self.state.select_next(),
                Key::Up => self.state.select_prev(),
                Key::Enter => self.open_selected(),
                _ => {}
            }
        }
        if ui.key_pressed(Key::Escape) && !self.state.query.is_empty() {
            self.state.set_query(String::new());
        }

        if self.new_from_clipboard {
            self.new_from_clipboard = false;
            self.new_document_from_clipboard();
        }
        if self.refresh {
            self.refresh = false;
            self.send(vec![Intent::Refresh]);
        }
        if self.restart {
            self.restart = false;
            self.send(vec![Intent::StartServer]);
        }
        if self.restart_stale {
            self.restart_stale = false;
            self.send(vec![Intent::RestartServer]);
        }

        // The same commands the toolbar offers, reachable by keyboard.
        if ui.action(Command::Refresh) {
            self.send(vec![Intent::Refresh]);
        }
        if ui.action(Command::NewFromClipboard) {
            self.new_document_from_clipboard();
        }
        if ui.action(Command::OpenFile) {
            self.open_file = true;
        }
        if ui.action(Command::OpenSelected) {
            self.open_selected();
        }

        self.take_dropped(ui);

        let notice = self.state.notice.take();
        let status = self.status_line();
        let failed = lifecycle::failure_detail(&self.state.state);
        let visible = self.state.visible();
        let total = self.state.docs.len();
        let selected = self.state.selected;
        let pending = self.state.pending;
        let healthy = matches!(self.state.state, ServerState::Up(_));
        // A button only where pressing it can change something. "Start" helps
        // when nothing is running. "Restart server" only for this checkout's
        // server running older code, which reports its pid: another checkout's
        // server, or one without /api/health, is not the app's to stop, so
        // there the banner gives advice instead.
        let can_restart = matches!(
            self.state.state,
            ServerState::Unknown | ServerState::Failed { .. }
        );
        let can_restart_stale = matches!(
            self.state.state,
            ServerState::Stale { why: crate::lifecycle::Stale::OlderCode, health: Some(_) }
        );
        let t = ui.theme();
        let dot = status_color(&self.state.state, pending, &t);
        let mut query = self.state.query.clone();

        ui.container(Style::column().h_fill().w_fill()).children(|ui| {
            // Toolbar: search takes the width; the status dot and two icon
            // buttons sit at the end, the way a Mac toolbar reads.
            ui.row().w_fill().px(12).pt(12).pb(10).gap(6).items_center().children(|ui| {
                let placeholder = if total == 0 {
                    "Search documents".to_string()
                } else {
                    format!("Search {total} documents")
                };
                let field = ui
                    .text_input(&mut query)
                    .icon(IconName::Search)
                    .placeholder(placeholder)
                    .clearable()
                    .autofocus()
                    .w_fill()
                    .response();
                self.search_focused = field.focused();

                // The status is a dot; the sentence is its tooltip and its
                // accessible name. Clicking it refreshes, since "is it up?"
                // is the question the dot answers.
                let r = ui
                    .canvas(22, 22)
                    .aria_role(cpui::accesskit::Role::Button)
                    .aria_label(&status)
                    .paint(|p| {
                        let (w, h) = p.size();
                        let d = 8.0;
                        p.rounded(Rect::new((w - d) / 2.0, (h - d) / 2.0, d, d), d / 2.0, dot);
                    });
                ui.tooltip(&r, &status);
                if r.clicked() {
                    if can_restart {
                        self.restart = true;
                    } else {
                        self.refresh = true;
                    }
                }

                let r = ui
                    .button("New from clipboard")
                    .icon(IconName::Clipboard)
                    .icon_only()
                    .ghost()
                    .tooltip("New from clipboard  ⌘N")
                    .response();
                if r.clicked() {
                    self.new_from_clipboard = true;
                }
                let r = ui
                    .button("Open file…")
                    .icon(IconName::FileOpen)
                    .icon_only()
                    .ghost()
                    .tooltip("Open file…  ⌘O")
                    .response();
                if r.clicked() {
                    self.open_file = true;
                }
            });

            // Only a server that needs the person gets words on screen.
            if !healthy && !pending && !matches!(self.state.state, ServerState::Starting { .. }) {
                ui.row()
                    .w_fill()
                    .px(12)
                    .pb(10)
                    .gap(8)
                    .items_center()
                    .children(|ui| {
                        ui.container(Style::column().w_fill().gap(2)).children(|ui| {
                            match &failed {
                                // The status sentence repeats the reason; the
                                // detail already leads with it.
                                Some(detail) => {
                                    ui.text("The editor server didn’t start").text_sm().font_medium();
                                    ui.text(detail).text_sm().muted();
                                }
                                None => {
                                    ui.text(&status).text_sm();
                                }
                            }
                        });
                        if can_restart {
                            let label = if matches!(self.state.state, ServerState::Failed { .. }) {
                                "Try again"
                            } else {
                                "Start the server"
                            };
                            if ui.button(label).small().clicked() {
                                self.restart = true;
                            }
                        }
                        if can_restart_stale && ui.button("Restart server").small().clicked() {
                            self.restart_stale = true;
                        }
                    });
            }

            ui.separator();

            if total == 0 {
                empty_state(ui);
            } else if visible.is_empty() {
                ui.container(Style::column().w_fill().h_fill().p(24).gap(4).items_center())
                    .children(|ui| {
                        ui.text(format_args!("Nothing matches “{}”", self.state.query.trim()));
                        ui.text("Esc clears the search").text_sm().muted();
                    });
            } else {
                let docs = &self.state.docs;
                let mut clicked = None;
                let mut right_clicked = None;
                let mut chosen: Option<Intent> = None;
                let link_base = self.state.base();
                // Edge to edge: the list owns the window's width, and each row
                // carries its own inset, so the scroll bar sits on the edge.
                ui.list(visible.len()).row_height(52).fill().show(|ui, i| {
                    let row = &docs[visible[i]];
                    let bg = if selected == Some(i) {
                        t.background.mix(t.accent, 0.14)
                    } else {
                        t.background
                    };
                    let style = Style::column()
                        .w_fill()
                        .h_fill()
                        .px(16)
                        .py(8)
                        .gap(2)
                        .bg(bg);
                    let (_, r) = ui.container(style).children_with_response(|ui| {
                        ui.text(&row.title).font_medium().truncate().w_fill();
                        ui.row().w_fill().gap(8).children(|ui| {
                            ui.text(format_args!("{} words · {}", row.words, row.lang.to_uppercase()))
                                .text_sm()
                                .muted()
                                .w_fill();
                            ui.text(&row.opened).text_sm().muted();
                        });
                    });
                    if r.clicked() {
                        clicked = Some(i);
                    }
                    // Right-click selects the row first, as Finder does, so
                    // the highlight shows which document the menu is about.
                    if r.secondary_clicked() {
                        right_clicked = Some(i);
                    }
                    ui.context_menu(&r).children(|ui| {
                        row_menu(ui, row, &link_base, &mut chosen);
                    });
                });
                if let Some(i) = right_clicked {
                    self.state.selected = Some(i);
                }
                if let Some(i) = clicked {
                    self.state.selected = Some(i);
                    self.open_selected();
                }
                if let Some(action) = chosen {
                    self.send(vec![action]);
                }
            }

            ui.separator();
            ui.row().w_fill().px(16).py(6).gap(8).items_center().children(|ui| {
                let count = if visible.len() == total {
                    format!("{total} document{}", if total == 1 { "" } else { "s" })
                } else {
                    format!("{} of {total}", visible.len())
                };
                ui.text(count).text_sm().muted().w_fill();
                if pending {
                    ui.spinner().size(12);
                }
                ui.text("Drop a .md file to add").text_sm().muted();
            });
        });

        self.state.set_query(query);

        if self.quit_requested {
            self.quit_requested = false;
            ui.quit();
        }

        if self.open_file {
            self.open_file = false;
            ui.show_file_dialog("open", cpui::FileDialog::open_file());
        }
        if let Some(paths) = ui.file_dialog_result("open") {
            let paths = paths.to_vec();
            self.take_paths(paths);
        }

        if let Some(text) = notice {
            ui.toast(text);
        }
    }
}

/// One tell: its name and value, and under them the gauge. Fired tells carry
/// their multiple of the human limit, but only from 1.1×: "1.0×" next to a
/// red value reads as "not really", which is the opposite of what fired means.
fn signal_row(ui: &mut Ui<'_>, s: &crate::check::Signal, t: &Theme) {
    let (_, r) = ui.container(Style::column().w_fill().gap(5)).children_with_response(|ui| {
        ui.container(Style::row().w_fill().justify_between().items_center()).children(|ui| {
            let name = ui.text(s.name).text_sm();
            if s.fired {
                name.font_medium();
            } else {
                name.muted();
            }
            ui.row().gap(6).items_center().children(|ui| {
                if let (true, Some(r)) = (s.fired, s.ratio) {
                    if r >= 1.1 {
                        ui.text(format_args!("{r:.1}×")).text_sm().font_semibold().text_color(t.danger);
                    }
                }
                let value = ui.text(format_args!("{} {}", s.value, s.unit)).text_sm().mono();
                if s.fired {
                    value.text_color(t.danger);
                } else {
                    value.muted();
                }
            });
        });
        gauge(ui, s.ratio, s.fired, t);
    });
    ui.tooltip(&r, &s.limit);
}

/// How far a tell leans toward AI, against the human limit. The track spans
/// 0–3× the limit; the tick is the limit itself, so a fill that crosses it is
/// a tell that fired. A tell too short to measure gets only the track.
fn gauge(ui: &mut Ui<'_>, ratio: Option<f64>, fired: bool, t: &Theme) {
    const SPAN: f64 = 3.0;
    let track = t.muted;
    let fill = if fired { t.danger } else { t.muted_foreground.mix(t.background, 0.45) };
    let tick = t.foreground.mix(t.background, 0.35);
    ui.canvas(crate::hotkey::PANEL_SIZE.0 as f32 - 32.0, 6.0).paint(|p| {
        let (w, h) = p.size();
        p.rounded(Rect::new(0.0, 0.0, w, h), h / 2.0, track);
        let Some(r) = ratio else { return };
        let fw = (r.clamp(0.0, SPAN) / SPAN) as f32 * w;
        if fw > 0.5 {
            p.rounded(Rect::new(0.0, 0.0, fw.max(h), h), h / 2.0, fill);
        }
        let x = w / SPAN as f32;
        p.rounded(Rect::new(x - 1.0, -2.0, 2.0, h + 4.0), 1.0, tick);
    });
}

/// The right-click menu of one row. Copying happens here, on the spot; what
/// needs the server or Finder comes back as an intent for the worker.
fn row_menu(ui: &mut Ui<'_>, row: &DocRow, base: &str, chosen: &mut Option<Intent>) {
    if ui.menu_item("Open in Editor").icon(IconName::ExternalLink).clicked() {
        *chosen = Some(Intent::OpenDoc(row.id.clone()));
    }
    if let Some(path) = &row.path {
        if ui.menu_item("Show in Finder").icon(IconName::FolderOpen).clicked() {
            *chosen = Some(Intent::ShowFile { path: path.into(), reveal: true });
        }
        if ui.menu_item("Open Source File").icon(IconName::FileText).clicked() {
            *chosen = Some(Intent::ShowFile { path: path.into(), reveal: false });
        }
    }
    ui.menu_separator();
    if ui.menu_item("Copy Link").icon(IconName::Link).clicked() {
        ui.copy_text(format!("{base}/d/{}", row.id));
    }
    if ui.menu_item("Copy Title").icon(IconName::Copy).clicked() {
        ui.copy_text(&row.title);
    }
    if let Some(path) = &row.path {
        if ui.menu_item("Copy File Path").icon(IconName::File).clicked() {
            ui.copy_text(path);
        }
    }
    ui.menu_separator();
    // No confirmation: the server moves the files to the Trash, so Finder's
    // Put Back undoes it, the same contract as ⌘⌫ in Finder.
    if ui.menu_item("Move to Trash").icon(IconName::Trash).danger().clicked() {
        *chosen = Some(Intent::TrashDoc {
            id: row.id.clone(),
            title: row.title.clone(),
        });
    }
}

/// Green when the server answers, amber while something is moving or the
/// server needs a restart, red when it failed, grey before the first check.
fn status_color(state: &ServerState, pending: bool, t: &Theme) -> cpui::Color {
    match state {
        ServerState::Up(_) if pending => t.warning,
        ServerState::Up(_) => t.success,
        ServerState::Starting { .. } | ServerState::Stale { .. } => t.warning,
        ServerState::Failed { .. } => t.danger,
        ServerState::Unknown => t.muted_foreground,
    }
}

fn empty_state(ui: &mut Ui<'_>) {
    ui.container(Style::column().w_fill().h_fill().p(24).gap(6).items_center())
        .children(|ui| {
            ui.text("No documents yet").font_medium();
            ui.text("Paste from the clipboard (⌘N), drop a file here,").text_sm().muted();
            ui.text("or use Open With → Prose in Finder.").text_sm().muted();
            ui.text("From a terminal: prose.py open <file>").text_sm().muted();
        });
}

fn read_system_clipboard() -> Option<String> {
    // The same reader the shortcut uses. `pbpaste` was a second implementation
    // of the same thing, and a synchronous subprocess on the UI thread can stall
    // on a lazily-provided pasteboard (Universal Clipboard, a VM).
    crate::hotkey::clipboard_text()
}
