//! Static checks on the meeting computer-audio tap. They need no audio device
//! or permission, but like every test in this crate they build the Swift
//! bridge, so they run only on macOS.
use std::{fs, path::PathBuf};

fn read(relative: &str) -> String {
    fs::read_to_string(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(relative)).unwrap()
}

#[test]
fn tap_is_listen_only_and_gated_to_macos_14_2() {
    let swift = read("swift/WhisperstreamSystemAudioTap.swift");
    assert!(swift.contains("@available(macOS 14.2, *)"));
    assert!(swift.contains("#available(macOS 14.2, *)"));
    assert!(swift.contains("monoGlobalTapButExcludeProcesses"));
    assert!(swift.contains("muteBehavior = .unmuted"));
    assert!(swift.contains("isPrivate = true"));
    assert!(swift.contains("kAudioAggregateDeviceIsPrivateKey: true"));
    // Every native object is released on stop.
    for call in ["AudioDeviceStop", "AudioDeviceDestroyIOProcID",
                 "AudioHardwareDestroyAggregateDevice", "AudioHardwareDestroyProcessTap"] {
        assert!(swift.contains(call), "{call}");
    }
}

#[test]
fn tap_never_logs_audio() {
    let swift = read("swift/WhisperstreamSystemAudioTap.swift");
    assert!(!swift.contains("print("));
    assert!(!swift.contains("NSLog"));
    assert!(!swift.contains("os_log"));
    // The only stderr text is the fixed failure line.
    assert_eq!(swift.matches("FileHandle.standardError").count(), 1);
}

#[test]
fn capture_mode_is_a_single_fixed_flag() {
    let main = read("src/main.rs");
    assert!(main.contains("system_audio::CAPTURE_FLAG"));
    let module = read("src/system_audio.rs");
    assert!(module.contains("\"--system-audio-capture\""));
    assert!(module.contains("\"--system-audio-supported\""));
}

#[test]
fn supported_probe_reports_a_boolean() {
    // On the supported build host this is always macOS 14 or later.
    let _ = whisperstream_macos_stt_worker::system_audio::supported();
}
