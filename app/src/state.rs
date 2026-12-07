//! What the window knows. Deliberately small: no document text, no metrics.
//!
//! Caching either in Rust is the trap the audit named — the app would then hold
//! a stale copy of something the server owns. Everything here is either
//! transient UI state or a row the server just listed.

use std::path::PathBuf;

use crate::intent::Intent;
use crate::lifecycle::{Config, ServerState};

/// One line of the recent-documents list.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DocRow {
    pub id: String,
    pub title: String,
    pub lang: String,
    pub words: u64,
    pub opened: String,
    /// The file the document came from, when it came from one. Reveal in
    /// Finder and Save back both depend on it.
    pub path: Option<String>,
}

#[derive(Debug)]
pub struct AppState {
    pub state: ServerState,
    pub docs: Vec<DocRow>,
    /// Index into [`AppState::visible`], not into `docs`: the selection is a
    /// position in what the person sees, so arrows and Return follow the filter.
    pub selected: Option<usize>,
    /// The search field's text. Empty shows every document.
    pub query: String,
    pub config: Config,
    /// One line the window shows once (a refusal, a failure detail).
    pub notice: Option<String>,
    /// Work is in flight; the window says so and keeps the buttons live.
    pub pending: bool,
    /// Paths from argv or a drop, waiting for the server to be up.
    pub queued: Vec<Intent>,
}

impl AppState {
    pub fn new(config: Config) -> Self {
        AppState {
            state: ServerState::Unknown,
            docs: Vec::new(),
            selected: None,
            query: String::new(),
            config,
            notice: None,
            pending: false,
            queued: Vec::new(),
        }
    }

    /// New documents replace the list; the selection survives if it still exists.
    pub fn on_docs(&mut self, docs: Vec<DocRow>) {
        self.docs = docs;
        self.clamp_selection();
        self.pending = false;
    }

    pub fn on_state(&mut self, state: ServerState) {
        self.state = state;
        self.pending = false;
    }

    /// Positions in `docs` that match the query, in the server's order.
    pub fn visible(&self) -> Vec<usize> {
        let terms: Vec<String> = self
            .query
            .split_whitespace()
            .map(|t| t.to_lowercase())
            .collect();
        self.docs
            .iter()
            .enumerate()
            .filter(|(_, d)| matches_terms(d, &terms))
            .map(|(i, _)| i)
            .collect()
    }

    /// A new query starts the selection at its first match, the way a
    /// launcher does: type, then Return opens the best hit.
    pub fn set_query(&mut self, query: String) {
        if query == self.query {
            return;
        }
        self.query = query;
        self.selected = None;
        self.clamp_selection();
    }

    fn clamp_selection(&mut self) {
        let n = self.visible().len();
        self.selected = match self.selected {
            Some(i) if i < n => Some(i),
            _ if n == 0 => None,
            _ => Some(0),
        };
    }

    pub fn selected_row(&self) -> Option<&DocRow> {
        let visible = self.visible();
        self.selected
            .and_then(|i| visible.get(i))
            .and_then(|&d| self.docs.get(d))
    }

    pub fn select_next(&mut self) {
        let n = self.visible().len();
        if n == 0 {
            return;
        }
        self.selected = Some(match self.selected {
            Some(i) if i + 1 < n => i + 1,
            Some(_) => 0,
            None => 0,
        });
    }

    pub fn select_prev(&mut self) {
        let n = self.visible().len();
        if n == 0 {
            return;
        }
        self.selected = Some(match self.selected {
            Some(0) | None => n - 1,
            Some(i) => i - 1,
        });
    }

    /// An intent that needs the server is held here until it is up, so a Finder
    /// double-click while the server starts still opens the document.
    pub fn queue(&mut self, intents: Vec<Intent>) {
        self.queued.extend(intents);
    }

    pub fn take_queued(&mut self) -> Vec<Intent> {
        std::mem::take(&mut self.queued)
    }

    pub fn base(&self) -> String {
        self.config.base()
    }

    pub fn repo(&self) -> PathBuf {
        self.config.repo.clone()
    }
}

/// A dropped file that cannot become a document, and what to tell the person.
/// Every term must appear somewhere in the title or the language code, in any
/// order and case: "cost en" finds "The cost of a sentence" in English.
fn matches_terms(doc: &DocRow, terms: &[String]) -> bool {
    if terms.is_empty() {
        return true;
    }
    let hay = format!("{} {}", doc.title, doc.lang).to_lowercase();
    terms.iter().all(|t| hay.contains(t.as_str()))
}

