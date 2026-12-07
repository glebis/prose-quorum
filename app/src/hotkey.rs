//! The selection doors: two global shortcuts, wherever the person is. One
//! opens the selected text in the editor; the other shows a quick AI check of
//! it in a floating panel, for "is this AI?" without leaving the page.
//!
//! Shaped by the audit rather than by taste:
//!
//! * `GlobalHotKeyEvent::set_event_handler` is used instead of polling
//!   `GlobalHotKeyEvent::receiver()`. CPUI's loop sleeps when nothing is
//!   happening, so a polled channel would make the shortcut look dead until the
//!   mouse moved. The handler wakes the window directly.
//! * The handler runs on the main thread and never blocks it: taking the
//!   selection means waiting for the person to let go of the keys and for the
//!   other app to answer ⌘C (up to ~1.4 s), so that happens on a thread. Only
//!   the cheap facts that must be read *now* — which app is in front, where
//!   the pointer is — are read in the handler itself.
//! * One handler for both shortcuts, dispatching through a table, so the
//!   settings file can change the combinations without a second handler.

use std::collections::HashMap;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

use arboard::Clipboard;
use global_hotkey::hotkey::{Code, HotKey, Modifiers};
use global_hotkey::{GlobalHotKeyEvent, GlobalHotKeyManager, HotKeyState};

use crate::intent::Intent;
use crate::selection::Captured;
use crate::settings::Settings;
use crate::ui_window::{CheckMsg, Msg};

/// Kept for callers that predate the settings file.
pub const DEFAULT_HOTKEY: &str = crate::settings::DEFAULT_OPEN;

/// The check panel's size; the hotkey places it before the window exists.
pub const PANEL_SIZE: (f64, f64) = (340.0, 420.0);

const NEEDS_ACCESS: &str = "Prose needs Accessibility access to copy the selection. \
Turn it on in System Settings → Privacy & Security → Accessibility, then press the shortcut again.";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Action {
    OpenSelection,
    CheckSelection,
}

impl Action {
    pub fn label(self) -> &'static str {
        match self {
            Action::OpenSelection => "Open selection",
            Action::CheckSelection => "Check selection",
        }
    }
}

/// Parses `ctrl+alt+cmd+KeyV` into a `HotKey`, naming the token that failed.
///
/// `global_hotkey` parses the same string, but its errors say "couldn't
/// recognize" without quoting what to look at, and this string is configurable
/// through `PROSE_HOTKEY` — a person editing it deserves to be told which word
/// is wrong.
pub fn parse_hotkey(s: &str) -> Result<HotKey, String> {
    let s = s.trim();
    if s.is_empty() {
        return Err("the hotkey is empty".into());
    }
    let tokens: Vec<&str> = s.split('+').map(str::trim).collect();
    let mut mods = Modifiers::empty();
    let mut key: Option<Code> = None;

    for (i, token) in tokens.iter().enumerate() {
        let is_last = i == tokens.len() - 1;
        if !is_last {
            match token.to_ascii_lowercase().as_str() {
                "ctrl" | "control" => mods |= Modifiers::CONTROL,
                "alt" | "option" | "opt" => mods |= Modifiers::ALT,
                "shift" => mods |= Modifiers::SHIFT,
                "cmd" | "command" | "super" | "meta" => mods |= Modifiers::META,
                "" => return Err(format!("empty modifier in \"{s}\" (a doubled +?)")),
                other => {
                    return Err(format!(
                        "\"{other}\" is not a modifier — use ctrl, alt, shift or cmd"
                    ))
                }
            }
            continue;
        }
        // The last token is the key. Accept the DOM code name, and the friendlier
        // one-letter form, so both "KeyV" and "v" work.
        let code = match token.len() {
            1 => letter_code(token.chars().next().unwrap()),
            _ => code_named(token),
        };
        key = match code {
            Some(c) => Some(c),
            None => {
                return Err(format!(
                    "\"{token}\" is not a key this app knows — use a letter, a digit or KeyV/F5/Enter"
                ))
            }
        };
    }

    match key {
        Some(k) if !mods.is_empty() => Ok(HotKey::new(Some(mods), k)),
        Some(_) => Err(format!(
            "\"{s}\" has no modifier — a bare key would fire while typing"
        )),
        None => Err(format!("no key in \"{s}\"")),
    }
}

