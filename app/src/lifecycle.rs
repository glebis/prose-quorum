//! Where the server is, whether the code it runs is current, and how it gets
//! started when nothing is listening.
//!
//! The app owns the server's *lifecycle* and, narrowly, its *life*: it starts
//! one when nothing answers, and stops one only when asked to restart it, and
//! only a server that reports this checkout as its root and whose pid really
//! runs `serve.py` (see [`restart`]). Another checkout's server, or one that
//! cannot say who it is, is left alone. `serve.py` binds the port without `SO_REUSEPORT`, so a
//! second copy exits on its own — that is the lock, and it needs no file.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use crate::server::{self, Health};

/// How long to wait for a freshly spawned server before calling it failed.
pub const START_TIMEOUT: Duration = Duration::from_secs(5);
const POLL: Duration = Duration::from_millis(100);
const PROBE_TIMEOUT: Duration = Duration::from_secs(1);
/// How long a stopped server gets to let go of the port.
pub const STOP_TIMEOUT: Duration = Duration::from_secs(3);

#[derive(Debug, Clone, PartialEq)]
pub enum ServerState {
    /// Not probed yet.
    Unknown,
    Up(Health),
    Starting { since: Instant },
    /// Answering, but from another checkout or from older code than the one on
    /// disk: opening a document here would edit the wrong store.
    Stale {
        /// Absent when the server does not answer `/api/health` at all.
        health: Option<Health>,
        why: Stale,
    },
    Failed {
        reason: String,
        log: PathBuf,
        command: String,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Stale {
    /// `serve.py` from a different directory.
    OtherCheckout,
    /// This checkout, but the process was started before a `.py` file changed.
    OlderCode,
    /// Answering on the port but without `/api/health` — a `serve.py` older than
    /// this endpoint. Reported as stale rather than unreachable because
    /// something is very much listening.
    NoHealth {
        /// What came back instead — an HTTP status line, or a parse failure.
        code: String,
    },
}

impl ServerState {
    pub fn is_up(&self) -> bool {
        matches!(self, ServerState::Up(_))
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Config {
    /// The checkout whose `serve.py` and `data/docs/` we mean to use.
    pub repo: PathBuf,
    /// The interpreter that starts `serve.py` (the app's, not whatever ran `prose.py`).
    pub python: PathBuf,
    pub port: u16,
}

impl Config {
    pub fn base(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }

    /// The Python package the server and its modules live in.
    pub fn code_dir(&self) -> PathBuf {
        self.repo.join("prose_quorum")
    }

    pub fn serve_py(&self) -> PathBuf {
        self.code_dir().join("serve.py")
    }

    pub fn log_path(&self) -> PathBuf {
        self.repo.join("out/app-serve.log")
    }

    /// The command, spelled out, so a failure can name it instead of saying "failed".
    pub fn command_line(&self) -> String {
        format!(
            "{} {} {}",
            self.python.display(),
            self.serve_py().display(),
            self.port
        )
    }
}

/// The checkout this binary was built in, unless the environment says otherwise.
///
/// `PROSE_REPO` / `PROSE_PYTHON` exist for the spike and for tests. A local
/// build uses the compile-time path; a downloaded release, where that path does
/// not exist, uses the code and Python it carries (see [`crate::bundle`]).
pub fn config_from_env() -> Config {
    let repo = std::env::var_os("PROSE_REPO")
        .map(PathBuf::from)
        .unwrap_or_else(default_repo);
    let python = std::env::var_os("PROSE_PYTHON")
        .map(PathBuf::from)
        .unwrap_or_else(default_python);
    Config {
        repo,
        python,
        port: server::PORT,
    }
}

fn default_repo() -> PathBuf {
    if let Some(p) = option_env!("PROSE_REPO") {
        return PathBuf::from(p);
    }
    // `env!("CARGO_MANIFEST_DIR")` is `<repo>/app`, and the server lives one level up.
    let built_in = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("app/ has a parent")
        .to_path_buf();
    // A local build runs against the checkout it was built in. A downloaded
    // release has no such checkout, and brings its own copy of the code.
    if built_in.join("prose_quorum/serve.py").is_file() {
        return built_in;
    }
    crate::bundle::installed_repo().unwrap_or(built_in)
}

fn default_python() -> PathBuf {
    if let Some(p) = option_env!("PROSE_PYTHON") {
        return PathBuf::from(p);
    }
    // A release bundles Python 3.12 with numpy; a local build uses the shell's.
    crate::bundle::resources_dir()
        .and_then(|r| crate::bundle::bundled_python(&r))
        .unwrap_or_else(|| PathBuf::from("/usr/bin/env python3"))
}

/// Newest `.py` in `dir` (the checkout's `prose_quorum/`) — what a running server's `code_mtime` is compared against.
pub fn newest_py(repo: &Path) -> f64 {
    std::fs::read_dir(repo)
        .map(|d| {
            d.filter_map(|e| e.ok())
                .filter(|e| e.path().extension().is_some_and(|x| x == "py"))
                .filter_map(|e| e.metadata().ok())
                .filter_map(|m| m.modified().ok())
                .filter_map(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .fold(0.0, f64::max)
        })
        .unwrap_or(0.0)
}

/// One probe, judged against the checkout we mean to talk to.
pub fn evaluate(base: &str, cfg: &Config) -> ServerState {
    match server::health(base, PROBE_TIMEOUT) {
        Ok(h) => judge(h, cfg),
        Err(_) => ServerState::Unknown,
    }
}

fn why_name(why: &Stale) -> &'static str {
    match why {
        Stale::OtherCheckout => "another checkout",
        Stale::OlderCode => "older code",
        Stale::NoHealth { .. } => "no health endpoint",
    }
}

fn judge(h: Health, cfg: &Config) -> ServerState {
    if h.root != cfg.repo {
        return ServerState::Stale {
            health: Some(h),
            why: Stale::OtherCheckout,
        };
    }
    // A whole-file mtime comparison is enough: the question is "was this
    // process started before the code it is running", not "which line changed".
    if h.code_mtime + 0.5 < newest_py(&cfg.code_dir()) {
        return ServerState::Stale {
            health: Some(h),
            why: Stale::OlderCode,
        };
    }
    ServerState::Up(h)
}

/// Probe; if nothing answers, start one and wait for it to answer.
///
/// Never blocks longer than [`START_TIMEOUT`]. Two starters racing is fine —
/// the second copy exits and the port answers either way.
pub fn ensure_running(cfg: &Config) -> ServerState {
    let base = cfg.base();
    match server::health(&base, PROBE_TIMEOUT) {
        Ok(h) => return judge(h, cfg),
        // Something answered, but not with health. That is an old `serve.py`
        // from before this endpoint existed — the very "stale after git pull"
        // case — not an empty port. Spawning onto an occupied port would fail to
        // bind and then be reported as "nothing answered", which is false.
        Err(server::ServerError::Http(detail)) => {
            return ServerState::Stale {
                health: None,
                why: Stale::NoHealth { code: detail },
            }
        }
        Err(server::ServerError::Parse(_)) => {
            return ServerState::Stale {
                health: None,
                why: Stale::NoHealth { code: "answered 200 with an unreadable body".into() },
            }
        }
        Err(server::ServerError::Unreachable) => {}
    }
    let started = Instant::now();
    let log = match spawn_detached(cfg) {
        Ok(log) => log,
        Err(e) => {
            return ServerState::Failed {
                reason: format!("could not run {}: {e}", cfg.python.display()),
                log: cfg.log_path(),
                command: cfg.command_line(),
            }
        }
    };
    loop {
        if let Ok(h) = server::health(&base, PROBE_TIMEOUT) {
            return judge(h, cfg);
        }
        if started.elapsed() >= START_TIMEOUT {
            return ServerState::Failed {
                reason: format!(
                    "nothing answered on port {} after {}s",
                    cfg.port,
                    START_TIMEOUT.as_secs()
                ),
                log,
                command: cfg.command_line(),
            };
        }
        std::thread::sleep(POLL);
    }
}

/// Stop this checkout's server and start a fresh one, so it runs the code on disk.
///
/// Stops a process only when all of these hold, checked just before the signal:
/// it answers `/api/health`, reports this checkout as its root, and its pid is
/// a process whose command line runs `serve.py`. The last check is what keeps a
/// recycled pid safe. Anything else comes back as a state that says why
/// nothing was stopped. SIGTERM only: a request in flight is cut short, which
/// is what a person pressing Restart asked for, but nothing is force-killed.
pub fn restart(cfg: &Config) -> ServerState {
    let refuse = |reason: String| ServerState::Failed {
        reason,
        log: cfg.log_path(),
        command: cfg.command_line(),
    };
    let h = match server::health(&cfg.base(), PROBE_TIMEOUT) {
        Ok(h) => h,
        // Nothing to stop: a plain start.
        Err(server::ServerError::Unreachable) => return ensure_running(cfg),
        Err(_) => {
            return refuse(format!(
                "the server on port {} does not report its pid, so the app cannot tell which process to stop",
                cfg.port
            ))
        }
    };
    if h.root != cfg.repo {
        // Another checkout's server: not ours to stop.
        return judge(h, cfg);
    }
    if !runs_serve_py(h.pid) {
        return refuse(format!(
            "pid {} answers for this checkout but is not running serve.py; not stopping it",
            h.pid
        ));
    }
    let _ = Command::new("/bin/kill").arg(h.pid.to_string()).status();
    let deadline = Instant::now() + STOP_TIMEOUT;
    while server::health(&cfg.base(), PROBE_TIMEOUT).is_ok() {
        if Instant::now() >= deadline {
            return refuse(format!(
                "pid {} did not stop within {}s",
                h.pid,
                STOP_TIMEOUT.as_secs()
            ));
        }
        std::thread::sleep(POLL);
    }
    ensure_running(cfg)
}

/// Does `pid` run `serve.py`? Asked of `ps` at the moment of stopping, so a pid
/// that died and was handed to some other program is never signalled.
fn runs_serve_py(pid: u32) -> bool {
    Command::new("/bin/ps")
        .args(["-p", &pid.to_string(), "-o", "command="])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).contains("serve.py"))
        .unwrap_or(false)
}

/// Start `serve.py` in its own session so it outlives the app, logging to `out/app-serve.log`.
pub fn spawn_detached(cfg: &Config) -> std::io::Result<PathBuf> {
    let log = cfg.log_path();
    if let Some(parent) = log.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log)?;
    writeln!(
        file,
        "\n--- {} starting {}",
        now_stamp(),
        cfg.command_line()
    )?;

    // `python` may be a bare name (`python3`, looked up on PATH) or a command
    // line (`/usr/bin/env python3`, which is what `default_python` returns so
    // that a conda or pyenv python is used when one is active). Splitting here
    // keeps the config a string instead of growing a small argument type.
    // An existing file is taken whole, so a bundled interpreter under a folder
    // with a space in its name ("~/My Apps/Prose.app/…") is not split apart.
    let python = cfg.python.to_string_lossy().into_owned();
    let mut cmd = if cfg.python.is_file() {
        Command::new(&cfg.python)
    } else {
        let mut parts = python.split_whitespace();
        let program = parts.next().ok_or_else(|| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "no python command")
        })?;
        let mut cmd = Command::new(program);
        cmd.args(parts);
        cmd
    };
    // The bundled Python ships without bytecode caches (they are a third of its
    // size) and must not write them into the signed bundle: send them to Caches.
    if crate::bundle::is_bundled_python(&cfg.python) {
        if let Some(home) = std::env::var_os("HOME") {
            cmd.env(
                "PYTHONPYCACHEPREFIX",
                PathBuf::from(home).join("Library/Caches/Prose/pycache"),
            );
        }
    }
    cmd.arg(cfg.serve_py())
        .arg(cfg.port.to_string())
        .current_dir(&cfg.repo)
        .stdin(Stdio::null())
        .stdout(Stdio::from(file.try_clone()?))
        .stderr(Stdio::from(file));
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        // setsid: the server keeps running when the app quits or is killed.
        cmd.process_group(0);
    }
    cmd.spawn()?;
    Ok(log)
}

