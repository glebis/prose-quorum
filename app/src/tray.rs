//! The menu-bar extra: the app's second front door, for when even a small
//! window is more than you want. It lists the same recent documents and offers
//! the same three ways to make one.
//!
//! Two things are load-bearing here:
//!
//! * The tray is created from the first frame, not from `main`. The audit found
//!   that a tray created before the app has finished launching on macOS may
//!   never appear at all.
//! * Menu ids are mapped back to intents through a table rather than by parsing
//!   the id string, because a document title can contain anything, including
//!   the separator this module uses.

use std::collections::HashMap;
use std::sync::mpsc::Sender;

use tray_icon::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, TrayIcon, TrayIconBuilder};

use crate::intent::Intent;
use crate::lifecycle::ServerState;
use crate::state::DocRow;
use crate::ui_window::Msg;

/// How many recent documents the menu lists. More than five turns a menu into a
/// list, and the window already exists for that.
pub const RECENT_COUNT: usize = 5;

/// What the menu offers, in order. Pure so it can be tested without a tray, a
/// display or a main thread — none of which a test has.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MenuEntry {
    pub label: String,
    pub intent: Option<Intent>,
    /// A separator rather than an item.
    pub separator: bool,
    /// Enabled but does nothing: the status line, and the "no documents" line.
    pub inert: bool,
}

/// The status item's text.
pub fn status_label(state: &ServerState) -> String {
    match state {
        ServerState::Up(h) => format!("Server running (pid {})", h.pid),
        ServerState::Starting { .. } => "Server starting…".to_string(),
        ServerState::Stale { .. } => "Server stale — click Refresh".to_string(),
        ServerState::Failed { .. } => "Server failed — click Refresh".to_string(),
        ServerState::Unknown => "Server not checked yet".to_string(),
    }
}

/// Builds the menu from what the app knows. `state` first so a person can see
/// whether the app is working before they read anything else.
pub fn rebuild_menu(rows: &[DocRow], state: &ServerState) -> Vec<MenuEntry> {
    rebuild_menu_with(rows, state, &[])
}

/// The menu plus the live global shortcuts. They are listed, not clickable:
/// clicking a menu-bar item does not move the focus, but "the selection" from a
/// menu would still be ambiguous, and the point of a shortcut is not needing
/// the menu. "Edit shortcuts…" is how they change.
pub fn rebuild_menu_with(
    rows: &[DocRow],
    state: &ServerState,
    shortcuts: &[(crate::hotkey::Action, String)],
) -> Vec<MenuEntry> {
    let mut entries = vec![MenuEntry {
        label: status_label(state),
        intent: None,
        separator: false,
        inert: true,
    }];
    entries.push(MenuEntry {
        label: String::new(),
        intent: None,
        separator: true,
        inert: false,
    });

    for row in rows.iter().take(RECENT_COUNT) {
        entries.push(MenuEntry {
            label: truncate(&row.title, 40),
            intent: Some(Intent::OpenDoc(row.id.clone())),
            separator: false,
            inert: false,
        });
    }
    if rows.is_empty() {
        entries.push(MenuEntry {
            label: "No documents yet".to_string(),
            intent: None,
            separator: false,
            inert: true,
        });
    }
    if rows.len() > RECENT_COUNT {
        entries.push(MenuEntry {
            label: format!("Open Recent… ({} more)", rows.len() - RECENT_COUNT),
            intent: Some(Intent::Refresh),
            separator: false,
            inert: false,
        });
    }

    entries.push(MenuEntry {
        label: String::new(),
        intent: None,
        separator: true,
        inert: false,
    });
    entries.push(MenuEntry {
        label: "New from clipboard".to_string(),
        intent: Some(Intent::NewFromClipboard),
        separator: false,
        inert: false,
    });
    entries.push(MenuEntry {
        label: "Open file…".to_string(),
        intent: Some(Intent::OpenFileDialog),
        separator: false,
        inert: false,
    });
    entries.push(MenuEntry {
        label: String::new(),
        intent: None,
        separator: true,
        inert: false,
    });
    for (action, spec) in shortcuts {
        entries.push(MenuEntry {
            label: format!("{}   {}", action.label(), crate::settings::symbols(spec)),
            intent: None,
            separator: false,
            inert: true,
        });
    }
    entries.push(MenuEntry {
        label: "Edit shortcuts…".to_string(),
        intent: Some(Intent::EditSettings),
        separator: false,
        inert: false,
    });
    entries.push(MenuEntry {
        label: String::new(),
        intent: None,
        separator: true,
        inert: false,
    });
    entries.push(MenuEntry {
        label: "Quit Prose".to_string(),
        intent: Some(Intent::Quit),
        separator: false,
        inert: false,
    });
    entries
}