fn letter_code(c: char) -> Option<Code> {
    let upper = c.to_ascii_uppercase();
    let by_letter = match upper {
        'A' => Code::KeyA,
        'B' => Code::KeyB,
        'C' => Code::KeyC,
        'D' => Code::KeyD,
        'E' => Code::KeyE,
        'F' => Code::KeyF,
        'G' => Code::KeyG,
        'H' => Code::KeyH,
        'I' => Code::KeyI,
        'J' => Code::KeyJ,
        'K' => Code::KeyK,
        'L' => Code::KeyL,
        'M' => Code::KeyM,
        'N' => Code::KeyN,
        'O' => Code::KeyO,
        'P' => Code::KeyP,
        'Q' => Code::KeyQ,
        'R' => Code::KeyR,
        'S' => Code::KeyS,
        'T' => Code::KeyT,
        'U' => Code::KeyU,
        'V' => Code::KeyV,
        'W' => Code::KeyW,
        'X' => Code::KeyX,
        'Y' => Code::KeyY,
        'Z' => Code::KeyZ,
        '0' => Code::Digit0,
        '1' => Code::Digit1,
        '2' => Code::Digit2,
        '3' => Code::Digit3,
        '4' => Code::Digit4,
        '5' => Code::Digit5,
        '6' => Code::Digit6,
        '7' => Code::Digit7,
        '8' => Code::Digit8,
        '9' => Code::Digit9,
        _ => return None,
    };
    Some(by_letter)
}

fn code_named(token: &str) -> Option<Code> {
    let lower = token.to_ascii_lowercase();
    let named = match lower.as_str() {
        "enter" | "return" => Code::Enter,
        "space" => Code::Space,
        "tab" => Code::Tab,
        "escape" | "esc" => Code::Escape,
        "backspace" => Code::Backspace,
        "delete" => Code::Delete,
        "home" => Code::Home,
        "end" => Code::End,
        "pageup" => Code::PageUp,
        "pagedown" => Code::PageDown,
        "arrowup" | "up" => Code::ArrowUp,
        "arrowdown" | "down" => Code::ArrowDown,
        "arrowleft" | "left" => Code::ArrowLeft,
        "arrowright" | "right" => Code::ArrowRight,
        "f1" => Code::F1,
        "f2" => Code::F2,
        "f3" => Code::F3,
        "f4" => Code::F4,
        "f5" => Code::F5,
        "f6" => Code::F6,
        "f7" => Code::F7,
        "f8" => Code::F8,
        "f9" => Code::F9,
        "f10" => Code::F10,
        "f11" => Code::F11,
        "f12" => Code::F12,
        other => {
            // "KeyV" and "Digit3" forms.
            let stripped = other
                .strip_prefix("key")
                .or_else(|| other.strip_prefix("digit"))
                .filter(|r| r.len() == 1)?;
            return letter_code(stripped.chars().next().unwrap());
        }
    };
    Some(named)
}

/// Reads the clipboard, trimmed. `None` when it is empty, whitespace only, or
/// holds something that is not text — a copied image is not a document.
pub fn clipboard_text() -> Option<String> {
    let mut cb = Clipboard::new().ok()?;
    let text = cb.get_text().ok()?;
    if text.trim().is_empty() {
        return None;
    }
    Some(text)
}

/// The registered shortcuts. Dropping it unregisters them.
pub struct HotkeyGuard {
    manager: GlobalHotKeyManager,
    registered: Vec<(HotKey, Action, String)>,
    table: Arc<Mutex<HashMap<u32, Action>>>,
}

impl HotkeyGuard {
    /// What is live, as `(action, spec)`, for the menu bar.
    pub fn active(&self) -> Vec<(Action, String)> {
        self.registered.iter().map(|(_, a, s)| (*a, s.clone())).collect()
    }

