//! What the person has selected in another app, taken the way PopClip and
//! Raycast take it: send that app ⌘C, read the pasteboard, then put the
//! pasteboard back as it was.
//!
//! Why not the Accessibility API's `AXSelectedText`? Browsers, Electron apps
//! and PDF viewers mostly do not expose it, and those are where text worth
//! checking comes from. ⌘C works wherever Copy works. Both need the same
//! Accessibility permission, so the AX route would buy nothing.
//!
//! Three details carry the weight:
//!
//! * The hotkey's own modifiers are still held when its handler runs, and ⌘C
//!   with ⌃⌥ held is a different shortcut. `wait_for_modifiers_up` waits for
//!   the hands to come off first, and the event comes from a private event
//!   source with only ⌘ set, so the hardware state cannot leak into it.
//! * "Did the copy happen?" is answered by the pasteboard's `changeCount`, not
//!   by comparing text: copying the same text twice is still a copy, and an app
//!   with nothing selected leaves the count alone.
//! * The pasteboard is restored item by item and type by type, so an image or a
//!   file on the clipboard survives — not only plain text.

use std::time::Duration;

/// What `capture` found.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Captured {
    /// The selection, as plain text.
    Text(String),
    /// Copy went through but nothing was selected (or it was not text).
    Nothing,
    /// macOS has not granted Accessibility yet, so ⌘C cannot be sent. The
    /// system prompt has been shown (once per launch).
    NotTrusted,
}

/// How long the frontmost app gets to answer ⌘C. Native apps take a few
/// milliseconds; Electron and a busy browser tab can take a few hundred.
const COPY_TIMEOUT: Duration = Duration::from_millis(600);
/// How long to wait for the person to let go of the hotkey's modifiers.
const RELEASE_TIMEOUT: Duration = Duration::from_millis(800);

#[cfg(target_os = "macos")]
pub use mac::{capture, is_trusted};

#[cfg(not(target_os = "macos"))]
pub fn capture() -> Captured {
    Captured::Nothing
}

#[cfg(not(target_os = "macos"))]
pub fn is_trusted(_prompt: bool) -> bool {
    false
}

#[cfg(target_os = "macos")]
mod mac {
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Instant;

    use objc2::rc::Retained;
    use objc2::runtime::ProtocolObject;
    use objc2_app_kit::{NSPasteboard, NSPasteboardItem, NSPasteboardTypeString, NSPasteboardWriting};
    use objc2_foundation::{NSArray, NSData, NSDictionary, NSNumber, NSString};

    use super::{Captured, COPY_TIMEOUT, RELEASE_TIMEOUT};

    type CGEventRef = *mut c_void;
    type CGEventSourceRef = *mut c_void;

    // kCGEventSourceStatePrivate: an event source with its own modifier
    // state, so ⌃⌥ held on the keyboard does not ride along with our ⌘C.
    const SOURCE_PRIVATE: i32 = -1;
    const SOURCE_HID: i32 = 1;
    const TAP_HID: u32 = 0;
    const FLAG_SHIFT: u64 = 0x0002_0000;
    const FLAG_CONTROL: u64 = 0x0004_0000;
    const FLAG_ALT: u64 = 0x0008_0000;
    const FLAG_COMMAND: u64 = 0x0010_0000;
    /// kVK_ANSI_C. A physical key position: on a Dvorak layout without
    /// "Dvorak – QWERTY ⌘" this is J. The layouts most people use agree.
    const KEY_C: u16 = 8;

