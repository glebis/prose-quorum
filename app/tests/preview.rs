//! Renders the window headless into image files, for looking at a layout
//! change without launching the app. Does nothing unless PROSE_PREVIEW_DIR is
//! set, so the normal test run stays fast and writes no files.
//!
//!   PROSE_PREVIEW_DIR=/tmp/prose-preview cargo test --test preview

use std::io::Write;
use std::sync::mpsc::channel;
use std::time::Instant;

use cpui::{Context, Offscreen, Theme};
use prose_app::lifecycle::{Config, ServerState};
use prose_app::server::Health;
use prose_app::state::DocRow;
use prose_app::ui_window::{Msg, WindowApp};

fn up() -> ServerState {
    ServerState::Up(Health {
        root: std::env::temp_dir(),
        pid: 123,
        started: 1.0,
        code_mtime: 2.0,
    })
}

fn rows() -> Vec<DocRow> {
    let titles = [
        ("probe", 13),
        ("the-cost-of-a-sentence", 118),
        ("A paragraph on its own is not a document. It becomes one when someone reads it", 40),
        ("Mentoring page, second draft", 812),
        ("Why rhythm matters more than vocabulary", 1240),
        ("Notes from the Thursday lab", 356),
        ("Draft: access request", 410),
        ("German taxes 2025 — handoff", 980),
        ("Shape features, own wording", 2210),
        ("Letter to the reviewers", 530),
        ("Pilot results, n=4", 760),
        ("Untitled paste", 22),
    ];
    titles
        .iter()
        .enumerate()
        .map(|(i, (t, w))| DocRow {
            id: format!("d{i}"),
            title: t.to_string(),
            lang: if i % 4 == 3 { "ru" } else { "en" }.into(),
            words: *w,
            opened: ["10:42", "09:15", "Yesterday", "Yesterday", "1 Dec", "28 Nov", "27 Nov", "19 Nov", "2 Nov", "14 Oct", "3 Sep", "12 Aug 2025"][i].into(),
            path: (i % 3 != 2).then(|| format!("/Users/me/notes/{t}.md")),
        })
        .collect()
}

fn render(name: &str, state: ServerState, docs: Vec<DocRow>, query: &str, dark: bool) {
    render_with(name, state, docs, query, dark, None)
}

fn render_with(
    name: &str,
    state: ServerState,
    docs: Vec<DocRow>,
    query: &str,
    dark: bool,
    right_click: Option<(f32, f32)>,
) {
    let Some(dir) = std::env::var_os("PROSE_PREVIEW_DIR") else {
        return;
    };
    let cfg = Config {
        repo: std::env::temp_dir(),
        python: "/usr/bin/python3".into(),
        port: 8765,
    };
    let mut app = WindowApp::new(cfg).without_tray();
    app.skip_finder_door_for_test();
    let (tx, _from_app) = channel();
    app.attach(tx);
    let (to_window, incoming) = channel::<Msg>();
    app.listen(incoming);
    app.set_state_for_test(state);
    to_window.send(Msg::Docs(docs)).unwrap();
    let theme = if dark { Theme::dark() } else { Theme::light() };
    let mut ctx = Context::new(theme);
    let mut target = Offscreen::new(420.0, 520.0, 2.0).unwrap();
    ctx.frame(&mut target, &mut app);
    app.state.set_query(query.to_string());
    for _ in 0..3 {
        target.invalidate();
        ctx.frame(&mut target, &mut app);
    }
    if let Some(at) = right_click {
        ctx.input.pointer = Some(at);
        ctx.frame(&mut target, &mut app);
        ctx.input.secondary = true;
        ctx.frame(&mut target, &mut app);
        ctx.input.secondary = false;
        for _ in 0..20 {
            target.invalidate();
            ctx.frame(&mut target, &mut app);
        }
    }
    let snap = target.snapshot();
    let path = std::path::Path::new(&dir).join(format!("{name}.ppm"));
    std::fs::create_dir_all(&dir).unwrap();
    let mut f = std::fs::File::create(&path).unwrap();
    write!(f, "P6\n{} {}\n255\n", snap.width, snap.height).unwrap();
    let mut buf = Vec::with_capacity(snap.pixels.len() * 3);
    for p in &snap.pixels {
        buf.extend_from_slice(&[(p >> 16) as u8, (p >> 8) as u8, *p as u8]);
    }
    f.write_all(&buf).unwrap();
}

