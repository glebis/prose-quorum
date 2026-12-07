//! The released `.app` carries what it needs to run without a checkout.
//!
//! A release build puts two things in `Prose.app/Contents/Resources/`:
//! `prose-quorum/` (the Python package, `web/`, `data/`, `prose.py`) and
//! `python/` (a standalone CPython with numpy). The bundle itself may be
//! read-only (App Translocation runs a downloaded app from a read-only mount),
//! and the server writes `data/docs/` and `out/` next to its code, so the code
//! is copied once to `~/Library/Application Support/Prose/prose-quorum` and the
//! server runs from there. The copy is refreshed when the app's version
//! changes; documents a person made are never in the bundle, so a refresh never
//! touches them.
//!
//! Plain `std` only, so the tests here run on any platform.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

/// File in the installed copy that records which app build wrote it.
pub const MARKER: &str = ".prose-app-version";

/// Shipped files a person edits through the app (the Models page writes
/// `agents.json`): copied on first install, never overwritten by an update.
pub const KEEP: &[&str] = &["agents.json"];

/// What this binary calls its version: the crate version plus, in CI, the commit.
pub fn build_version() -> String {
    match option_env!("PROSE_BUILD_ID") {
        Some(id) if !id.is_empty() => format!("{}+{}", env!("CARGO_PKG_VERSION"), id),
        _ => env!("CARGO_PKG_VERSION").to_string(),
    }
}

/// `Contents/Resources` of the bundle this binary runs from, if it is in one.
pub fn resources_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    resources_for(&exe)
}

/// `<x>.app/Contents/MacOS/prose` → `<x>.app/Contents/Resources`, when that exists.
pub fn resources_for(exe: &Path) -> Option<PathBuf> {
    let contents = exe.parent()?.parent()?;
    let res = contents.join("Resources");
    res.is_dir().then_some(res)
}

/// The Python code shipped in the bundle, when this build shipped it.
pub fn bundled_repo(resources: &Path) -> Option<PathBuf> {
    let repo = resources.join("prose-quorum");
    repo.join("prose_quorum/serve.py").is_file().then_some(repo)
}

/// The interpreter shipped in the bundle, when this build shipped one.
pub fn bundled_python(resources: &Path) -> Option<PathBuf> {
    let py = resources.join("python/bin/python3");
    py.is_file().then_some(py)
}

/// Is `python` the interpreter inside a `.app`'s `Contents/Resources/python`?
pub fn is_bundled_python(python: &Path) -> bool {
    python
        .to_string_lossy()
        .contains(".app/Contents/Resources/python/")
}

/// Where the bundled code is installed so the server can write next to it.
pub fn install_dir() -> Option<PathBuf> {
    let home = std::env::var_os("HOME")?;
    Some(PathBuf::from(home).join("Library/Application Support/Prose/prose-quorum"))
}

/// Copy `src` over `dest` unless `dest` already holds this `version`.
///
/// Files are overwritten, nothing is deleted: `data/docs/`, `out/` and
/// anything else the server or a person made stay as they are, and so do the
/// files in [`KEEP`] once they exist.
pub fn install(src: &Path, dest: &Path, version: &str) -> io::Result<()> {
    let marker = dest.join(MARKER);
    if fs::read_to_string(&marker).is_ok_and(|v| v.trim() == version) {
        return Ok(());
    }
    copy_tree(src, dest, true)?;
    fs::write(marker, version)
}

fn copy_tree(src: &Path, dest: &Path, top: bool) -> io::Result<()> {
    fs::create_dir_all(dest)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let name = entry.file_name();
        let to = dest.join(&name);
        let kind = entry.file_type()?;
        if kind.is_dir() {
            copy_tree(&entry.path(), &to, false)?;
        } else if kind.is_file() {
            let kept = top && KEEP.iter().any(|k| name == *k);
            if !(kept && to.exists()) {
                fs::copy(entry.path(), &to)?;
            }
        }
    }
    Ok(())
}