fn now_stamp() -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("unix {now}")
}

/// A line a window can show without the reader needing the plan.
pub fn describe(state: &ServerState) -> String {
    match state {
        ServerState::Unknown => "server: not checked yet".into(),
        ServerState::Starting { .. } => "server: starting…".into(),
        ServerState::Up(h) => format!("server: up (pid {})", h.pid),
        ServerState::Stale {
            health: Some(h),
            why: Stale::OtherCheckout,
        } => format!(
            "server: stale — another checkout's server is answering, from {}",
            h.root.display()
        ),
        ServerState::Stale {
            health: Some(h),
            why: Stale::OlderCode,
        } => format!(
            "server: stale — pid {} started before serve.py changed",
            h.pid
        ),
        ServerState::Stale {
            health: None,
            why: Stale::NoHealth { code },
        } => format!(
            "server: stale — something answers on port {} but not with /api/health ({code}); it is an older serve.py",
            crate::server::PORT
        ),
        ServerState::Stale { health: _, why } => {
            format!("server: stale ({})", why_name(why))
        }
        ServerState::Failed { reason, .. } => format!("server: failed — {reason}"),
    }
}

/// The full explanation of a failure: what was run and where its output went.
pub fn failure_detail(state: &ServerState) -> Option<String> {
    match state {
        ServerState::Failed {
            reason,
            log,
            command,
        } => Some(format!("{reason}\nran: {command}\nlog: {}", log.display())),
        _ => None,
    }
}
