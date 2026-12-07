//! What a person reads when something does not work. Every message here is a
//! sentence they can act on, and every one names the thing that failed.

use std::path::{Path, PathBuf};

use prose_app::doors::{describe_failure, describe_file_outcome, read_text_file};
use prose_app::intent::Intent;

#[test]
fn a_pdf_says_which_extension_and_that_it_is_not_text() {
    let m = describe_failure(Path::new("/tmp/report.pdf"), "400 the server said no");
    assert!(m.contains("report.pdf"), "{m}");
    assert!(m.contains(".pdf"), "{m}");
    assert!(m.contains("not text"), "{m}");
}

#[test]
fn a_directory_says_directory_and_names_it() {
    let dir = std::env::temp_dir().join(format!("prose-dir-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let m = describe_failure(&dir, "");
    assert!(m.contains(&*dir.display().to_string()), "{m}");
    assert!(m.contains("directory"), "{m}");
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_server_error_is_surfaced_verbatim_not_summarized() {
    let server = r#"{"error":"no sentences to measure: add at least one paragraph of prose"}"#;
    let m = describe_failure(Path::new("/tmp/notes.md"), server);
    assert!(m.contains("no sentences to measure"), "{m}");
    assert!(m.contains("notes.md"), "{m}");
}

#[test]
fn a_plain_500_is_quoted_with_its_code() {
    let m = describe_failure(Path::new("/tmp/a.md"), "HTTP 500: internal error");
    assert!(m.contains("500"), "{m}");
}

#[test]
fn a_missing_file_says_it_is_missing() {
    let m = describe_failure(Path::new("/tmp/definitely-not-here-42.md"), "");
    assert!(m.contains("definitely-not-here-42.md"), "{m}");
    assert!(m.contains("no such file") || m.contains("missing"), "{m}");
}

#[test]
fn an_empty_error_still_produces_a_sentence() {
    let dir = std::env::temp_dir().join(format!("prose-empty-err-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let p = dir.join("a.md");
    std::fs::write(&p, "text").unwrap();
    let m = describe_failure(&p, "");
    assert!(m.contains("could not open"), "{m}");
    assert!(!m.contains("  "), "double space in {m}");
    // A path that is simply gone says so instead of blaming the app.
    let gone = describe_failure(&dir.join("vanished.md"), "");
    assert!(gone.contains("no such file"), "{gone}");
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_file_that_is_not_utf8_is_named_as_such() {
    let dir = std::env::temp_dir().join(format!("prose-fail-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let p = dir.join("binary.md");
    std::fs::write(&p, [0xff, 0xfe, 0x00, 0x41]).unwrap();

    let err = read_text_file(&p).unwrap_err();
    assert!(err.contains("not UTF-8"), "{err}");

    let m = describe_file_outcome(&p, Err(err)).expect("a failure must produce a sentence");
    assert!(m.contains("not UTF-8") && m.contains("binary.md"), "{m}");
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_readable_file_becomes_an_open_text_intent() {
    let dir = std::env::temp_dir().join(format!("prose-ok-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let p = dir.join("fine.md");
    std::fs::write(&p, "# hi\n\nA sentence.\n").unwrap();

    let text = read_text_file(&p).unwrap();
    // Success has nothing to say.
    assert_eq!(describe_file_outcome(&p, Ok(text.clone())), None);
    let _ = text.clone();
    assert!(text.contains("A sentence."));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn ten_files_where_some_fail_report_both_numbers() {
    let paths: Vec<PathBuf> = (0..10)
        .map(|i| {
            if i < 7 {
                PathBuf::from(format!("/tmp/ok{i}.md"))
            } else {
                PathBuf::from(format!("/tmp/bad{i}.pdf"))
            }
        })
        .collect();
    let results: Vec<(PathBuf, Result<String, String>)> = paths
        .into_iter()
        .map(|p| {
            if p.extension().unwrap() == "md" {
                (p, Ok("text".into()))
            } else {
                (p.clone(), Err(format!("{}: .pdf is not text", p.display())))
            }
        })
        .collect();

    let (intents, notice) = prose_app::doors::collect_drops(results);
    assert_eq!(intents.len(), 7);
    assert!(intents.iter().all(|i| matches!(i, Intent::OpenText(t) if t == "text")));
    let notice = notice.expect("a partial drop must say something");
    assert!(notice.contains('7') && notice.contains('3'), "{notice}");
    assert!(notice.contains("bad7.pdf") || notice.contains(".pdf is not text"), "{notice}");
}