fn panel(name: &str, words: u64, sentences: u64, cv: f64, rates: [f64; 4], dark: bool) {
    use prose_app::check::{CheckState, Metrics, Quick, ShapeState};
    let Some(dir) = std::env::var_os("PROSE_PREVIEW_DIR") else { return };
    let cfg = Config { repo: std::env::temp_dir(), python: "/usr/bin/python3".into(), port: 8765 };
    let mut app = WindowApp::new(cfg).without_tray();
    app.skip_finder_door_for_test();
    let (tx, _rx) = channel();
    app.attach(tx);
    let metrics = Metrics {
        words, sentences, burstiness_cv: cv, mtld: 122.0,
        triad_per_1k: rates[0], contrast_per_1k: rates[1],
        dash_parenthetical_per_1k: rates[2], transition_per_1k: rates[3],
        ..Default::default()
    };
    app.show_panel_for_test(CheckState::Ready {
        text: "x".into(),
        quick: Quick { lang: "en".into(), metrics },
        shape: ShapeState::NotAsked,
    });
    let theme = if dark { Theme::dark() } else { Theme::light() };
    let mut ctx = Context::new(theme);
    let (w, h) = prose_app::hotkey::PANEL_SIZE;
    let mut target = Offscreen::new(w as f32, h as f32 - 28.0, 2.0).unwrap();
    for _ in 0..4 {
        target.invalidate();
        ctx.frame(&mut target, &mut app);
    }
    let snap = target.snapshot();
    let path = std::path::Path::new(&dir).join(format!("{name}.ppm"));
    std::fs::create_dir_all(&dir).unwrap();
    let mut f = std::fs::File::create(&path).unwrap();
    write!(f, "P6\n{} {}\n255\n", snap.width, snap.height).unwrap();
    let mut buf = Vec::with_capacity(snap.pixels.len() * 3);
    for p in &snap.pixels {
        buf.extend_from_slice(&[(p >> 16) as u8, (p >> 8) as u8, *p as u8]);
    }
    f.write_all(&buf).unwrap();
}

#[test]
fn panel_previews() {
    // The demo's AI passage, its human one, a single tell, and a short selection.
    panel("panel-ai", 206, 12, 0.39, [63.1, 4.8, 4.8, 0.0], false);
    panel("panel-human", 217, 11, 0.55, [4.6, 0.0, 0.0, 0.0], false);
    panel("panel-one", 420, 20, 0.62, [3.0, 0.0, 9.1, 0.0], false);
    panel("panel-short", 40, 3, 0.2, [0.0, 0.0, 0.0, 0.0], false);
    panel("panel-ai-dark", 206, 12, 0.39, [63.1, 4.8, 4.8, 0.0], true);
}

#[test]
fn previews() {
    render("list", up(), rows(), "", false);
    render_with("menu", up(), rows(), "", false, Some((150.0, 137.0)));
    render("list-dark", up(), rows(), "", true);
    render("search", up(), rows(), "draft", false);
    render("no-match", up(), rows(), "zzz", false);
    render("empty", up(), vec![], "", false);
    render(
        "failed",
        ServerState::Failed {
            reason: "serve.py exited with status 1".into(),
            log: "/repo/out/app-serve.log".into(),
            command: "python3 serve.py 8765".into(),
        },
        rows(),
        "",
        false,
    );
    render("starting", ServerState::Starting { since: Instant::now() }, rows(), "", false);
    render(
        "stale",
        ServerState::Stale {
            health: Some(prose_app::server::Health {
                root: "/repo".into(),
                pid: 86910,
                started: 1.0,
                code_mtime: 1.0,
            }),
            why: prose_app::lifecycle::Stale::OlderCode,
        },
        rows(),
        "",
        false,
    );
}
