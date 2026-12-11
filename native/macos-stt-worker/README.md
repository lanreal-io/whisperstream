# macOS STT worker

This crate is the production-directed native home for Whisperstream's Apple
Silicon FluidAudio worker. With no arguments, the executable serves the frozen
`whisperstream-stt` protocol over stdin/stdout for the existing Python parent
supervisor. The Unit 01 fixture canary remains available through `--fixture` for
direct bridge checks.

The original Swift FFI in `swift/WhisperstreamAsrBridge.swift` depends directly
on Apache-2.0 FluidAudio untagged `main` (after `0.18.6`), revision
`21da845be254c736aa7f02e68e0b5e129f8deb6f` (pinned for 2.2.0 to load the
Cohere `x * x` re-exports, FluidAudio#1242), with only its `Diarizer` package
trait enabled (TTS and the prebuilt NeMo text-normalization library are not
linked; this needs Swift tools 6.2). `Package.resolved` freezes that revision. The former `fluidaudio-rs` dependency is removed; none of its wrapper
implementation is copied or linked. The compiled closure (FluidAudio, fastcluster and FunASR-derived code) was
reviewed for distribution; `license-audit.toml` records it and the notices are
in `THIRD_PARTY_LICENSES.txt`. Review it again when the pin or trait set changes.

The bridge loads exact cached CoreML models directly, without download or
recovery helpers. Every final decode creates a fresh `TdtDecoderState`. It
returns native token strings, sample-relative start times, and durations derived
from native end times in owned JSON. These are decoder-derived timing estimates;
upstream can infer endpoints from the next token or encoder frame. The Python
adapter pins the emission-delay correction to one frame. Rust explicitly frees each returned buffer
and destroys its retained Swift handle on unload/shutdown. Native confidence is
not treated as a log probability. Final metadata is independently validated by
the Python parent; malformed or absent alignment preserves all text.

The first `hello` fixes the backend for the process lifetime. The `parakeet`
backend accepts one `load` field:

```json
{"model_name":"parakeet-tdt-0.6b-v3"}
```

The `cohere2` backend (Cohere Transcribe 2 and Nano, `WhisperstreamCohereBridge.swift`)
accepts exactly these fields and warms the model with one silent decode:

```json
{"model_name":"cohere-transcribe-2-nano-int8","transcript_mode":"clean","forced_language":null}
```

It advertises `preview` (text metadata) and dynamic `language_hint`; `transcribe`
accepts `language_override`. Final `transcribe` replies carry word timings in
Parakeet's shape (`tokens`, `timestamps`, `durations`, one `▁word` token per
word) from FluidAudio's 2.0 alignment head, which runs on CPU and GPU; the
worker refuses to load a folder without the head and its tokenizer. `preview`
replies stay text-only.

`build.rs` adds an rpath to `/usr/lib/swift`: below a macOS 12 deployment
target Swift links its concurrency runtime through `@rpath`, and the binary
would otherwise abort at launch. Packaging and the commands below set
`MACOSX_DEPLOYMENT_TARGET=14.0`, which links it directly.

The model cache is selected only by the child process's isolated `HOME` and
`CFFIXED_USER_HOME`. For Parakeet, preview and language hints are absent
from the capability map and return an explicit `capability_unsupported` error if
sent.

Build and test only with isolated application state:

```sh
MACOSX_DEPLOYMENT_TARGET=14.0 cargo build --release --locked \
  --manifest-path native/macos-stt-worker/Cargo.toml
HOME=/tmp/whisperstream-macos-stt-loop/home \
CFFIXED_USER_HOME=/tmp/whisperstream-macos-stt-loop/home \
WHISPERSTREAM_DATA_DIR=/tmp/whisperstream-macos-stt-loop/data \
  uv run pytest tests/test_macos_stt_worker.py -v -rs
HOME=/tmp/whisperstream-macos-stt-loop/home \
CFFIXED_USER_HOME=/tmp/whisperstream-macos-stt-loop/home \
WHISPERSTREAM_DATA_DIR=/tmp/whisperstream-macos-stt-loop/data \
  uv run pytest tests/test_macos_stt_recovery.py -v -rs

# Retained direct canary
HOME=/tmp/whisperstream-macos-stt-loop/home \
CFFIXED_USER_HOME=/tmp/whisperstream-macos-stt-loop/home \
WHISPERSTREAM_DATA_DIR=/tmp/whisperstream-macos-stt-loop/data \
  native/macos-stt-worker/target/release/whisperstream-macos-stt-worker \
    --fixture tests/fixtures/synthetic/speech.wav \
    --expected tests/fixtures/synthetic/speech.txt \
    --runs 2
```

