//! Door classifiers: everything that happens before a door becomes an Intent.

use std::path::{Path, PathBuf};

use prose_app::intent::{
    from_argv, from_url, open_doc_url, unescape_path, Intent,
};

fn args(v: &[&str]) -> Vec<String> {
    v.iter().map(|s| s.to_string()).collect()
}

#[test]
fn empty_argv_means_no_intents() {
    assert!(from_argv(&args(&["prose"])).is_empty());
}

#[test]
fn existing_path_becomes_open_path() {
    let f = std::env::temp_dir().join("prose-intent-existing.md");
    std::fs::write(&f, "x").unwrap();
    let got = from_argv(&args(&["prose", f.to_str().unwrap()]));
    assert_eq!(got, vec![Intent::OpenPath(f.clone())]);
    std::fs::remove_file(&f).ok();
}

#[test]
fn missing_path_is_still_an_intent_so_the_window_can_say_why() {
    let got = from_argv(&args(&["prose", "/nope/never.md"]));
    assert_eq!(got, vec![Intent::OpenPath(PathBuf::from("/nope/never.md"))]);
}

#[test]
fn text_flag_becomes_open_text() {
    let got = from_argv(&args(&["prose", "--text", "hello there"]));
    assert_eq!(got, vec![Intent::OpenText("hello there".into())]);
}

#[test]
fn text_flag_without_a_value_is_ignored() {
    assert!(from_argv(&args(&["prose", "--text"])).is_empty());
}

#[test]
fn a_file_url_is_decoded_to_a_path() {
    assert_eq!(from_url("file:///tmp/a%20b.md"), Some(PathBuf::from("/tmp/a b.md")));
    assert_eq!(from_url("https://example.com/x.md"), None);
    assert_eq!(from_url("/tmp/plain.md"), None);
}

#[test]
fn unescape_handles_the_characters_macos_actually_produces() {
    assert_eq!(unescape_path("a%20b"), "a b");
    assert_eq!(unescape_path("%D0%BF%D1%80%D0%B8"), "при");
    assert_eq!(unescape_path("100%25"), "100%");
    assert_eq!(unescape_path("half%2"), "half%2");
}

#[test]
fn doc_url_is_the_editor_page() {
    assert_eq!(open_doc_url("http://127.0.0.1:8765", "abc"), "http://127.0.0.1:8765/d/abc");
    assert_eq!(open_doc_url("http://127.0.0.1:8765/", "abc"), "http://127.0.0.1:8765/d/abc");
}

#[test]
fn a_file_url_pointing_at_a_missing_file_is_still_returned() {
    // from_url is pure: it decodes, it does not stat.
    assert_eq!(from_url("file:///definitely/not/here.md"), Some(PathBuf::from("/definitely/not/here.md")));
}

#[test]
fn path_with_a_colon_survives_decoding() {
    assert_eq!(unescape_path("/tmp/a:b.md"), Path::new("/tmp/a:b.md").to_str().unwrap());
}

#[test]
fn text_gate_accepts_the_formats_the_store_holds() {
    use prose_app::intent::looks_like_text;
    // Exactly what docstore.create accepts; anything else would be a 400.
    for ok in ["a.md", "b.markdown", "c.txt", "d.MD"] {
        assert!(looks_like_text(Path::new(ok)), "{ok} should be text");
    }
    for no in ["a.pdf", "b.png", "c.docx", "d.html", "e.mdx", "f.rst", "Makefile"] {
        assert!(!looks_like_text(Path::new(no)), "{no} should not be text");
    }
}
