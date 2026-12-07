//! Every door — argv, a dropped file, a Finder open, a hotkey, a menu click —
//! becomes one of these. Pure functions only: classifying an input must not do
//! I/O, so a door that misbehaves cannot hang the window thread.

use std::path::{Path, PathBuf};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Intent {
    /// A file from argv, a drop, or Finder.
    OpenPath(PathBuf),
    /// Text itself — `--text`, or the clipboard.
    OpenText(String),
    /// A document already in the store.
    OpenDoc(String),
    /// Ask the server what it has.
    Refresh,
    /// Start the server when nothing answers.
    StartServer,
    /// Stop this checkout's stale server and start a fresh one
    /// ([`crate::lifecycle::restart`]).
    RestartServer,
    /// Take the clipboard and make a document — the menu's and the shortcut's
    /// version of the window's button, decided on the worker so the doors do
    /// not each need a clipboard dependency.
    NewFromClipboard,
    /// Show the system file picker. The window owns this: the picker is CPUI's.
    OpenFileDialog,
    /// Quit. Only the menu bar offers this; the window closes to the menu bar.
    Quit,
    /// Move a document's files to the macOS Trash (the server's
    /// `/api/doc/delete`). `title` is only for the sentence that confirms it.
    TrashDoc { id: String, title: String },
    /// A document's source file in Finder: selected in its folder when
    /// `reveal`, opened in its default app otherwise. Needs no server.
    ShowFile { path: PathBuf, reveal: bool },
    /// The check shortcut's selection: quick metrics for the floating panel
    /// (`POST /api/evaluate`). Nothing is stored.
    CheckText(String),
    /// The panel's "Check structure": the slow, model-backed rarity
    /// percentile (`POST /api/shape`).
    CheckShape(String),
    /// Open the settings file in the person's editor, writing the defaults
    /// first if there is none.
    EditSettings,
}

/// `prose [file…] [--text TEXT]`. Unknown flags are ignored, not an error:
/// `open -a Prose --args …` and Finder both add arguments of their own.
pub fn from_argv<I, S>(argv: I) -> Vec<Intent>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut out = Vec::new();
    let mut it = argv.into_iter().map(|s| s.as_ref().to_string()).collect::<Vec<_>>();
    it.remove(0); // argv[0] is the binary
    let mut i = 0;
    while i < it.len() {
        let a = &it[i];
        if a == "--text" {
            if let Some(v) = it.get(i + 1) {
                out.push(Intent::OpenText(v.clone()));
                i += 2;
            } else {
                i += 1;
            }
        } else if let Some(p) = from_url(a) {
            out.push(Intent::OpenPath(p));
            i += 1;
        } else if a.starts_with('-') {
            i += 1;
        } else {
            out.push(Intent::OpenPath(PathBuf::from(a)));
            i += 1;
        }
    }
    out
}

/// `file://…` → path. Anything else (https, plain text) is None.
pub fn from_url(raw: &str) -> Option<PathBuf> {
    let rest = raw.strip_prefix("file://")?;
    // `file:///a/b` keeps the leading slash; `file://host/a` would not, but
    // macOS only ever hands us the local form.
    Some(PathBuf::from(unescape_path(rest)))
}

/// Percent-decoding, `%20`-style, UTF-8 aware. Invalid escapes are left alone.
pub fn unescape_path(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok();
            if let Some(v) = hex.and_then(|h| u8::from_str_radix(h, 16).ok()) {
                out.push(v);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The editor page for a document. Opening always lands in the browser.
pub fn open_doc_url(base: &str, id: &str) -> String {
    format!("{}/d/{id}", base.trim_end_matches('/'))
}

/// The extension-based gate the window uses before it posts anything: the
/// server stores Markdown, and telling someone their `.pdf` is not text is
/// friendlier than a 400.
/// The extensions `docstore.create` accepts (docstore.py:91). Anything else —
/// `.mdx`, `.rst`, a PDF, an extension-less file — is refused by the server with
/// a 400, so it is refused here first, where the person gets a sentence instead
/// of an HTTP status.
pub fn looks_like_text(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|e| e.to_str())
            .map(str::to_ascii_lowercase)
            .as_deref(),
        Some("md" | "markdown" | "txt")
    )
}
