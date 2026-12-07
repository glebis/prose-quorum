//! Finder's "Open With → Prose", and `open -a Prose file.md`.
//!
//! macOS does not pass these files as argv: LaunchServices hands the app an
//! `NSApplicationDelegate` call, `application:openURLs:`. CPUI does not expose
//! its `NSApp` delegate, so this module adds that one method to winit's existing
//! delegate class with `class_addMethod`.
//!
//! The delegate itself is **never** replaced. winit 0.30 owns it, and swapping
//! it out kills the event loop (the audit found this the hard way). Adding a
//! method to a class and replacing a delegate look similar and are not.
//!
//! The timing is the honest weak point: the delegate does not exist before
//! `cpui::run` has built the event loop, so this is installed on the first
//! frame. A file opened while the app is running always lands. A *cold* launch
//! (double-click with the app not running) depends on LaunchServices delivering
//! the event after the first frame, which is what the manual acceptance
//! protocol checks — and what `from_argv` covers as a fallback for
//! `open -a Prose file.md`, where the path does arrive as an argument.

use std::path::PathBuf;
use std::sync::mpsc::Sender;
use std::sync::Mutex;

use crate::intent::Intent;
use crate::ui_window::Msg;

/// Where the delegate method sends what it receives. `Mutex::new(None)` is const
/// so this needs no lazy initialisation and no `unsafe` global.
static SINK: Mutex<Option<Sender<Msg>>> = Mutex::new(None);
static WAKER: Mutex<Option<crate::worker::WakerSlot>> = Mutex::new(None);
static INSTALLED: Mutex<bool> = Mutex::new(false);

/// `file:///…` URLs to paths, ignoring everything that is not a local file.
/// Pure, so the rule can be tested without a running app.
pub fn url_to_paths(urls: &[String]) -> Vec<PathBuf> {
    urls.iter()
        .filter_map(|u| u.strip_prefix("file://"))
        .filter_map(|rest| {
            // The authority part is empty for local files; skip "localhost" too,
            // which some tools emit.
            let path = match rest.strip_prefix("localhost") {
                Some(p) => p,
                None => rest,
            };
            if !path.starts_with('/') {
                return None;
            }
            Some(PathBuf::from(unescape(path)))
        })
        .collect()
}

