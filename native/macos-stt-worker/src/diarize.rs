//! Meeting speaker diarization modes.
//!
//! `--diarize-nemotron <model_root> <preset> <wav>` diarizes one WAV after the
//! meeting. `--diarize-nemotron-stream <model_root> <preset>` labels one
//! channel live: see [`run_stream`].
//!
//! One-shot: read a 16 kHz mono PCM16 WAV, run Nemotron 3 Diarization through
//! the Swift bridge (`swift/WhisperstreamDiarizeBridge.swift`) from the exact
//! cached CoreML files under `model_root`, print `{"turns": [[start, end,
//! speaker], ...]}` on stdout and exit. The mode shares the worker binary so
//! the app bundle keeps one native executable. Failures print one fixed
//! `diarize_failed stage=<stage>` line; audio, paths and turns are never logged.
use std::ffi::{c_char, c_void, CStr, CString};
use std::io::{Read, Write};
use std::fs;

use crate::decode_pcm16_mono_16khz;

extern "C" {
    fn ws_nemotron_diarize(
        root: *const c_char, preset: *const c_char, samples: *const f32, count: usize,
    ) -> *mut c_char;
    fn ws_nemotron_free(output: *mut c_char);
    fn ws_nemotron_stream_create(root: *const c_char, preset: *const c_char) -> *mut c_void;
    fn ws_nemotron_stream_append(handle: *mut c_void, samples: *const f32, count: usize) -> *mut c_char;
    fn ws_nemotron_stream_finish(handle: *mut c_void) -> *mut c_char;
    fn ws_nemotron_stream_destroy(handle: *mut c_void);
}

pub const DIARIZE_FLAG: &str = "--diarize-nemotron";
pub const STREAM_FLAG: &str = "--diarize-nemotron-stream";
/// Samples per append (one second); a chunk runs once enough audio is buffered.
const STREAM_BATCH_SAMPLES: usize = 16_000;
pub const PRESETS: [&str; 3] = ["offline", "fast128", "fast32"];

/// Run one diarization; returns stdout JSON or a fixed failure stage.
pub fn diarize(model_root: &str, preset: &str, wav_path: &str) -> Result<String, &'static str> {
    if !PRESETS.contains(&preset) {
        return Err("preset");
    }
    let bytes = fs::read(wav_path).map_err(|_| "audio_read")?;
    let samples = decode_pcm16_mono_16khz(&bytes).map_err(|_| "audio_format")?;
    drop(bytes);
    if samples.is_empty() {
        return Err("audio_empty");
    }
    let root = CString::new(model_root).map_err(|_| "model_path")?;
    let preset = CString::new(preset).map_err(|_| "preset")?;
    let output = unsafe {
        ws_nemotron_diarize(root.as_ptr(), preset.as_ptr(), samples.as_ptr(), samples.len())
    };
    if output.is_null() {
        return Err("native");
    }
    // Copy and validate before freeing; free on every outcome.
    let text = unsafe { CStr::from_ptr(output).to_str().map(str::to_owned) };
    unsafe { ws_nemotron_free(output) };
    let text = text.map_err(|_| "result")?;
    let parsed: serde_json::Value = serde_json::from_str(&text).map_err(|_| "result")?;
    if !parsed.get("turns").is_some_and(serde_json::Value::is_array) {
        return Err("result");
    }
    Ok(text)
}

/// Take an owned bridge JSON string, validate it has `turns`, and free it.
fn take_turns_json(output: *mut c_char) -> Result<String, &'static str> {
    if output.is_null() {
        return Err("native");
    }
    let text = unsafe { CStr::from_ptr(output).to_str().map(str::to_owned) };
    unsafe { ws_nemotron_free(output) };
    let text = text.map_err(|_| "result")?;
    let parsed: serde_json::Value = serde_json::from_str(&text).map_err(|_| "result")?;
    match parsed.get("turns").and_then(serde_json::Value::as_array) {
        Some(_) => Ok(text),
        None => Err("result"),
    }
}

fn has_turns(json: &str) -> bool {
    !json.contains("\"turns\":[]")
}

/// Live mode: little-endian PCM16 16 kHz mono on stdin until EOF.
///
/// Prints `{"ready":true}` once the model is loaded, then one
/// `{"turns":[[start,end,speaker],...]}` line whenever turns finish (absolute
/// seconds from the first sample, stable speaker labels), and at EOF flushes,
/// closes open turns and prints `{"done":true}`. The audio is not retained
/// beyond FluidAudio's chunk buffer. MEETING DATA - DO NOT LOG.
fn stream(model_root: &str, preset: &str) -> Result<(), &'static str> {
    if !PRESETS.contains(&preset) {
        return Err("preset");
    }
    let root = CString::new(model_root).map_err(|_| "model_path")?;
    let preset = CString::new(preset).map_err(|_| "preset")?;
    let handle = unsafe { ws_nemotron_stream_create(root.as_ptr(), preset.as_ptr()) };
    if handle.is_null() {
        return Err("model_load");
    }
    struct Owned(*mut c_void);
    impl Drop for Owned {
        fn drop(&mut self) { unsafe { ws_nemotron_stream_destroy(self.0) } }
    }
    let handle = Owned(handle);
    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    writeln!(out, "{{\"ready\":true}}").and_then(|_| out.flush()).map_err(|_| "output")?;
    let mut input = std::io::stdin().lock();
    let mut bytes = vec![0u8; STREAM_BATCH_SAMPLES * 2];
    let mut filled = 0usize;
    let mut samples: Vec<f32> = Vec::with_capacity(STREAM_BATCH_SAMPLES);
    loop {
        let read = input.read(&mut bytes[filled..]).map_err(|_| "input")?;
        filled += read;
        let eof = read == 0;
        let whole = filled - filled % 2;
        if whole == bytes.len() || (eof && whole > 0) {
            samples.clear();
            samples.extend(bytes[..whole].chunks_exact(2)
                .map(|pair| i16::from_le_bytes([pair[0], pair[1]]) as f32 / 32_768.0));
            let json = take_turns_json(unsafe {
                ws_nemotron_stream_append(handle.0, samples.as_ptr(), samples.len())
            })?;
            if has_turns(&json) {
                writeln!(out, "{json}").and_then(|_| out.flush()).map_err(|_| "output")?;
            }
            bytes.copy_within(whole..filled, 0);
            filled -= whole;
        }
        if eof {
            break;
        }
    }
    let json = take_turns_json(unsafe { ws_nemotron_stream_finish(handle.0) })?;
    if has_turns(&json) {
        writeln!(out, "{json}").map_err(|_| "output")?;
    }
    writeln!(out, "{{\"done\":true}}").and_then(|_| out.flush()).map_err(|_| "output")?;
    Ok(())
}

/// CLI entry for `--diarize-nemotron-stream`; returns the process exit code.
pub fn run_stream(arguments: &[String]) -> i32 {
    let [root, preset] = arguments else {
        eprintln!("diarize_failed stage=arguments");
        return 2;
    };
    match stream(root, preset) {
        Ok(()) => 0,
        Err(stage) => {
            eprintln!("diarize_failed stage={stage}");
            1
        }
    }
}

/// CLI entry for `--diarize-nemotron`; returns the process exit code.
pub fn run(arguments: &[String]) -> i32 {
    let [root, preset, wav] = arguments else {
        eprintln!("diarize_failed stage=arguments");
        return 2;
    };
    match diarize(root, preset, wav) {
        Ok(json) => {
            println!("{json}");
            0
        }
        Err(stage) => {
            eprintln!("diarize_failed stage={stage}");
            1
        }
    }
}