    #[link(name = "CoreGraphics", kind = "framework")]
    extern "C" {
        fn CGEventSourceCreate(state: i32) -> CGEventSourceRef;
        fn CGEventSourceFlagsState(state: i32) -> u64;
        fn CGEventCreateKeyboardEvent(src: CGEventSourceRef, key: u16, down: bool) -> CGEventRef;
        fn CGEventSetFlags(ev: CGEventRef, flags: u64);
        fn CGEventPost(tap: u32, ev: CGEventRef);
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    extern "C" {
        fn CFRelease(cf: *const c_void);
    }
    #[link(name = "ApplicationServices", kind = "framework")]
    extern "C" {
        fn AXIsProcessTrustedWithOptions(options: *const c_void) -> bool;
    }

    static PROMPTED: AtomicBool = AtomicBool::new(false);
    /// One capture at a time. Two overlapping ones would each snapshot the
    /// pasteboard, and the second could snapshot the first one's copy and
    /// "restore" the selection over the person's clipboard. A second press
    /// waits instead, and then sees the clipboard as it really was.
    static CAPTURING: std::sync::Mutex<()> = std::sync::Mutex::new(());

    /// Whether macOS lets this app send keystrokes. With `prompt`, the first
    /// refusal of a launch opens the system dialog that adds Prose to
    /// Privacy & Security → Accessibility; later ones stay quiet, because a
    /// dialog on every key press is worse than a sentence in the panel.
    pub fn is_trusted(prompt: bool) -> bool {
        let ask = prompt && !PROMPTED.swap(true, Ordering::SeqCst);
        // kAXTrustedCheckOptionPrompt's value; NSDictionary is toll-free
        // bridged to CFDictionary.
        let key = NSString::from_str("AXTrustedCheckOptionPrompt");
        let value = NSNumber::new_bool(ask);
        let dict: Retained<NSDictionary<NSString, NSNumber>> =
            NSDictionary::from_slices(&[&*key], &[&*value]);
        unsafe { AXIsProcessTrustedWithOptions(Retained::as_ptr(&dict) as *const c_void) }
    }

    pub fn capture() -> Captured {
        if !is_trusted(true) {
            return Captured::NotTrusted;
        }
        let _one_at_a_time = CAPTURING.lock().unwrap_or_else(|e| e.into_inner());
        // After the keys are up, so a copy the person makes while still
        // letting go is part of the clipboard we give back, not mistaken for
        // the selection.
        wait_for_modifiers_up();
        let pb = NSPasteboard::generalPasteboard();
        let saved = snapshot(&pb);
        let before = pb.changeCount();
        send_copy();

        let deadline = Instant::now() + COPY_TIMEOUT;
        while pb.changeCount() == before && Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        if pb.changeCount() == before {
            // Nothing selected: the app ignored ⌘C, so the pasteboard was
            // never touched and needs no restoring.
            return Captured::Nothing;
        }
        let text = unsafe { pb.stringForType(NSPasteboardTypeString) }.map(|s| s.to_string());
        restore(&pb, saved);
        match text {
            Some(t) if !t.trim().is_empty() => Captured::Text(t),
            _ => Captured::Nothing,
        }
    }

    fn wait_for_modifiers_up() {
        let held = FLAG_SHIFT | FLAG_CONTROL | FLAG_ALT | FLAG_COMMAND;
        let deadline = Instant::now() + RELEASE_TIMEOUT;
        while unsafe { CGEventSourceFlagsState(SOURCE_HID) } & held != 0 && Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }

    fn send_copy() {
        unsafe {
            let src = CGEventSourceCreate(SOURCE_PRIVATE);
            for down in [true, false] {
                let ev = CGEventCreateKeyboardEvent(src, KEY_C, down);
                if ev.is_null() {
                    continue;
                }
                CGEventSetFlags(ev, FLAG_COMMAND);
                CGEventPost(TAP_HID, ev);
                CFRelease(ev as *const c_void);
            }
            if !src.is_null() {
                CFRelease(src as *const c_void);
            }
        }
    }

    /// Every item, every type, as bytes. Reading a type forces a lazily
    /// promised one, which is the price of giving it back intact.
    type Snapshot = Vec<Vec<(Retained<NSString>, Retained<NSData>)>>;

    fn snapshot(pb: &NSPasteboard) -> Snapshot {
        let Some(items) = pb.pasteboardItems() else { return Vec::new() };
        items
            .iter()
            .map(|item| {
                item.types()
                    .iter()
                    .filter_map(|ty| item.dataForType(&ty).map(|d| (ty, d)))
                    .collect()
            })
            .collect()
    }

    fn restore(pb: &NSPasteboard, saved: Snapshot) {
        pb.clearContents();
        if saved.is_empty() {
            return;
        }
        let items: Vec<Retained<ProtocolObject<dyn NSPasteboardWriting>>> = saved
            .into_iter()
            .map(|types| {
                let item = NSPasteboardItem::new();
                for (ty, data) in types {
                    item.setData_forType(&data, &ty);
                }
                ProtocolObject::from_retained(item)
            })
            .collect();
        pb.writeObjects(&NSArray::from_retained_slice(&items));
    }
}
