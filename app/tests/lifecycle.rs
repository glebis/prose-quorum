//! Lifecycle: does the app judge "up", "stale" and "failed" correctly, never
//! blocks longer than it promises, and does a racing second starter stay harmless.

mod support;

use std::path::PathBuf;
use std::time::{Duration, Instant};

use prose_app::lifecycle::{
    self, ensure_running, evaluate, newest_py, restart, Config, ServerState, Stale, START_TIMEOUT,
};
use support::tempdir;
use support::{fake_server, serve_body};

fn repo_with_py(dir: &tempdir::Dir, mtime: f64) -> PathBuf {
    let repo = dir.path().to_path_buf();
    std::fs::create_dir_all(repo.join("prose_quorum")).unwrap();
    std::fs::write(repo.join("prose_quorum/serve.py"), "print('hi')\n").unwrap();
    support::set_mtime(&repo.join("prose_quorum/serve.py"), mtime);
    repo
}

fn cfg(repo: PathBuf, port: u16) -> Config {
    Config {
        repo,
        python: PathBuf::from("/usr/bin/true"),
        port,
    }
}

#[test]
fn same_root_and_fresh_code_is_up() {
    let dir = tempdir::Dir::new("up");
    let repo = repo_with_py(&dir, 2_000.0);
    let srv = fake_server(serde_json::json!({
        "root": repo.to_string_lossy(),
        "pid": 7,
        "started": 1.0,
        "code_mtime": 2_500.0,
    }));
    assert!(matches!(evaluate(&srv.base(), &cfg(repo, srv.port)), ServerState::Up(h) if h.pid == 7));
}

#[test]
fn other_root_is_stale() {
    let dir = tempdir::Dir::new("stale-root");
    let repo = repo_with_py(&dir, 2_000.0);
    let srv = fake_server(serde_json::json!({
        "root": "/somewhere/worktree",
        "pid": 8,
        "started": 1.0,
        "code_mtime": 9_999.0,
    }));
    match evaluate(&srv.base(), &cfg(repo, srv.port)) {
        ServerState::Stale { why, health } => {
            assert_eq!(why, Stale::OtherCheckout);
            assert_eq!(health.expect("health is present").root, PathBuf::from("/somewhere/worktree"));
        }
        other => panic!("expected Stale, got {other:?}"),
    }
}

#[test]
fn old_code_mtime_is_stale() {
    let dir = tempdir::Dir::new("stale-code");
    let repo = repo_with_py(&dir, 3_000.0);
    let srv = fake_server(serde_json::json!({
        "root": repo.to_string_lossy(),
        "pid": 9,
        "started": 1.0,
        "code_mtime": 1_000.0,
    }));
    match evaluate(&srv.base(), &cfg(repo, srv.port)) {
        ServerState::Stale { why, .. } => assert_eq!(why, Stale::OlderCode),
        other => panic!("expected Stale, got {other:?}"),
    }
}

#[test]
fn unreachable_is_unknown() {
    let dir = tempdir::Dir::new("unknown");
    let repo = repo_with_py(&dir, 2_000.0);
    let port = support::free_port();
    assert_eq!(evaluate(&format!("http://127.0.0.1:{port}"), &cfg(repo, port)), ServerState::Unknown);
}

#[test]
fn newest_py_ignores_other_extensions() {
    let dir = tempdir::Dir::new("newest");
    let repo = repo_with_py(&dir, 1_000.0);
    std::fs::write(repo.join("prose_quorum/notes.md"), "x").unwrap();
    support::set_mtime(&repo.join("prose_quorum/notes.md"), 5_000.0);
    assert!((newest_py(&repo.join("prose_quorum")) - 1_000.0).abs() < 1.0);
}

