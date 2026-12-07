//! HTTP client for `serve.py`.
//!
//! The app never edits files itself: every document operation goes through the
//! same JSON API the browser editor and the MCP server use, so there is exactly
//! one writer of `data/docs/`.

use std::path::PathBuf;
use std::time::Duration;

use serde::Deserialize;

/// Port `serve.py` listens on when `prose.py` starts it.
pub const PORT: u16 = 8765;

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Health {
    pub root: PathBuf,
    pub pid: u32,
    pub started: f64,
    pub code_mtime: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub enum ServerError {
    /// Nothing answered on the port.
    Unreachable,
    /// Answered, but not with a success status.
    Http(String),
    /// Answered with something that was not the health document.
    Parse(String),
}

impl std::fmt::Display for ServerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ServerError::Unreachable => write!(f, "nothing is listening there"),
            ServerError::Http(detail) => write!(f, "{detail}"),
            ServerError::Parse(detail) => write!(f, "unreadable answer: {detail}"),
        }
    }
}

impl std::error::Error for ServerError {}

fn agent(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        // Never through a proxy: 127.0.0.1 is this machine, and a shell that
        // exports `http_proxy` must not be able to redirect the app's own
        // probe away from its own server.
        .proxy(None)
        .build()
        .into()
}

/// Ask the server which checkout it is and when its code was last touched.
pub fn health(base: &str, timeout: Duration) -> Result<Health, ServerError> {
    let url = format!("{}/api/health", base.trim_end_matches('/'));
    let mut resp = match agent(timeout).get(&url).call() {
        Ok(r) => r,
        Err(ureq::Error::StatusCode(code)) => {
            return Err(ServerError::Http(format!("server answered {code} for {url}")))
        }
        Err(e) => return Err(ServerError::Unreachable.or_detail(e)),
    };
    let body = resp
        .body_mut()
        .read_to_string()
        .map_err(|e| ServerError::Parse(e.to_string()))?;
    serde_json::from_str(&body).map_err(|e| ServerError::Parse(e.to_string()))
}

impl ServerError {
    /// A transport error is `Unreachable` unless the server did answer.
    fn or_detail(self, e: ureq::Error) -> ServerError {
        match e {
            ureq::Error::StatusCode(code) => ServerError::Http(format!("server answered {code}")),
            other => {
                let _ = other;
                ServerError::Unreachable
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn display_says_something_a_person_can_read() {
        assert_eq!(
            ServerError::Unreachable.to_string(),
            "nothing is listening there"
        );
        assert_eq!(ServerError::Http("500".into()).to_string(), "500");
    }

    #[test]
    fn port_is_the_one_prose_py_uses() {
        assert_eq!(PORT, 8765);
    }
}
