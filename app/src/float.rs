//! The check panel's manners: it appears next to the pointer, stays above the
//! app the person was reading in, and hands the focus back to that app when it
//! closes. cpui opens ordinary windows, so the AppKit parts are done here, by
//! finding the panel's NSWindow by its title.

/// The panel's title. `raise` finds the NSWindow by it.
pub const PANEL_TITLE: &str = "Prose check";

#[cfg(target_os = "macos")]
pub use mac::{frontmost_pid, open_accessibility_settings, panel_origin, raise, return_focus};

#[cfg(not(target_os = "macos"))]
pub fn frontmost_pid() -> Option<i32> {
    None
}
#[cfg(not(target_os = "macos"))]
pub fn panel_origin(_w: f64, _h: f64) -> Option<(f64, f64)> {
    None
}
#[cfg(not(target_os = "macos"))]
pub fn raise() -> bool {
    true
}
#[cfg(not(target_os = "macos"))]
pub fn return_focus(_pid: i32) {}
#[cfg(not(target_os = "macos"))]
pub fn open_accessibility_settings() {}

#[cfg(target_os = "macos")]
mod mac {
    use objc2::MainThreadMarker;
    use objc2_app_kit::{
        NSApplication, NSApplicationActivationOptions, NSEvent, NSRunningApplication, NSScreen,
        NSWorkspace,
    };
    use objc2_foundation::{NSPoint, NSString};

    use super::PANEL_TITLE;

    /// NSFloatingWindowLevel: above ordinary windows, below menus.
    const FLOATING_LEVEL: isize = 3;
    /// Gap between the pointer and the panel's corner.
    const OFFSET: f64 = 14.0;

    /// The app the person is in when they press the shortcut, so the panel
    /// can give the focus back. Our own pid is not worth returning to.
    pub fn frontmost_pid() -> Option<i32> {
        let app = NSWorkspace::sharedWorkspace().frontmostApplication()?;
        let pid = app.processIdentifier();
        (pid != std::process::id() as i32).then_some(pid)
    }

    /// Where a `w`×`h` panel goes: below and to the right of the pointer,
    /// pulled back inside the screen the pointer is on. In cpui's (winit's)
    /// coordinates — origin at the top left of the primary screen, y down —
    /// while AppKit's start at the bottom left, y up.
    pub fn panel_origin(w: f64, h: f64) -> Option<(f64, f64)> {
        let mtm = MainThreadMarker::new()?;
        let mouse: NSPoint = NSEvent::mouseLocation();
        let screens = NSScreen::screens(mtm);
        let primary_h = screens.firstObject()?.frame().size.height;
        let screen = screens.iter().find(|s| {
            let f = s.frame();
            mouse.x >= f.origin.x
                && mouse.x < f.origin.x + f.size.width
                && mouse.y >= f.origin.y
                && mouse.y < f.origin.y + f.size.height
        })?;
        let v = screen.visibleFrame();
        // Visible frame, flipped to top-left coordinates.
        let (left, top) = (v.origin.x, primary_h - (v.origin.y + v.size.height));
        let (right, bottom) = (left + v.size.width, top + v.size.height);

        let mx = mouse.x;
        let my = primary_h - mouse.y;
        let mut x = mx + OFFSET;
        let mut y = my + OFFSET;
        // No room to the right or below: flip to the other side of the pointer.
        if x + w > right {
            x = mx - OFFSET - w;
        }
        if y + h > bottom {
            y = my - OFFSET - h;
        }
        Some((x.clamp(left, (right - w).max(left)), y.clamp(top, (bottom - h).max(top))))
    }

    /// Floats the panel and gives it the keyboard, so Esc reaches it. Returns
    /// false while cpui has not created the window yet; called again next frame.
    pub fn raise() -> bool {
        let Some(mtm) = MainThreadMarker::new() else { return false };
        let app = NSApplication::sharedApplication(mtm);
        let title = NSString::from_str(PANEL_TITLE);
        let Some(win) = app.windows().iter().find(|w| w.title().isEqualToString(&title)) else {
            return false;
        };
        win.setLevel(FLOATING_LEVEL);
        // Key first, then activate: activation brings forward only the key and
        // main windows, so the Prose list does not jump in front of the
        // person's document along with the panel.
        win.makeKeyAndOrderFront(None);
        #[allow(deprecated)]
        app.activateIgnoringOtherApps(true);
        true
    }

    /// Back to the app the person was reading in. Activation is cooperative
    /// since macOS 14: a plain `activate` of another app is ignored unless the
    /// active app first yields to it, which is what the first call does.
    pub fn return_focus(pid: i32) {
        let Some(target) = NSRunningApplication::runningApplicationWithProcessIdentifier(pid) else {
            return;
        };
        if let Some(mtm) = MainThreadMarker::new() {
            NSApplication::sharedApplication(mtm).yieldActivationToApplication(&target);
        }
        let me = NSRunningApplication::currentApplication();
        if !target.activateFromApplication_options(&me, NSApplicationActivationOptions::empty()) {
            target.activateWithOptions(NSApplicationActivationOptions::empty());
        }
    }

    /// Privacy & Security → Accessibility, opened at the list Prose is in.
    pub fn open_accessibility_settings() {
        let _ = std::process::Command::new("/usr/bin/open")
            .arg("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
            .spawn();
    }
}