#[test]
fn spawn_that_fails_names_the_command_and_the_log() {
    let dir = tempdir::Dir::new("failed");
    let repo = repo_with_py(&dir, 2_000.0);
    let port = support::free_port();
    let cfg = Config {
        repo: repo.clone(),
        python: PathBuf::from("/usr/bin/false"),
        port,
    };
    let started = Instant::now();
    let state = ensure_running(&cfg);
    // /usr/bin/false exits at once, so this is the timeout path, not a spawn error.
    assert!(started.elapsed() < START_TIMEOUT + Duration::from_secs(3), "blocked too long");
    match state {
        ServerState::Failed { log, command, reason } => {
            assert_eq!(log, repo.join("out/app-serve.log"));
            assert!(command.contains("/usr/bin/false"), "command was {command}");
            assert!(reason.contains(&port.to_string()), "reason was {reason}");
            assert!(log.exists(), "the log file is created even when the spawn fails");
        }
        other => panic!("expected Failed, got {other:?}"),
    }
}

#[test]
fn ensure_running_waits_for_a_server_someone_else_started() {
    let dir = tempdir::Dir::new("elsewhere");
    let repo = repo_with_py(&dir, 2_000.0);
    let srv = fake_server(serde_json::json!({
        "root": repo.to_string_lossy(),
        "pid": 11,
        "started": 1.0,
        "code_mtime": 3_000.0,
    }));
    // python points at a script that would leave a marker: it must never run.
    let marker = repo.join("spawned");
    let py = repo.join("py-would-mark");
    std::fs::write(&py, format!("#!/bin/sh\ntouch {}\n", marker.display())).unwrap();
    support::set_mode(&py, 0o755);
    let state = ensure_running(&cfg_with_python(repo, srv.port, py));
    assert!(matches!(&state, ServerState::Up(h) if h.pid == 11), "{state:?}");
    assert!(!marker.exists(), "ensure_running spawned a second server");
}

#[test]
fn two_starters_leave_one_server() {
    let dir = tempdir::Dir::new("race");
    let repo = repo_with_py(&dir, 2_000.0);
    let srv = fake_server(serde_json::json!({
        "root": repo.to_string_lossy(),
        "pid": 12,
        "started": 1.0,
        "code_mtime": 3_000.0,
    }));
    let marker = repo.join("spawned");
    let py = repo.join("py-would-mark");
    std::fs::write(&py, format!("#!/bin/sh\necho x >> {}\n", marker.display())).unwrap();
    support::set_mode(&py, 0o755);
    let cfg = cfg_with_python(repo, srv.port, py);
    let handles: Vec<_> = (0..2)
        .map(|_| {
            let cfg = cfg.clone();
            std::thread::spawn(move || ensure_running(&cfg))
        })
        .collect();
    for h in handles {
        let state = h.join().unwrap();
        assert!(matches!(&state, ServerState::Up(_)), "{state:?}");
    }
    assert!(!marker.exists(), "a starter spawned a server beside a live one");
}

#[test]
fn a_server_that_takes_a_moment_to_listen_is_waited_for() {
    // The spawn path, end to end: a server that needs a moment must not be
    // declared failed. ensure_running runs `$python <repo>/prose_quorum/serve.py <port>`, so
    // "python" here is a shell script that ignores its arguments, waits, then
    // answers the health route itself.
    let dir = tempdir::Dir::new("slow");
    let repo = repo_with_py(&dir, 2_000.0);
    let port = support::free_port();
    let body = format!(
        r#"{{"root":"{}","pid":4242,"started":1.0,"code_mtime":3000.0}}"#,
        repo.to_string_lossy()
    );
    let server_py = repo.join("slowhealth.py");
    let _reaper = support::Reaper::new(repo.join("server.pid"));
    std::fs::write(&server_py, answerer(port, &body, &repo.join("server.pid"))).unwrap();
    // The fixture must not look newer than the code it reports running.
    support::set_mtime(&server_py, 2_000.0);
    let py = repo.join("slow-server.sh");
    std::fs::write(
        &py,
        format!(
            "#!/bin/sh\nsleep 0.4\nexec /usr/bin/python3 {}\n",
            server_py.display()
        ),
    )
    .unwrap();
    support::set_mode(&py, 0o755);
    let state = ensure_running(&cfg_with_python(repo, port, py));
    assert!(matches!(&state, ServerState::Up(h) if h.pid == 4242), "{state:?}");
}

