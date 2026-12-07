//! The app's own settings: the two global shortcuts. A JSON file in
//! `~/Library/Application Support/Prose/settings.json`, because an app opened
//! from Finder never sees the shell's environment, so `PROSE_HOTKEY` alone
//! could not configure it.
//!
//! Precedence, highest first: `PROSE_HOTKEY` / `PROSE_CHECK_HOTKEY`, the file,
//! the defaults. The environment still wins so a terminal launch can try a
//! combination without editing anything.

use std::path::{Path, PathBuf};
use std::time::SystemTime;

use serde::{Deserialize, Serialize};

/// Ctrl+Alt+Cmd+V: open the selection in the editor.
pub const DEFAULT_OPEN: &str = "ctrl+alt+cmd+KeyV";
/// Ctrl+Alt+Cmd+C: check the selection in the floating panel. C for "check",
/// next to V so the two are one hand-shape apart.
pub const DEFAULT_CHECK: &str = "ctrl+alt+cmd+KeyC";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// Opens the selected text as a new document in the editor. Empty turns
    /// the shortcut off.
    pub open_hotkey: String,
    /// Shows the quick AI check of the selected text. Empty turns it off.
    pub check_hotkey: String,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            open_hotkey: DEFAULT_OPEN.into(),
            check_hotkey: DEFAULT_CHECK.into(),
        }
    }
}

pub fn path() -> PathBuf {
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default();
    home.join("Library/Application Support/Prose/settings.json")
}

/// Reads `file`, then lets the environment override it. A file that does not
/// parse is reported, not ignored: the person who edited it needs to know
/// their change did not take, and the defaults are used meanwhile.
pub fn load(file: &Path) -> (Settings, Option<String>) {
    let (mut s, err) = match std::fs::read_to_string(file) {
        Ok(text) => match serde_json::from_str::<Settings>(&text) {
            Ok(s) => (s, None),
            Err(e) => (
                Settings::default(),
                Some(format!("{} does not parse ({e}); using the defaults", file.display())),
            ),
        },
        Err(_) => (Settings::default(), None),
    };
    if let Some(v) = env_nonempty("PROSE_HOTKEY") {
        s.open_hotkey = v;
    }
    if let Some(v) = env_nonempty("PROSE_CHECK_HOTKEY") {
        s.check_hotkey = v;
    }
    (s, err)
}

/// For a reload while running: `Err` when the file is missing or does not
/// parse, so the caller keeps the shortcuts that work rather than falling back
/// to the defaults mid-edit (a half-saved file, an editor that deletes before
/// writing). The defaults are for a first launch only.
pub fn load_for_reload(file: &Path) -> Result<Settings, Option<String>> {
    let text = std::fs::read_to_string(file).map_err(|_| None)?;
    let mut s: Settings = serde_json::from_str(&text).map_err(|e| {
        Some(format!("{} does not parse ({e}); kept the current shortcuts", file.display()))
    })?;
    if let Some(v) = env_nonempty("PROSE_HOTKEY") {
        s.open_hotkey = v;
    }
    if let Some(v) = env_nonempty("PROSE_CHECK_HOTKEY") {
        s.check_hotkey = v;
    }
    Ok(s)
}

fn env_nonempty(key: &str) -> Option<String> {
    std::env::var(key).ok().filter(|v| !v.trim().is_empty())
}

/// Writes the defaults if there is no file yet, so "Edit shortcuts…" always
/// opens something with the keys spelled out.
pub fn ensure_file(file: &Path) -> std::io::Result<()> {
    if file.exists() {
        return Ok(());
    }
    if let Some(dir) = file.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let body = serde_json::to_string_pretty(&Settings::default()).expect("settings serialize");
    std::fs::write(file, body + "\n")
}

/// When the file last changed, or `None` if it is absent. Polled by `watch`.
pub fn stamp(file: &Path) -> Option<SystemTime> {
    std::fs::metadata(file).and_then(|m| m.modified()).ok()
}

/// Calls `changed` whenever the file's modification time moves. A poll every
/// second, not FSEvents: one stat a second costs nothing, and editors that
/// save by replacing the file (most of them) confuse a file-level watch.
pub fn watch(file: PathBuf, changed: impl Fn() + Send + 'static) {
    let _ = std::thread::Builder::new()
        .name("prose-settings".into())
        .spawn(move || {
            let mut last = stamp(&file);
            loop {
                std::thread::sleep(std::time::Duration::from_secs(1));
                let now = stamp(&file);
                if now != last {
                    last = now;
                    changed();
                }
            }
        });
}

/// `⌃⌥⌘V` for a menu or a tooltip, from the same spelling the file uses.
/// Falls back to the spec itself when it does not parse; the parse error is
/// reported elsewhere.
pub fn symbols(spec: &str) -> String {
    let mut out = String::new();
    let tokens: Vec<&str> = spec.split('+').map(str::trim).collect();
    let Some((key, mods)) = tokens.split_last() else { return spec.into() };
    for m in mods {
        out.push_str(match m.to_ascii_lowercase().as_str() {
            "ctrl" | "control" => "⌃",
            "alt" | "option" | "opt" => "⌥",
            "shift" => "⇧",
            "cmd" | "command" | "super" | "meta" => "⌘",
            _ => return spec.into(),
        });
    }
    let k = key
        .strip_prefix("Key")
        .or_else(|| key.strip_prefix("Digit"))
        .unwrap_or(key);
    out.push_str(&k.to_uppercase());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_partial_file_keeps_the_other_default() {
        let s: Settings = serde_json::from_str(r#"{"check_hotkey": "cmd+shift+F5"}"#).unwrap();
        assert_eq!(s.open_hotkey, DEFAULT_OPEN);
        assert_eq!(s.check_hotkey, "cmd+shift+F5");
    }

    #[test]
    fn a_broken_file_is_reported_and_the_defaults_used() {
        let dir = std::env::temp_dir().join(format!("prose-settings-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let f = dir.join("settings.json");
        std::fs::write(&f, "{ nope").unwrap();
        let (s, err) = load(&f);
        assert!(err.unwrap().contains("does not parse"));
        assert_eq!(s.check_hotkey, DEFAULT_CHECK);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_reload_of_a_broken_or_missing_file_is_refused_not_defaulted() {
        let dir = std::env::temp_dir().join(format!("prose-reload-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let f = dir.join("settings.json");
        assert_eq!(load_for_reload(&f), Err(None), "missing: keep quietly");
        std::fs::write(&f, r#"{"open_hotkey": "cmd+shift+"#).unwrap();
        assert!(load_for_reload(&f).unwrap_err().unwrap().contains("kept the current"));
        std::fs::write(&f, r#"{"open_hotkey": "cmd+shift+KeyO"}"#).unwrap();
        assert_eq!(load_for_reload(&f).unwrap().open_hotkey, "cmd+shift+KeyO");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn symbols_read_like_a_mac_menu() {
        assert_eq!(symbols("ctrl+alt+cmd+KeyV"), "⌃⌥⌘V");
        assert_eq!(symbols("cmd+shift+F5"), "⌘⇧F5");
    }
}
