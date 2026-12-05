//! Tray (Windows) and menu-bar (macOS) Start meeting / End meeting item backed
//! by the engine's meeting API.
//!
//! A background poller reads the content-free `GET /api/meetings/state` and
//! relabels one menu item: "Start meeting", or "End meeting" with the elapsed
//! time (right-aligned on Windows). It polls every second while a meeting
//! records and every few seconds otherwise; hovering the icon wakes it at once
//! so the label is current before the menu opens. Clicking performs the action
//! the label showed, over HTTP, never through the WebView.
//!
//! Refresh semantics differ by platform. A Windows popup menu is a snapshot,
//! so it shows whatever the poller last set before the menu opened. On macOS
//! muda keeps the same `NSMenuItem` and sets its title and enabled state in
//! place, and AppKit redraws an open menu when they change, so the
//! once-a-second poll keeps the elapsed time ticking while the menu is open.

use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tauri::menu::MenuItem;

use crate::engine_http;

pub(crate) const MEETING_ITEM_ID: &str = "meeting";
pub(crate) const START_LABEL: &str = "Start meeting";
const END_LABEL: &str = "End meeting";
// Win32 menus right-align text after a tab. AppKit does not, so macOS uses a
// plain space.
#[cfg(not(target_os = "macos"))]
const ELAPSED_SEPARATOR: &str = "\t";
#[cfg(target_os = "macos")]
const ELAPSED_SEPARATOR: &str = " ";
const POLL_RECORDING: Duration = Duration::from_secs(1);
const POLL_IDLE: Duration = Duration::from_secs(5);
const HTTP_TIMEOUT: Duration = Duration::from_secs(2);
// Starting opens capture devices, so allow it longer than a state read.
const ACTION_TIMEOUT: Duration = Duration::from_secs(15);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum MeetingAction {
    Start,
    End,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct MeetingItemView {
    pub action: MeetingAction,
    pub label: String,
    pub enabled: bool,
}

/// Map a `/api/meetings/state` body (or `None` when unreachable) to the item.
pub(crate) fn view_for_state(state: Option<&serde_json::Value>) -> MeetingItemView {
    let start = |enabled| MeetingItemView {
        action: MeetingAction::Start,
        label: START_LABEL.to_string(),
        enabled,
    };
    let Some(state) = state else {
        return start(false);
    };
    if state.get("phase").and_then(|value| value.as_str()) == Some("recording") {
        let elapsed = state
            .get("elapsed_s")
            .and_then(|value| value.as_f64())
            .unwrap_or(0.0);
        return MeetingItemView {
            action: MeetingAction::End,
            label: format!("{END_LABEL}{ELAPSED_SEPARATOR}{}", format_elapsed(elapsed)),
            enabled: true,
        };
    }
    let available = state
        .get("available")
        .and_then(|value| value.as_bool())
        .unwrap_or(false);
    start(available)
}

/// `m:ss` under an hour, `h:mm:ss` after.
pub(crate) fn format_elapsed(seconds: f64) -> String {
    let total = if seconds.is_finite() && seconds > 0.0 {
        seconds.floor() as u64
    } else {
        0
    };
    let (hours, minutes, secs) = (total / 3600, (total % 3600) / 60, total % 60);
    if hours > 0 {
        format!("{hours}:{minutes:02}:{secs:02}")
    } else {
        format!("{minutes}:{secs:02}")
    }
}

fn fetch_state() -> Option<serde_json::Value> {
    let response = engine_http::request("GET", "/api/meetings/state", None, HTTP_TIMEOUT)?;
    if !response.is_success() {
        return None;
    }
    serde_json::from_slice(&response.body).ok()
}

/// Shared between the poller, the menu click and the tray hover.
#[derive(Clone)]
pub(crate) struct TrayMeeting {
    shown_action: Arc<Mutex<MeetingAction>>,
    wake: Sender<()>,
}

impl TrayMeeting {
    /// Start the poller for `item`. The thread lives as long as the process.
    pub(crate) fn spawn(item: MenuItem<tauri::Wry>) -> Self {
        let (wake, receiver) = mpsc::channel();
        let shown_action = Arc::new(Mutex::new(MeetingAction::Start));
        let poller_action = Arc::clone(&shown_action);
        let spawned = std::thread::Builder::new()
            .name("tray-meeting".into())
            .spawn(move || poll(item, poller_action, receiver));
        if spawned.is_err() {
            eprintln!("[tray] meeting poller failed to start");
        }
        Self { shown_action, wake }
    }

    /// Refresh the label now (tray hover, after an action).
    pub(crate) fn refresh(&self) {
        let _ = self.wake.send(());
    }

    /// Perform the action the item showed. Runs off the UI thread.
    pub(crate) fn activate(&self, app: &tauri::AppHandle) {
        let action = *self
            .shown_action
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let this = self.clone();
        let app = app.clone();
        std::thread::spawn(move || {
            let (path, body) = match action {
                MeetingAction::Start => ("/api/meetings/start", Some("{}")),
                MeetingAction::End => ("/api/meetings/end", None),
            };
            let response = engine_http::request("POST", path, body, ACTION_TIMEOUT);
            let status = response.as_ref().map(|response| response.status);
            eprintln!("[tray] meeting action={action:?} status={status:?}");
            // A refused start (Lockdown locked, history unavailable, no
            // microphone) brings up the app, where the reason is shown.
            if action == MeetingAction::Start
                && !response.as_ref().is_some_and(|response| response.is_success())
            {
                let handle = app.clone();
                let _ = app.run_on_main_thread(move || show_main_window(&handle));
            }
            this.refresh();
        });
    }
}

#[cfg(target_os = "windows")]
fn show_main_window(app: &tauri::AppHandle) {
    crate::windows_window_lifecycle::show_main_window(app);
}

#[cfg(target_os = "macos")]
fn show_main_window(app: &tauri::AppHandle) {
    crate::macos_window_lifecycle::show_main_window(app);
}

fn poll(
    item: MenuItem<tauri::Wry>,
    shown_action: Arc<Mutex<MeetingAction>>,
    wake: Receiver<()>,
) {
    let mut shown: Option<MeetingItemView> = None;
    loop {
        let view = view_for_state(fetch_state().as_ref());
        if shown.as_ref() != Some(&view) {
            let previous = shown.as_ref();
            if previous.map(|previous| &previous.label) != Some(&view.label) {
                let _ = item.set_text(&view.label);
            }
            if previous.map(|previous| previous.enabled) != Some(view.enabled) {
                let _ = item.set_enabled(view.enabled);
            }
            *shown_action
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner()) = view.action;
        }
        let interval = if view.action == MeetingAction::End {
            POLL_RECORDING
        } else {
            POLL_IDLE
        };
        shown = Some(view);
        match wake.recv_timeout(interval) {
            Ok(()) => while wake.try_recv().is_ok() {},
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn unreachable_engine_disables_start() {
        let view = view_for_state(None);
        assert_eq!(view.action, MeetingAction::Start);
        assert_eq!(view.label, "Start meeting");
        assert!(!view.enabled);
    }

    #[test]
    fn unavailable_capture_disables_start() {
        let state = json!({"available": false, "phase": "idle", "elapsed_s": null});
        let view = view_for_state(Some(&state));
        assert_eq!(view.action, MeetingAction::Start);
        assert!(!view.enabled);
    }

    #[test]
    fn idle_and_processing_offer_start() {
        for phase in ["idle", "processing"] {
            let state = json!({"available": true, "phase": phase, "elapsed_s": null});
            let view = view_for_state(Some(&state));
            assert_eq!(view.action, MeetingAction::Start);
            assert_eq!(view.label, "Start meeting");
            assert!(view.enabled);
        }
    }

    #[test]
    fn recording_offers_end_with_elapsed_time() {
        let state = json!({"available": true, "phase": "recording", "elapsed_s": 1122.4});
        let view = view_for_state(Some(&state));
        assert_eq!(view.action, MeetingAction::End);
        assert_eq!(view.label, format!("End meeting{ELAPSED_SEPARATOR}18:42"));
        assert!(view.enabled);
    }

    #[test]
    fn elapsed_separator_matches_the_platform_menu() {
        #[cfg(target_os = "windows")]
        assert_eq!(ELAPSED_SEPARATOR, "\t");
        #[cfg(target_os = "macos")]
        assert_eq!(ELAPSED_SEPARATOR, " ");
    }

    #[test]
    fn elapsed_formats_minutes_and_hours() {
        assert_eq!(format_elapsed(0.0), "0:00");
        assert_eq!(format_elapsed(5.9), "0:05");
        assert_eq!(format_elapsed(3599.0), "59:59");
        assert_eq!(format_elapsed(3723.0), "1:02:03");
        assert_eq!(format_elapsed(f64::NAN), "0:00");
        assert_eq!(format_elapsed(-3.0), "0:00");
    }

    #[test]
    fn labels_have_no_em_dashes() {
        assert!(!START_LABEL.contains('\u{2014}'));
        assert!(!END_LABEL.contains('\u{2014}'));
    }
}