    /// Replaces the shortcuts with `settings`'. Each one that cannot be
    /// registered is named in the returned list; the others still work. An
    /// empty spec turns that shortcut off. Main thread only.
    pub fn apply(&mut self, settings: &Settings) -> Vec<String> {
        for (hk, _, _) in self.registered.drain(..) {
            let _ = self.manager.unregister(hk);
        }
        let mut table = HashMap::new();
        let mut failures = Vec::new();
        for (action, spec) in [
            (Action::OpenSelection, &settings.open_hotkey),
            (Action::CheckSelection, &settings.check_hotkey),
        ] {
            if spec.trim().is_empty() {
                continue;
            }
            let hk = match parse_hotkey(spec) {
                Ok(hk) => hk,
                Err(why) => {
                    failures.push(format!("{}: {why}", action.label()));
                    continue;
                }
            };
            if table.contains_key(&hk.id()) {
                failures.push(format!("{}: \"{spec}\" is already the other shortcut", action.label()));
                continue;
            }
            match self.manager.register(hk) {
                Ok(()) => {
                    table.insert(hk.id(), action);
                    self.registered.push((hk, action, spec.clone()));
                }
                Err(e) => failures.push(format!(
                    "{}: \"{spec}\" is already taken by another app ({e})",
                    action.label()
                )),
            }
        }
        if let Ok(mut live) = self.table.lock() {
            *live = table;
        }
        failures
    }
}

impl Drop for HotkeyGuard {
    fn drop(&mut self) {
        for (hk, _, _) in self.registered.drain(..) {
            let _ = self.manager.unregister(hk);
        }
        GlobalHotKeyEvent::set_event_handler(None::<fn(GlobalHotKeyEvent)>);
    }
}

/// Registers the shortcuts in `settings` and routes them into the window.
/// `Err` only when the system offers no global shortcuts at all; a single
/// combination that is taken comes back in the list, so `main` can say so
/// instead of pretending the door exists.
pub fn install(
    tx: Sender<Msg>,
    waker: crate::worker::WakerSlot,
    settings: &Settings,
) -> Result<(HotkeyGuard, Vec<String>), String> {
    let manager =
        GlobalHotKeyManager::new().map_err(|e| format!("no global shortcut support: {e}"))?;
    let table: Arc<Mutex<HashMap<u32, Action>>> = Arc::default();

    let lookup = Arc::clone(&table);
    GlobalHotKeyEvent::set_event_handler(Some(move |event: GlobalHotKeyEvent| {
        if event.state() != HotKeyState::Pressed {
            return;
        }
        let Some(action) = lookup.lock().ok().and_then(|t| t.get(&event.id()).copied()) else {
            return;
        };
        // Read now, on the main thread, before anything can change them.
        let return_to = crate::float::frontmost_pid();
        let at = crate::float::panel_origin(PANEL_SIZE.0, PANEL_SIZE.1);
        let tx = tx.clone();
        let waker = waker.clone();
        let _ = std::thread::Builder::new()
            .name("prose-selection".into())
            .spawn(move || {
                let captured = crate::selection::capture();
                let untrusted = captured == Captured::NotTrusted;
                for msg in run(action, captured, return_to, at) {
                    let _ = tx.send(msg);
                }
                crate::worker::wake_slot(&waker);
                if untrusted {
                    watch_for_access(&tx, &waker);
                }
            });
    }));

    let mut guard = HotkeyGuard { manager, registered: Vec::new(), table };
    let failures = guard.apply(settings);
    Ok((guard, failures))
}

/// Polls for the Accessibility grant for up to ten minutes after a refusal,
/// so the panel can say "granted" the moment the toggle flips rather than
/// leaving the person to guess whether it took. One watcher at a time.
fn watch_for_access(tx: &Sender<Msg>, waker: &crate::worker::WakerSlot) {
    use std::sync::atomic::{AtomicBool, Ordering};
    static WATCHING: AtomicBool = AtomicBool::new(false);
    if WATCHING.swap(true, Ordering::SeqCst) {
        return;
    }
    for _ in 0..600 {
        std::thread::sleep(std::time::Duration::from_secs(1));
        if crate::selection::is_trusted(false) {
            let _ = tx.send(Msg::Check(CheckMsg::AccessGranted));
            crate::worker::wake_slot(waker);
            break;
        }
    }
    WATCHING.store(false, Ordering::SeqCst);
}