pub fn refuse_non_text(path: &std::path::Path) -> Option<String> {
    if path.is_dir() {
        return Some(format!(
            "{} is a directory — drop a text file",
            path.display()
        ));
    }
    if !crate::intent::looks_like_text(path) {
        let ext = path
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("file");
        return Some(format!(
            "{}: .{ext} is not text — the editor holds Markdown and plain text",
            path.file_name().unwrap_or_default().to_string_lossy()
        ));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::lifecycle::Config;

    fn state() -> AppState {
        AppState::new(Config {
            repo: "/repo".into(),
            python: "/usr/bin/python3".into(),
            port: 8765,
        })
    }

    fn row(id: &str) -> DocRow {
        DocRow {
            id: id.into(),
            title: id.into(),
            lang: "en".into(),
            words: 1,
            opened: "now".into(),
            path: None,
        }
    }

    #[test]
    fn the_query_filters_by_every_term_in_any_case() {
        let mut s = state();
        s.on_docs(vec![row("The cost of a sentence"), row("notes"), row("Sentence lengths")]);
        s.set_query("SENTENCE cost".into());
        assert_eq!(s.visible(), vec![0]);
        s.set_query("sentence".into());
        assert_eq!(s.visible(), vec![0, 2]);
    }

    #[test]
    fn a_query_selects_its_first_match_and_return_opens_that_one() {
        let mut s = state();
        s.on_docs(vec![row("alpha"), row("beta"), row("gamma")]);
        s.selected = Some(0);
        s.set_query("gam".into());
        assert_eq!(s.selected, Some(0));
        assert_eq!(s.selected_row().map(|r| r.id.as_str()), Some("gamma"));
    }

    #[test]
    fn arrows_wrap_inside_the_filtered_list() {
        let mut s = state();
        s.on_docs(vec![row("a1"), row("b"), row("a2"), row("a3")]);
        s.set_query("a".into());
        s.select_prev();
        assert_eq!(s.selected_row().map(|r| r.id.as_str()), Some("a3"));
        s.select_next();
        assert_eq!(s.selected_row().map(|r| r.id.as_str()), Some("a1"));
    }

    #[test]
    fn no_match_means_no_selection() {
        let mut s = state();
        s.on_docs(vec![row("alpha")]);
        s.set_query("zzz".into());
        assert_eq!(s.selected, None);
        assert!(s.selected_row().is_none());
    }

    #[test]
    fn clearing_the_query_shows_everything_again() {
        let mut s = state();
        s.on_docs(vec![row("alpha"), row("beta")]);
        s.set_query("beta".into());
        s.set_query(String::new());
        assert_eq!(s.visible(), vec![0, 1]);
    }

    #[test]
    fn selection_starts_at_the_first_row() {
        let mut s = state();
        s.on_docs(vec![row("a"), row("b")]);
        assert_eq!(s.selected, Some(0));
    }

    #[test]
    fn selection_survives_a_refresh_when_it_still_exists() {
        let mut s = state();
        s.on_docs(vec![row("a"), row("b")]);
        s.selected = Some(1);
        s.on_docs(vec![row("b"), row("a")]);
        assert_eq!(s.selected, Some(1));
    }

    #[test]
    fn selection_clamps_when_the_list_shrinks() {
        let mut s = state();
        s.on_docs(vec![row("a"), row("b")]);
        s.selected = Some(1);
        s.on_docs(vec![row("a")]);
        assert_eq!(s.selected, Some(0));
    }

    #[test]
    fn empty_list_has_no_selection() {
        let mut s = state();
        s.selected = Some(3);
        s.on_docs(vec![]);
        assert_eq!(s.selected, None);
    }

    #[test]
    fn navigation_wraps_in_both_directions() {
        let mut s = state();
        s.on_docs(vec![row("a"), row("b")]);
        s.select_next();
        assert_eq!(s.selected, Some(1));
        s.select_next();
        assert_eq!(s.selected, Some(0));
        s.select_prev();
        assert_eq!(s.selected, Some(1));
    }

    #[test]
    fn a_directory_is_refused_with_its_path() {
        let m = refuse_non_text(std::path::Path::new("/tmp")).unwrap();
        assert!(m.contains("/tmp") && m.contains("directory"), "{m}");
    }

    #[test]
    fn a_pdf_is_refused_by_extension() {
        let m = refuse_non_text(std::path::Path::new("/tmp/x.pdf")).unwrap();
        assert!(m.contains(".pdf") && m.contains("not text"), "{m}");
    }

    #[test]
    fn markdown_is_not_refused() {
        assert!(refuse_non_text(std::path::Path::new("/tmp/x.md")).is_none());
    }
}