The tests drive the native executable through the shared Python protocol and
supervisor seams. They cover negotiation, validation, lifecycle, the committed
fixture, explicit capability absence, bounded ordinary errors, hard exits,
recovery, EOF, expected shutdown, and exact-PID cleanup. The canary and probe
emit content-free JSON measurements. They never print transcript or audio
content. The recovery suite also covers start/protocol/timeout/native failures,
one retry, matching suppression, pre-reply and post-reply delivery boundaries,
backend survival, bounded redacted diagnostics, and repeated process/pipe
cleanup. The canary and worker require the preselected model already present in
their isolated FluidAudio cache. They never acquire missing model assets. Before
the first compile, run `swift package resolve --package-path native/macos-stt-worker`.
Subsequent Cargo builds disable automatic resolution and use the committed pin.

## Meeting computer-audio capture

The same executable hosts meeting computer audio, so the app bundle keeps one
native helper. `--system-audio-capture` creates a private, listen-only mono
Core Audio process tap of every process's output (macOS 14.2+) through a
private aggregate device and streams float32 samples with host times to stdout
until stdin closes; `--system-audio-supported` prints whether this macOS can
create taps. The implementation is `swift/WhisperstreamSystemAudioTap.swift`
(Apple frameworks only) and `src/system_audio.rs`; the wire format and the
Python client live in `src/whisperstream/macos_system_audio.py`. macOS asks
for "System Audio Recording" the first time a tap starts, attributed to the
app that launched the helper; the app's Info.plist carries
`NSAudioCaptureUsageDescription`. The helper never logs audio; a failure
prints one fixed `system_audio_failed stage=<stage> status=<OSStatus>` line.

```sh
native/macos-stt-worker/target/release/whisperstream-macos-stt-worker --system-audio-supported
```

Mac hardware verification before a release covers the first compile, a helper
smoke test and in-app verification.

## Meeting speaker diarization

`--diarize-nemotron <model_root> <preset> <wav>` diarizes one 16 kHz mono PCM16
WAV with Nemotron 3 Diarization (FluidAudio's `Nemotron3Diarizer`) and prints
`{"turns": [[start, end, speaker], ...], "frames": n}`. `model_root` holds the
pinned `FluidInference/nemotron-3-diarization-coreml` files in their repository
layout (`learnable_sil_emb.bin` and `monolithic/v2/<bundle>.mlmodelc`); the
bridge (`swift/WhisperstreamDiarizeBridge.swift`) loads exactly those files and
never calls FluidAudio's download helpers. Presets: `offline` (the app's choice),
`fast128`, `fast32`. A failure prints one fixed `diarize_failed stage=<stage>`
line; audio, paths and turns are never logged. The Python adapter is
`src/whisperstream/meetings/diarizer_nemotron_mac.py`.

```sh
native/macos-stt-worker/target/release/whisperstream-macos-stt-worker \
  --diarize-nemotron <model_root> offline <meeting.wav>
```

`--diarize-nemotron-stream <model_root> <preset>` labels one meeting channel
live: little-endian PCM16 16 kHz mono on stdin; it prints `{"ready":true}` once
the model loads, a `{"turns":[...]}` line whenever turns finish (seconds from
the first sample, stable labels), and at stdin EOF flushes, closes open turns and
prints `{"done":true}`. FluidAudio's streaming path is frame-exact with the
whole-file run and the bridge cuts turns the same way, so the turns equal the
`--diarize-nemotron` output for the same audio. Only FluidAudio's chunk buffer
is held, so memory does not grow with the meeting.