/// The health answerer the spawn tests start through `ensure_running`. The app
/// starts servers detached so they outlive it, which means a test process
/// ending does not stop them: this one writes its pid for [`support::Reaper`],
/// and also quits on its own once its temp dir is gone or a minute has passed,
/// so a test that is killed outright still leaves nothing running.
const SLOW_SERVER: &str = r#"
import http.server, os, threading, time
open(r"""__PIDFILE__""", "w").write(str(os.getpid()))
def watchdog(home=os.path.dirname(r"""__PIDFILE__"""), deadline=time.time() + 60):
    while os.path.isdir(home) and time.time() < deadline:
        time.sleep(0.2)
    os._exit(0)
threading.Thread(target=watchdog, daemon=True).start()
# A body may ask for this process's own pid and the newest .py mtime in its
# folder at start, the way the real serve.py reports itself.
import glob
_here = os.path.dirname(os.path.abspath(__file__))
_code = max(os.path.getmtime(p) for p in glob.glob(os.path.join(_here, "*.py")))
BODY = r"""__BODY__""".replace("__SELFPID__", str(os.getpid())).replace("__CODEMTIME__", repr(_code))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        b = BODY.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", __PORT__), H).serve_forever()
"#;

fn answerer(port: u16, body: &str, pidfile: &std::path::Path) -> String {
    SLOW_SERVER
        .replace("__PORT__", &port.to_string())
        .replace("__BODY__", body)
        .replace("__PIDFILE__", &pidfile.to_string_lossy())
}

#[test]
fn describe_separates_the_states_a_person_must_tell_apart() {
    use lifecycle::describe;
    let dir = tempdir::Dir::new("describe");
    let repo = repo_with_py(&dir, 2_000.0);
    let stale = ServerState::Stale {
        health: Some(prose_app::server::Health {
            root: PathBuf::from("/other/worktree"),
            pid: 3,
            started: 1.0,
            code_mtime: 9_000.0,
        }),
        why: Stale::OtherCheckout,
    };
    assert!(describe(&stale).contains("/other/worktree"));
    assert!(describe(&ServerState::Starting { since: Instant::now() }).contains("starting"));
    assert!(describe(&ServerState::Unknown).contains("not checked"));
    let _ = repo;
}

fn cfg_with_python(repo: PathBuf, port: u16, python: PathBuf) -> Config {
    Config { repo, python, port }
}

#[test]
fn body_fixture_round_trips() {
    // Keeps the helper honest: the fake server answers what it was given.
    assert!(serve_body("/api/health").contains("HTTP/1.1 200"));
}

#[test]
fn a_python_command_with_arguments_is_split_rather_than_looked_up_as_one_path() {
    // The default is "/usr/bin/env python3"; treating that whole string as a
    // program path makes every spawn fail with ENOENT, which is exactly what
    // happened the first time the app was run.
    let dir = support::tempdir::Dir::new("lifecycle-split");
    let marker = dir.path().join("ran");
    let script = dir.path().join("fake-python");
    std::fs::write(
        &script,
        // Mimics `/usr/bin/env python3`: the extra word is consumed, the rest is
        // handed to the real interpreter.
        format!(
            "#!/bin/sh\ntouch '{}'\nshift\nexec /usr/bin/python3 \"$@\"\n",
            marker.display()
        ),
    )
    .unwrap();
    support::set_mode(&script, 0o755);

    let port = support::free_port();
    let repo = dir.path().to_path_buf();
    // A real answerer, because "up" is judged by the port answering.
    let body = format!(
        r#"{{"root":"{}","pid":99,"started":1.0,"code_mtime":3000.0}}"#,
        repo.to_string_lossy()
    );
    let _reaper = support::Reaper::new(repo.join("server.pid"));
    std::fs::create_dir_all(repo.join("prose_quorum")).unwrap();
    std::fs::write(repo.join("prose_quorum/serve.py"), answerer(port, &body, &repo.join("server.pid"))).unwrap();
    support::set_mtime(&repo.join("prose_quorum/serve.py"), 0.0);
    let cfg = cfg_with_python(repo, port, PathBuf::from(format!("{} --ignored-flag", script.display())));
    let state = ensure_running(&cfg);
    assert!(
        matches!(state, ServerState::Up(_)),
        "{}",
        lifecycle::failure_detail(&state).unwrap_or_default()
    );
    assert!(marker.exists(), "the script before the space never ran");
}