/// The checkout a released app should use: the bundled code, installed to
/// Application Support. Falls back to running the bundled copy in place if the
/// install fails, so a full disk is a log line rather than a dead app.
pub fn installed_repo() -> Option<PathBuf> {
    let res = resources_dir()?;
    let src = bundled_repo(&res)?;
    let Some(dest) = install_dir() else {
        return Some(src);
    };
    match install(&src, &dest, &build_version()) {
        Ok(()) => Some(dest),
        Err(e) => {
            eprintln!(
                "prose: could not install the bundled server to {}: {e}; running it from the app bundle",
                dest.display()
            );
            Some(src)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scratch(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("prose-bundle-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    fn fake_app(root: &Path) -> PathBuf {
        let res = root.join("Prose.app/Contents/Resources");
        fs::create_dir_all(res.join("prose-quorum/prose_quorum")).unwrap();
        fs::create_dir_all(res.join("python/bin")).unwrap();
        fs::create_dir_all(root.join("Prose.app/Contents/MacOS")).unwrap();
        fs::write(res.join("prose-quorum/prose_quorum/serve.py"), "v1").unwrap();
        fs::write(res.join("python/bin/python3"), "").unwrap();
        fs::write(res.join("prose-quorum/agents.json"), "shipped").unwrap();
        res
    }

    #[test]
    fn finds_resources_and_what_they_carry() {
        let root = scratch("find");
        let res = fake_app(&root);
        let exe = root.join("Prose.app/Contents/MacOS/prose");
        assert_eq!(resources_for(&exe), Some(res.clone()));
        assert_eq!(bundled_repo(&res), Some(res.join("prose-quorum")));
        assert_eq!(bundled_python(&res), Some(res.join("python/bin/python3")));
        assert!(is_bundled_python(&res.join("python/bin/python3")));
        assert!(!is_bundled_python(Path::new("/usr/bin/env python3")));
    }

    #[test]
    fn a_plain_binary_has_no_bundle() {
        let root = scratch("plain");
        fs::create_dir_all(root.join("target/release")).unwrap();
        assert_eq!(resources_for(&root.join("target/release/prose")), None);
        let res = root.join("Resources");
        fs::create_dir_all(&res).unwrap();
        assert_eq!(bundled_repo(&res), None);
        assert_eq!(bundled_python(&res), None);
    }

    #[test]
    fn install_copies_once_per_version_and_keeps_documents() {
        let root = scratch("install");
        let res = fake_app(&root);
        let src = res.join("prose-quorum");
        let dest = root.join("support/prose-quorum");

        install(&src, &dest, "0.1.0").unwrap();
        assert_eq!(fs::read_to_string(dest.join("prose_quorum/serve.py")).unwrap(), "v1");
        fs::create_dir_all(dest.join("data/docs/a")).unwrap();
        fs::write(dest.join("data/docs/a/source.md"), "mine").unwrap();
        assert_eq!(fs::read_to_string(dest.join("agents.json")).unwrap(), "shipped");
        fs::write(dest.join("agents.json"), "my models").unwrap();

        // Same version: the installed copy is left alone.
        fs::write(src.join("prose_quorum/serve.py"), "v2").unwrap();
        install(&src, &dest, "0.1.0").unwrap();
        assert_eq!(fs::read_to_string(dest.join("prose_quorum/serve.py")).unwrap(), "v1");

        // New version: code refreshed, documents kept.
        install(&src, &dest, "0.2.0").unwrap();
        assert_eq!(fs::read_to_string(dest.join("prose_quorum/serve.py")).unwrap(), "v2");
        assert_eq!(fs::read_to_string(dest.join("data/docs/a/source.md")).unwrap(), "mine");
        assert_eq!(fs::read_to_string(dest.join("agents.json")).unwrap(), "my models");
        assert_eq!(fs::read_to_string(dest.join(MARKER)).unwrap(), "0.2.0");
    }
}
