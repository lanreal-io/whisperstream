//! Meeting computer-audio capture mode (`--system-audio-capture`).
//!
//! The Swift side (`swift/WhisperstreamSystemAudioTap.swift`) owns the Core
//! Audio process tap and writes the framed audio to stdout itself; this module
//! only exposes the two FFI entry points. The mode shares the worker binary so
//! the app bundle, signing and staging keep one native executable.

extern "C" {
    fn ws_system_audio_capture_main() -> i32;
    fn ws_system_audio_supported() -> i32;
}

pub const CAPTURE_FLAG: &str = "--system-audio-capture";
pub const SUPPORTED_FLAG: &str = "--system-audio-supported";

/// Run capture until stdin reaches EOF; returns the process exit code.
pub fn run_capture() -> i32 {
    unsafe { ws_system_audio_capture_main() }
}

/// True when this macOS can create process taps (14.2 or later).
pub fn supported() -> bool {
    unsafe { ws_system_audio_supported() == 1 }
}