/// What a shortcut does with what it captured. Pure, so every branch is
/// tested without a keyboard.
pub fn run(
    action: Action,
    captured: Captured,
    return_to: Option<i32>,
    at: Option<(f64, f64)>,
) -> Vec<Msg> {
    match action {
        Action::OpenSelection => match captured {
            Captured::Text(t) => vec![Msg::Intents(vec![Intent::OpenText(t)])],
            Captured::Nothing => vec![Msg::Notice(
                "nothing selected — select some text, then press the shortcut".into(),
            )],
            Captured::NotTrusted => vec![Msg::Notice(NEEDS_ACCESS.into())],
        },
        // The panel opens whatever happened: it is where the person is
        // looking, and a toast in a window behind their document is not.
        Action::CheckSelection => {
            let open = Msg::Check(CheckMsg::Open { return_to, at });
            match captured {
                Captured::Text(t) => vec![open, Msg::Intents(vec![Intent::CheckText(t)])],
                Captured::Nothing => vec![
                    open,
                    Msg::Check(CheckMsg::Failed(
                        "Nothing selected. Select a passage, then press the shortcut.".into(),
                    )),
                ],
                Captured::NotTrusted => vec![open, Msg::Check(CheckMsg::NeedsAccess)],
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_default_combination_parses_with_three_modifiers() {
        let hk = parse_hotkey(DEFAULT_HOTKEY).unwrap();
        assert_eq!(hk.key, Code::KeyV);
        assert!(hk.mods.contains(Modifiers::CONTROL));
        assert!(hk.mods.contains(Modifiers::ALT));
        assert!(hk.mods.contains(Modifiers::META));
        assert!(!hk.mods.contains(Modifiers::SHIFT));
    }

    #[test]
    fn a_bad_modifier_is_named_in_the_error() {
        let err = parse_hotkey("ctrl+nonsense+KeyV").unwrap_err();
        assert!(err.contains("nonsense"), "{err}");
        assert!(err.contains("modifier"), "{err}");
    }

    #[test]
    fn a_bad_key_is_named_in_the_error() {
        let err = parse_hotkey("ctrl+alt+wat").unwrap_err();
        assert!(err.contains("wat"), "{err}");
    }

    #[test]
    fn a_single_letter_works_as_the_key() {
        let hk = parse_hotkey("cmd+shift+e").unwrap();
        assert_eq!(hk.key, Code::KeyE);
        assert!(hk.mods.contains(Modifiers::META));
        assert!(hk.mods.contains(Modifiers::SHIFT));
    }

    #[test]
    fn a_key_without_a_modifier_is_refused() {
        // Otherwise the app would swallow a keystroke a person is typing.
        let err = parse_hotkey("KeyV").unwrap_err();
        assert!(err.contains("no modifier"), "{err}");
    }

    #[test]
    fn an_empty_spec_says_it_is_empty() {
        assert!(parse_hotkey("  ").unwrap_err().contains("empty"));
    }

    #[test]
    fn option_is_an_alias_for_alt_and_control_for_ctrl() {
        let a = parse_hotkey("control+option+KeyJ").unwrap();
        let b = parse_hotkey("ctrl+alt+j").unwrap();
        assert_eq!(a.mods, b.mods);
        assert_eq!(a.key, b.key);
    }

    #[test]
    fn opening_a_selection_becomes_an_open_text_intent() {
        let msgs = run(Action::OpenSelection, Captured::Text("Hello.".into()), None, None);
        assert!(matches!(&msgs[..], [Msg::Intents(i)] if i == &vec![Intent::OpenText("Hello.".into())]));
    }

    #[test]
    fn a_check_with_nothing_selected_still_opens_the_panel_and_says_why() {
        let msgs = run(Action::CheckSelection, Captured::Nothing, Some(42), None);
        assert!(matches!(&msgs[0], Msg::Check(CheckMsg::Open { return_to: Some(42), .. })));
        assert!(matches!(&msgs[1], Msg::Check(CheckMsg::Failed(s)) if s.contains("Nothing selected")));
    }

    #[test]
    fn a_missing_permission_names_where_to_grant_it() {
        let msgs = run(Action::OpenSelection, Captured::NotTrusted, None, None);
        assert!(matches!(&msgs[0], Msg::Notice(s) if s.contains("Accessibility")));
        let msgs = run(Action::CheckSelection, Captured::NotTrusted, None, None);
        assert!(matches!(&msgs[1], Msg::Check(CheckMsg::NeedsAccess)));
    }

    #[test]
    fn function_keys_parse() {
        let hk = parse_hotkey("cmd+F5").unwrap();
        assert_eq!(hk.key, Code::F5);
    }
}