fn wait_for_health(port: u16) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while prose_app::server::health(&format!("http://127.0.0.1:{port}"), Duration::from_millis(300)).is_err() {
        assert!(Instant::now() < deadline, "the fixture server never answered");
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn restart_stops_this_checkouts_stale_server_and_starts_a_fresh_one() {
    let dir = tempdir::Dir::new("restart");
    let repo = dir.path().to_path_buf();
    let port = support::free_port();
    let body = format!(
        r#"{{"root":"{}","pid":__SELFPID__,"started":1.0,"code_mtime":__CODEMTIME__}}"#,
        repo.to_string_lossy()
    );
    let pidfile = repo.join("server.pid");
    let _reaper = support::Reaper::new(pidfile.clone());
    std::fs::create_dir_all(repo.join("prose_quorum")).unwrap();
    std::fs::write(repo.join("prose_quorum/serve.py"), answerer(port, &body, &pidfile)).unwrap();
    support::set_mtime(&repo.join("prose_quorum/serve.py"), 1_000.0);
    let mut old = std::process::Command::new("/usr/bin/python3")
        .arg(repo.join("prose_quorum/serve.py"))
        .arg(port.to_string())
        .spawn()
        .unwrap();
    wait_for_health(port);
    // The code on disk moves on after the server started.
    support::set_mtime(&repo.join("prose_quorum/serve.py"), 2_000.0);
    let cfg = cfg_with_python(repo, port, PathBuf::from("/usr/bin/python3"));
    assert!(matches!(
        evaluate(&cfg.base(), &cfg),
        ServerState::Stale { why: Stale::OlderCode, .. }
    ));

    let state = restart(&cfg);
    match &state {
        ServerState::Up(h) => assert_ne!(h.pid, old.id(), "the old process still answers"),
        other => panic!("expected Up, got {other:?}"),
    }
    let exit = old.wait().unwrap();
    assert!(!exit.success(), "the old server was not stopped by a signal: {exit:?}");
}

#[test]
fn restart_refuses_a_pid_that_is_not_serve_py() {
    // A server that answers for this checkout but names a pid that is some
    // other program — a recycled pid, say — must not get that program killed.
    let dir = tempdir::Dir::new("restart-refuse");
    let repo = repo_with_py(&dir, 2_000.0);
    let mut bystander = std::process::Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let srv = fake_server(serde_json::json!({
        "root": repo.to_string_lossy(),
        "pid": bystander.id(),
        "started": 1.0,
        "code_mtime": 1_000.0,
    }));
    let state = restart(&cfg(repo, srv.port));
    let alive = bystander.try_wait().unwrap().is_none();
    let _ = bystander.kill();
    let _ = bystander.wait();
    assert!(alive, "restart killed a process that was not serve.py");
    match state {
        ServerState::Failed { reason, .. } => assert!(reason.contains("not running serve.py"), "{reason}"),
        other => panic!("expected Failed, got {other:?}"),
    }
}

#[test]
fn restart_leaves_another_checkouts_server_alone() {
    let dir = tempdir::Dir::new("restart-other");
    let repo = repo_with_py(&dir, 2_000.0);
    let srv = fake_server(serde_json::json!({
        "root": "/somewhere/worktree",
        "pid": std::process::id(),
        "started": 1.0,
        "code_mtime": 1_000.0,
    }));
    // pid is this test process: were restart to signal it, the test would die.
    let state = restart(&cfg(repo, srv.port));
    assert!(matches!(state, ServerState::Stale { why: Stale::OtherCheckout, .. }), "{state:?}");
}
