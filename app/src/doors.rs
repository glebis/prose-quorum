//! Turning a path a person chose into something the server can store, and
//! turning a failure into a sentence they can act on.
//!
//! Two rules, both from the audit: never invent a generic message where the
//! server already said something specific, and never let one bad file in a
//! drop of ten swallow the nine that were fine.

use std::path::{Path, PathBuf};

use crate::intent::Intent;

/// Reads a file as UTF-8 text, with an error a person can understand.
pub fn read_text_file(path: &Path) -> Result<String, String> {
    let bytes = match std::fs::read(path) {
        Ok(b) => b,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return Err(format!("{}: no such file", path.display()))
        }
        Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
            return Err(format!("{}: not readable (permission denied)", path.display()))
        }
        Err(e) => return Err(format!("{}: {e}", path.display())),
    };
    match String::from_utf8(bytes) {
        Ok(t) if t.trim().is_empty() => Err(format!("{}: the file is empty", path.display())),
        Ok(t) => Ok(t),
        Err(_) => Err(format!(
            "{}: not UTF-8 text — the editor takes Markdown or plain text",
            path.display()
        )),
    }
}

/// The sentence for one file: `None` when it was fine, otherwise why not.
pub fn describe_file_outcome(path: &Path, outcome: Result<String, String>) -> Option<String> {
    match outcome {
        Ok(_) => None,
        Err(detail) => Some(describe_failure(path, &detail)),
    }
}

/// Splits a mixed drop into the intents worth sending and the one sentence the
/// window shows about the rest.
pub fn collect_drops(
    results: Vec<(PathBuf, Result<String, String>)>,
) -> (Vec<Intent>, Option<String>) {
    let total = results.len();
    let mut intents = Vec::new();
    let mut refused = Vec::new();
    for (path, outcome) in results {
        match outcome {
            Ok(text) => intents.push(Intent::OpenText(text)),
            Err(detail) => refused.push(describe_failure(&path, &detail)),
        }
    }
    if refused.is_empty() {
        return (intents, None);
    }
    let notice = if total == 1 {
        refused.remove(0)
    } else {
        // Both numbers up front: "7 of 10" alone does not say whether the
        // other three were refused or merely slow.
        format!(
            "opened {} of {} ({} skipped): {}",
            intents.len(),
            total,
            refused.len(),
            refused.join("; ")
        )
    };
    (intents, Some(notice))
}

/// One sentence naming the thing that failed. When the server or the file
/// system already said something specific, that text is kept: a person who sees
/// "no sentences to measure: add at least one paragraph of prose" knows what to
/// do, and a person who sees "could not open the file" does not.
pub fn describe_failure(path: &Path, detail: &str) -> String {
    let name = path.display().to_string();
    let detail = detail.trim();

    if path.is_dir() {
        return format!("{name}: that is a directory, not a file");
    }
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        if !crate::intent::looks_like_text(path) {
            return format!("{name}: .{ext} is not text — the editor holds Markdown and plain text");
        }
    }
    if detail.is_empty() {
        if path.exists() {
            return format!("{name}: could not open it, and the reason did not come back");
        }
        return format!("{name}: no such file");
    }
    if detail.contains(&name) || detail.starts_with(&name) {
        // The detail already names the file; do not say it twice.
        return capitalize(detail);
    }
    format!("{name}: {detail}")
}

fn capitalize(s: &str) -> String {
    let mut c = s.chars();
    match c.next() {
        Some(f) => f.to_uppercase().collect::<String>() + c.as_str(),
        None => String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_detail_that_already_names_the_file_is_not_repeated() {
        let p = Path::new("/tmp/notes.md");
        let m = describe_failure(p, "/tmp/notes.md: the file is empty");
        assert_eq!(m.matches("/tmp/notes.md").count(), 1, "{m}");
        assert!(m.starts_with("/tmp/notes.md"), "{m}");
    }

    #[test]
    fn a_server_sentence_is_attributed_to_the_file() {
        let m = describe_failure(Path::new("/tmp/a.md"), "no sentences to measure");
        assert_eq!(m, "/tmp/a.md: no sentences to measure");
    }

    #[test]
    fn one_refusal_in_a_single_file_drop_is_the_whole_notice() {
        let (intents, notice) =
            collect_drops(vec![(PathBuf::from("/tmp/x.pdf"), Err("nope".into()))]);
        assert!(intents.is_empty());
        assert!(notice.unwrap().contains(".pdf is not text"));
    }

    #[test]
    fn an_all_good_drop_says_nothing() {
        let (intents, notice) =
            collect_drops(vec![(PathBuf::from("/tmp/x.md"), Ok("text".into()))]);
        assert_eq!(intents.len(), 1);
        assert_eq!(notice, None);
    }

    #[test]
    fn empty_file_is_its_own_error() {
        let dir = std::env::temp_dir().join(format!("prose-doors-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("empty.md");
        std::fs::write(&p, "   \n\n").unwrap();
        let err = read_text_file(&p).unwrap_err();
        assert!(err.contains("empty"), "{err}");
        std::fs::remove_dir_all(&dir).ok();
    }
}