/// Menu items are one line; a title with a newline in it (pasted Markdown) would
/// otherwise render as a two-line item.
fn truncate(s: &str, max: usize) -> String {
    let one_line: String = s
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    let one_line = one_line.split_whitespace().collect::<Vec<_>>().join(" ");
    if one_line.chars().count() <= max {
        return one_line;
    }
    let cut: String = one_line.chars().take(max.saturating_sub(1)).collect();
    format!("{}…", cut.trim_end())
}

/// Holds the tray for the app's lifetime: dropping it removes the icon.
pub struct TrayGuard {
    tray: Tray,
}

impl TrayGuard {
    /// The live menu, for updating it after a refresh.
    pub fn tray(&self) -> &Tray {
        &self.tray
    }
}

/// Builds the tray and installs the click handler. Called from the first frame.
///
/// `entries` is the initial menu; later frames replace it through `set_menu`.
pub fn install(
    entries: &[MenuEntry],
    tx: Sender<Msg>,
    waker: crate::worker::WakerSlot,
) -> Result<TrayGuard, String> {
    let (menu, table) = build(entries)?;

    let icon = tray_icon_image()?;
    let tray = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip("Prose")
        .with_icon(icon)
        // The menu is the point; a left click that does nothing is a worse
        // affordance than one that opens the menu.
        .with_menu_on_left_click(true)
        .build()
        .map_err(|e| format!("the menu bar would not accept an icon ({e})"))?;

    let table = std::sync::Arc::new(std::sync::Mutex::new(table));
    let waker_for_events = waker.clone();
    let tx = tx.clone();
    let table_for_events = std::sync::Arc::clone(&table);
    MenuEvent::set_event_handler(Some(std::sync::Arc::new(move |event: MenuEvent| {
        let intent = table_for_events
            .lock()
            .ok()
            .and_then(|t| t.get(&event.id().0).cloned());
        if let Some(intent) = intent {
            let _ = tx.send(Msg::Intents(vec![intent]));
            crate::worker::wake_slot(&waker_for_events);
        }
    })));

    Ok(TrayGuard {
        tray: Tray { tray, table },
    })
}

/// Builds a `Menu` and the id→intent table that goes with it. Main thread only.
pub fn build(entries: &[MenuEntry]) -> Result<(Menu, HashMap<String, Intent>), String> {
    let menu = Menu::new();
    let mut table = HashMap::new();
    for entry in entries {
        if entry.separator {
            let sep = PredefinedMenuItem::separator();
            menu.append(&sep)
                .map_err(|e| format!("menu: {e}"))?;
            continue;
        }
        let item = MenuItem::new(&entry.label, !entry.inert, None);
        menu.append(&item).map_err(|e| format!("menu: {e}"))?;
        if let Some(intent) = &entry.intent {
            table.insert(item.id().0.clone(), intent.clone());
        }
    }
    Ok((menu, table))
}

/// The tray and the id table that is live for it. Refreshing the menu reuses the
/// same table cell, so the click handler installed once at startup keeps working
/// after every rebuild.
pub struct Tray {
    tray: TrayIcon,
    table: std::sync::Arc<std::sync::Mutex<HashMap<String, Intent>>>,
}

impl Tray {
    /// Replaces the menu. Called when the document list or the server state
    /// changes — cheap enough to do on any frame that noticed a change.
    pub fn set_entries(&self, entries: &[MenuEntry]) -> Result<(), String> {
        let (menu, item_ids) = build(entries)?;
        self.tray.set_menu(Some(Box::new(menu)));
        if let Ok(mut live) = self.table.lock() {
            *live = item_ids;
        }
        Ok(())
    }
}

/// The pure half of menu construction: which entries become clickable, and in
/// which order. Kept separate from `build` because `muda`, the crate behind
/// `Menu`, refuses to run off the main thread — so this is the part a test can
/// actually check.
pub fn clickable(entries: &[MenuEntry]) -> Vec<(usize, Intent)> {
    entries
        .iter()
        .enumerate()
        .filter_map(|(i, e)| e.intent.clone().map(|intent| (i, intent)))
        .collect()
}