fn unescape(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hi = (bytes[i + 1] as char).to_digit(16);
            let lo = (bytes[i + 2] as char).to_digit(16);
            match (hi, lo) {
                (Some(h), Some(l)) => {
                    out.push((h * 16 + l) as u8);
                    i += 3;
                    continue;
                }
                _ => {}
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Called from `main` before `cpui::run`, because a cold launch (double-click a
/// `.md` with the app not running) delivers the file **during**
/// `finishLaunching`, before winit has run a single frame. Adding the method on
/// the first frame is too late for that launch: AppKit has already tried the
/// delegate, found no method, and dropped the file.
///
/// The hook is a notification observer on
/// `NSApplicationWillFinishLaunchingNotification`, which fires before
/// `finishLaunching` opens the files. By then winit has already created its
/// event loop and set its delegate, so `AnyClass::get("WinitApplicationDelegate")`
/// resolves and the method can be added in time.
#[cfg(target_os = "macos")]
pub fn install_early(tx: Sender<Msg>, waker: crate::worker::WakerSlot) -> Result<(), String> {
    match SINK.lock() {
        Ok(mut sink) => *sink = Some(tx),
        Err(_) => return Err("the Finder sink lock is poisoned".into()),
    }
    if let Ok(mut w) = WAKER.lock() {
        *w = Some(waker);
    }
    observe_will_finish_launching()
}

#[cfg(not(target_os = "macos"))]
pub fn install_early(_tx: Sender<Msg>, _waker: crate::worker::WakerSlot) -> Result<(), String> {
    Err("Finder integration is macOS only".into())
}

/// Registers the observer once, on the main thread, before the event loop runs.
#[cfg(target_os = "macos")]
fn observe_will_finish_launching() -> Result<(), String> {
    use objc2_app_kit::NSApplicationWillFinishLaunchingNotification;
    use objc2_foundation::NSNotificationCenter;
    use objc2::{sel, MainThreadMarker};

    if MainThreadMarker::new().is_none() {
        return Err("the Finder door has to be installed on the main thread".into());
    }
    let observer = observer_instance();
    // The observer is leaked on purpose: the notification centre does not retain
    // its observers, so this object must outlive every notification.
    let center = NSNotificationCenter::defaultCenter();
    unsafe {
        center.addObserver_selector_name_object(
            &observer,
            sel!(proseWillFinishLaunching:),
            Some(NSApplicationWillFinishLaunchingNotification),
            None,
        );
    }
    Ok(())
}

/// A single object of a class that has exactly one method. Created on first use
/// and never freed.
#[cfg(target_os = "macos")]
fn observer_instance() -> objc2::rc::Retained<objc2::runtime::AnyObject> {
    use objc2::rc::Retained;
    use objc2::runtime::{AnyClass, AnyObject, Imp};
    use objc2::{class, ffi, msg_send, sel};

    if let Some(ptr) = OBSERVER.lock().ok().and_then(|g| *g) {
        // SAFETY: the pointer was retained by `observer_instance` and never
        // released; it is an `AnyObject` allocated by this function.
        return unsafe { Retained::retain(ptr as *mut AnyObject) }
            .expect("the observer instance is alive for the life of the process");
    }

    let name = c"ProseFinderObserver";
    let cls: &AnyClass = match AnyClass::get(name) {
        Some(c) => c,
        None => {
            let superclass = class!(NSObject);
            // SAFETY: the name is a valid NUL-terminated C string that outlives
            // the class, and this runs on the main thread before the loop starts.
            let raw = unsafe {
                ffi::objc_allocateClassPair(
                    superclass as *const AnyClass as *mut AnyClass,
                    name.as_ptr(),
                    0,
                )
            };
            assert!(!raw.is_null(), "could not allocate the Finder observer class");
            let imp: Imp =
                unsafe { std::mem::transmute(will_finish_launching as *const () as *const std::ffi::c_void) };
            unsafe {
                ffi::class_addMethod(
                    raw,
                    sel!(proseWillFinishLaunching:),
                    imp,
                    c"v@:@".as_ptr(),
                );
                ffi::objc_registerClassPair(raw);
                &*(raw as *const AnyClass)
            }
        }
    };

    // SAFETY: `+alloc`/`-init` on a subclass of NSObject.
    let obj: Retained<AnyObject> = unsafe {
        let allocated: *mut AnyObject = msg_send![cls, alloc];
        Retained::from_raw(msg_send![allocated, init]).expect("init never returns nil for NSObject")
    };
    if let Ok(mut g) = OBSERVER.lock() {
        *g = Some(Retained::as_ptr(&obj) as usize);
    }
    // One leaked reference: the notification centre does not retain observers,
    // so this object must outlive every notification.
    let extra = obj.clone();
    std::mem::forget(extra);
    obj
}

/// Fires before AppKit opens the files named on the command line or in the Odoc
/// Apple Event. This is the moment the delegate method has to exist.
#[cfg(target_os = "macos")]
extern "C" fn will_finish_launching(
    _this: *mut objc2::runtime::AnyObject,
    _cmd: objc2::runtime::Sel,
    _note: *mut objc2::runtime::AnyObject,
) {
    if let Err(why) = add_delegate_method() {
        // There is no window yet, so record it; the window shows it on the
        // first frame together with the other door failures.
        if let Ok(mut g) = EARLY_FAILURE.lock() {
            *g = Some(why);
        }
    }
}

/// Why the cold-launch hook could not be wired, if it could not.
pub static EARLY_FAILURE: Mutex<Option<String>> = Mutex::new(None);

/// Takes the cold-launch failure, if there was one. Called once, when the
/// window is built, so the person hears about a door that is not there.
pub fn early_failure() -> Option<String> {
    EARLY_FAILURE.lock().ok().and_then(|mut g| g.take())
}

/// The retained observer, as a pointer (classes cannot be sent across threads).
#[cfg(target_os = "macos")]
static OBSERVER: Mutex<Option<usize>> = Mutex::new(None);

/// Routes Finder's files into the window. Safe to call more than once; only the
/// first call does anything.
pub fn install(tx: Sender<Msg>, waker: crate::worker::WakerSlot) -> Result<(), String> {
    match SINK.lock() {
        Ok(mut sink) => *sink = Some(tx),
        Err(_) => return Err("the Finder sink lock is poisoned".into()),
    }
    if let Ok(mut w) = WAKER.lock() {
        *w = Some(waker);
    }
    add_delegate_method()
}

/// The Objective-C half. Kept in its own function so the pure parts above can be
/// tested on any platform and read without an `unsafe` block in the way.
#[cfg(target_os = "macos")]
fn add_delegate_method() -> Result<(), String> {
    use objc2::runtime::{AnyClass, Imp, Sel};
    use objc2::{msg_send, sel};
    use objc2_app_kit::NSApplication;

    let mut installed = INSTALLED.lock().map_err(|_| "lock poisoned".to_string())?;
    if *installed {
        return Ok(());
    }

    let mtm = objc2::MainThreadMarker::new()
        .ok_or("not on the main thread — the Finder door must be installed from a frame")?;
    let app = NSApplication::sharedApplication(mtm);
    let delegate = app.delegate()
        .ok_or("the app has no delegate yet — Finder Open With will not work for this launch")?;

    // SAFETY: `delegate` is a live object; `class` is an object method.
    let class: &AnyClass = unsafe { msg_send![&*delegate, class] };

    let selector: Sel = sel!(application:openURLs:);
    // SAFETY: `open_urls_imp` has the signature `v@:@@` (void, self, _cmd,
    // NSApplication*, NSArray<NSURL *>*), which is what AppKit calls it with.
    let imp: Imp = unsafe { std::mem::transmute(open_urls_imp as *const ()) };
    let added: bool = unsafe {
        objc2::ffi::class_addMethod(
            class as *const AnyClass as *mut AnyClass,
            selector,
            imp,
            c"v@:@@".as_ptr(),
        )
    }
    .into();

    if !added {
        // Either a previous frame got here first, or this class will not take
        // the method. Only the second is a failure, so check rather than assume.
        let found = unsafe {
            objc2::ffi::class_getInstanceMethod(class as *const AnyClass as *mut AnyClass, selector)
        };
        if found.is_null() {
            return Err("this delegate class would not accept application:openURLs:".into());
        }
    }

    *installed = true;
    Ok(())
}

#[cfg(not(target_os = "macos"))]
fn add_delegate_method() -> Result<(), String> {
    Err("Finder integration is macOS only".into())
}

#[cfg(target_os = "macos")]
extern "C" fn open_urls_imp(
    _this: *mut objc2::runtime::AnyObject,
    _cmd: objc2::runtime::Sel,
    _app: *mut objc2::runtime::AnyObject,
    urls: *mut objc2::runtime::AnyObject,
) {
    use objc2::runtime::AnyObject;
    use objc2::msg_send;
    if urls.is_null() {
        return;
    }
    // SAFETY: AppKit passes an `NSArray<NSURL *> *` for this selector.
    let paths: Vec<PathBuf> = unsafe {
        let arr = &*(urls as *const objc2_foundation::NSArray<AnyObject>);
        let count: usize = msg_send![arr, count];
        let mut out = Vec::with_capacity(count);
        for i in 0..count {
            let url: *mut AnyObject = msg_send![arr, objectAtIndex: i];
            if url.is_null() {
                continue;
            }
            let url = &*url;
            let s: *mut objc2_foundation::NSString = msg_send![url, path];
            if s.is_null() {
                continue;
            }
            out.push(PathBuf::from((&*s).to_string()));
        }
        out
    };
    if paths.is_empty() {
        return;
    }
    if let Ok(sink) = SINK.lock() {
        if let Some(tx) = sink.as_ref() {
            let _ = tx.send(Msg::Intents(
                paths.into_iter().map(Intent::OpenPath).collect(),
            ));
            if let Ok(w) = WAKER.lock() {
                if let Some(slot) = w.as_ref() {
                    crate::worker::wake_slot(slot);
                }
            }
        }
    }
}


#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_local_file_url_becomes_a_path() {
        let paths = url_to_paths(&["file:///tmp/notes.md".into()]);
        assert_eq!(paths, vec![PathBuf::from("/tmp/notes.md")]);
    }

    #[test]
    fn percent_escapes_are_decoded() {
        let paths = url_to_paths(&["file:///tmp/a%20b%2Bc.md".into()]);
        assert_eq!(paths, vec![PathBuf::from("/tmp/a b+c.md")]);
    }

    #[test]
    fn a_non_file_url_is_ignored() {
        let paths = url_to_paths(&["https://example.com/x.md".into(), "mailto:a@b".into()]);
        assert!(paths.is_empty(), "{paths:?}");
    }

    #[test]
    fn a_mixed_list_keeps_only_the_files() {
        let paths = url_to_paths(&[
            "https://x".into(),
            "file:///tmp/one.md".into(),
            "file:///tmp/two.txt".into(),
        ]);
        assert_eq!(
            paths,
            vec![PathBuf::from("/tmp/one.md"), PathBuf::from("/tmp/two.txt")]
        );
    }

    #[test]
    fn a_localhost_authority_is_dropped() {
        let paths = url_to_paths(&["file://localhost/tmp/x.md".into()]);
        assert_eq!(paths, vec![PathBuf::from("/tmp/x.md")]);
    }

    #[test]
    fn invalid_escapes_are_left_alone_rather_than_dropped() {
        let paths = url_to_paths(&["file:///tmp/100%zz.md".into()]);
        assert_eq!(paths, vec![PathBuf::from("/tmp/100%zz.md")]);
    }

    #[test]
    fn a_directory_url_still_becomes_a_path_the_window_can_refuse() {
        // The window refuses directories with a sentence; this layer must not
        // silently discard them, or the person gets no explanation.
        let paths = url_to_paths(&["file:///tmp/".into()]);
        assert_eq!(paths, vec![PathBuf::from("/tmp/")]);
    }
}
