pub mod browser;
pub mod bundle;
pub mod check;
pub mod doors;
pub mod float;
pub mod hotkey;
pub mod intent;
pub mod lifecycle;
pub mod server;
pub mod open_with;
pub mod selection;
pub mod settings;
pub mod state;
pub mod tray;
pub mod ui_window;
pub mod worker;

use std::sync::OnceLock;

/// One process-wide place to leave the waker the worker uses to wake the
/// window. `ui.waker()` only exists inside a frame, so it cannot be created in
/// `main`; a `OnceLock` is what lets the worker thread start before the first
/// frame without threading a handle through everything.
static WAKER: OnceLock<std::sync::Arc<std::sync::Mutex<Option<cpui::Waker>>>> = OnceLock::new();

/// Wakes the window from any thread. Lives here because three doors
/// (hotkey, tray, open-with) need it and none of them should own the slot.
pub fn wake_now(slot: &worker::WakerSlot) {
    worker::wake_slot(slot);
}

pub fn waker_slot() -> worker::WakerSlot {
    WAKER
        .get_or_init(|| std::sync::Arc::new(std::sync::Mutex::new(None)))
        .clone()
}
pub mod when;