/// A 22×22 template-ish glyph: a filled circle with a hole, which reads as "a
/// document" at menu-bar size and needs no asset file. Drawn rather than
/// shipped so packaging cannot forget it.
fn tray_icon_image() -> Result<Icon, String> {
    const S: u32 = 44; // 2× for retina
    let mut rgba = Vec::with_capacity((S * S * 4) as usize);
    let c = (S as f32 - 1.0) / 2.0;
    for y in 0..S {
        for x in 0..S {
            let dx = x as f32 - c;
            let dy = y as f32 - c;
            let r = (dx * dx + dy * dy).sqrt();
            // A ring: bold enough to see at 22px, hollow enough to read as an "o".
            let inside = r <= c * 0.92;
            let hollow = r <= c * 0.52;
            let alpha = if inside && !hollow { 255 } else { 0 };
            rgba.extend_from_slice(&[0, 0, 0, alpha]);
        }
    }
    Icon::from_rgba(rgba, S, S).map_err(|e| format!("icon: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::server::Health;

    fn row(id: &str, title: &str) -> DocRow {
        DocRow {
            id: id.into(),
            title: title.into(),
            lang: "en".into(),
            words: 100,
            opened: "today".into(),
            path: None,
        }
    }

    fn up() -> ServerState {
        ServerState::Up(Health {
            root: std::env::temp_dir(),
            pid: 4242,
            started: 0.0,
            code_mtime: 0.0,
        })
    }

    #[test]
    fn the_status_line_comes_first_and_says_the_pid() {
        let m = rebuild_menu(&[row("a", "One")], &up());
        assert!(m[0].label.contains("4242"), "{:?}", m[0]);
        assert!(m[0].inert);
    }

    #[test]
    fn at_most_five_documents_are_listed() {
        let rows: Vec<DocRow> = (0..9).map(|i| row(&format!("d{i}"), &format!("T{i}"))).collect();
        let m = rebuild_menu(&rows, &up());
        let doc_items: Vec<&MenuEntry> = m
            .iter()
            .filter(|e| matches!(e.intent, Some(Intent::OpenDoc(_))))
            .collect();
        assert_eq!(doc_items.len(), RECENT_COUNT);
        assert_eq!(doc_items[0].intent, Some(Intent::OpenDoc("d0".into())));
    }

    #[test]
    fn more_than_five_offers_the_window() {
        let rows: Vec<DocRow> = (0..7).map(|i| row(&format!("d{i}"), &format!("T{i}"))).collect();
        let m = rebuild_menu(&rows, &up());
        assert!(
            m.iter().any(|e| e.label.contains("2 more")),
            "{:?}",
            m.iter().map(|e| &e.label).collect::<Vec<_>>()
        );
    }

    #[test]
    fn exactly_five_does_not_offer_more() {
        let rows: Vec<DocRow> = (0..5).map(|i| row(&format!("d{i}"), &format!("T{i}"))).collect();
        let m = rebuild_menu(&rows, &up());
        assert!(!m.iter().any(|e| e.label.contains("more")), "{m:?}");
    }

    #[test]
    fn no_documents_says_so_instead_of_an_empty_gap() {
        let m = rebuild_menu(&[], &up());
        assert!(m.iter().any(|e| e.label == "No documents yet"));
    }

    #[test]
    fn a_failed_server_says_failed_in_the_first_item() {
        let st = ServerState::Failed {
            reason: "nothing is listening".into(),
            log: "/tmp/x.log".into(),
            command: "python serve.py".into(),
        };
        let m = rebuild_menu(&[], &st);
        assert!(m[0].label.to_lowercase().contains("failed"), "{:?}", m[0]);
    }

    #[test]
    fn the_three_actions_and_quit_are_always_there() {
        let m = rebuild_menu(&[], &up());
        for want in ["New from clipboard", "Open file…", "Quit Prose"] {
            assert!(m.iter().any(|e| e.label == want), "missing {want}");
        }
    }

    #[test]
    fn a_title_with_newlines_stays_one_line() {
        let m = rebuild_menu(&[row("a", "# Heading\n\nA paragraph.")], &up());
        let title = &m[2].label;
        assert!(!title.contains('\n'), "{title:?}");
        assert!(title.contains("Heading"), "{title:?}");
    }

    #[test]
    fn a_very_long_title_is_cut_with_an_ellipsis() {
        let long = "word ".repeat(40);
        let m = rebuild_menu(&[row("a", &long)], &up());
        let title = &m[2].label;
        assert!(title.chars().count() <= 40, "{} chars: {title}", title.chars().count());
        assert!(title.ends_with('…'), "{title}");
    }

    #[test]
    fn same_title_documents_stay_distinct_entries() {
        // Two documents with the same title must still open different documents,
        // which means they need two menu items, not one shared by title.
        let rows = vec![row("first", "Same"), row("second", "Same")];
        let m = rebuild_menu(&rows, &up());
        let intents: Vec<Intent> = clickable(&m).into_iter().map(|(_, i)| i).collect();
        assert!(intents.contains(&Intent::OpenDoc("first".into())), "{intents:?}");
        assert!(intents.contains(&Intent::OpenDoc("second".into())), "{intents:?}");
    }

    #[test]
    fn the_status_line_cannot_be_clicked_into_an_action() {
        let entries = rebuild_menu(&[], &up());
        assert!(entries[0].inert && entries[0].intent.is_none());
        // Index 0 never appears among the clickable ones.
        let clickable_indices: Vec<usize> = clickable(&entries).into_iter().map(|(i, _)| i).collect();
        assert!(!clickable_indices.contains(&0), "{clickable_indices:?}");
        assert_eq!(
            clickable_indices.len(),
            entries.iter().filter(|e| e.intent.is_some()).count()
        );
    }
}
