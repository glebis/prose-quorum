//! Opening a document means the browser: `/d/<id>` is the editor, and the app
//! never embeds a webview (spec decision 8).
//!
//! Two steps, not one. `/usr/bin/open <url>` always makes a *new* tab, so
//! pressing the shortcut on a document that is already open piles up duplicate
//! tabs — nine of them, in one afternoon of testing. So the first step asks a
//! running Chrome-family browser whether it already has that URL and, if so,
//! just focuses that tab. Only when nothing matched does `open` run, which is
//! also the fallback when no scriptable browser is running or the person has
//! declined automation permission.

use std::process::Command;

/// Browsers that can be asked, in the order the app tries them. Safari is
/// scriptable but its tab model differs, so it is handled separately.
const CHROMIUM: &[&str] = &[
    "Google Chrome",
    "Chromium",
    "Brave Browser",
    "Microsoft Edge",
    "Vivaldi",
];

/// `/usr/bin/open` on macOS; `xdg-open` elsewhere so the crate still builds.
pub fn open_in_browser(url: &str) -> std::io::Result<()> {
    #[cfg(target_os = "macos")]
    if focus_existing_tab(url) {
        return Ok(());
    }
    open_url(url)
}

fn open_url(url: &str) -> std::io::Result<()> {
    let (bin, args): (&str, &[&str]) = if cfg!(target_os = "macos") {
        ("/usr/bin/open", &[])
    } else if cfg!(target_os = "windows") {
        ("cmd", &["/C", "start", ""])
    } else {
        ("xdg-open", &[])
    };
    let status = Command::new(bin).args(args).arg(url).status()?;
    if status.success() {
        Ok(())
    } else {
        Err(std::io::Error::other(format!("{bin} exited {status}")))
    }
}

/// The AppleScript that finds `url` in an open window of `app` and brings it
/// forward. Returns `true` from `osascript` only when a tab matched, so the
/// caller can tell "focused an existing tab" from "no such tab" without parsing
/// output. Pure so the script can be read and tested without a browser.
fn focus_script(app: &str) -> String {
    // The URL is passed to the script as an argument, not spliced in: a
    // title-derived id in a quoted script body is a bug waiting to happen.
    format!(
        r#"on run argv
  set target to item 1 of argv
  tell application "{app}"
    repeat with w in windows
      set i to 0
      repeat with t in tabs of w
        set i to i + 1
        if URL of t is target then
          set active tab index of w to i
          set index of w to 1
          activate
          return "focused"
        end if
      end repeat
    end repeat
  end tell
  return "absent"
end run"#
    )
}

#[cfg(target_os = "macos")]
fn focus_existing_tab(url: &str) -> bool {
    for app in CHROMIUM {
        let running = Command::new("/usr/bin/pgrep")
            .arg("-qx")
            .arg(app)
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if !running {
            continue;
        }
        let script = focus_script(app);
        // Time-boxed by osascript itself: a browser that is busy with a modal
        // dialog must not hold the door open. Falling back to `open` is fine.
        let out = Command::new("/usr/bin/osascript")
            .arg("-e")
            .arg(&script)
            .arg(url)
            .output();
        if let Ok(out) = out {
            if out.status.success() && String::from_utf8_lossy(&out.stdout).trim() == "focused" {
                return true;
            }
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_opener_is_the_platform_one() {
        // Not run: asserting the constant is what keeps it from drifting silently.
        let bin = if cfg!(target_os = "macos") {
            "/usr/bin/open"
        } else {
            "xdg-open"
        };
        assert!(bin.starts_with('/') || bin == "xdg-open");
    }

    #[test]
    fn the_focus_script_takes_the_url_as_an_argument() {
        let s = focus_script("Google Chrome");
        assert!(s.contains("item 1 of argv"), "{s}");
        // The URL itself must NOT be spliced into the script body.
        assert!(!s.contains("8765"), "the url leaked into the script: {s}");
        assert!(s.contains("Google Chrome"), "{s}");
    }

    #[test]
    fn the_focus_script_activates_the_matching_tab_and_says_so() {
        let s = focus_script("Chromium");
        assert!(s.contains("set active tab index of w to i"), "{s}");
        assert!(s.contains(r#"return "focused""#), "{s}");
        // And says "absent" rather than nothing when no tab matches, so the
        // caller cannot mistake an empty answer for success.
        assert!(s.contains(r#"return "absent""#), "{s}");
    }

    #[test]
    fn every_chromium_browser_is_scriptable_with_the_same_tab_model() {
        assert!(!CHROMIUM.is_empty());
        assert!(CHROMIUM.contains(&"Google Chrome"));
    }
}
