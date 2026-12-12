use std::{fs, path::PathBuf};

const REVISION: &str = "21da845be254c736aa7f02e68e0b5e129f8deb6f";
fn root() -> PathBuf { PathBuf::from(env!("CARGO_MANIFEST_DIR")) }

#[test]
fn dependency_uses_exact_direct_swift_revision() {
    let manifest = fs::read_to_string(root().join("Cargo.toml")).unwrap();
    let lock = fs::read_to_string(root().join("Cargo.lock")).unwrap();
    assert!(!manifest.contains("fluidaudio-rs"));
    assert!(!lock.contains("fluidaudio-rs"));
    let swift = fs::read_to_string(root().join("Package.swift")).unwrap();
    assert!(swift.contains("https://github.com/FluidInference/FluidAudio.git"));
    assert!(swift.contains(REVISION));
    assert!(!swift.contains("branch:"));
    let resolved = fs::read_to_string(root().join("Package.resolved")).unwrap();
    assert!(resolved.contains(REVISION));
}

#[test]
fn license_audit_retains_separate_shipping_review() {
    let policy = fs::read_to_string(root().join("license-audit.toml")).unwrap();
    assert!(policy.contains("REVIEWED_NOTICES_IN_THIRD_PARTY_LICENSES"));
    let notices = fs::read_to_string(root().join("../../THIRD_PARTY_LICENSES.txt")).unwrap();
    for library in ["Library : FluidAudio", "Library : fastcluster", "Library : FunASR-derived code"] {
        assert!(notices.contains(library), "{library} notice missing");
    }
    assert!(policy.contains("tracked_license_text = true"));
    assert!(policy.contains(REVISION));
    let lock = fs::read_to_string(root().join("swift-dependency.lock.json")).unwrap();
    assert!(lock.contains(REVISION));
}

#[test]
fn owned_bridge_loads_cached_models_and_owns_json_lifetime() {
    let swift = fs::read_to_string(root().join("swift/WhisperstreamAsrBridge.swift")).unwrap();
    assert!(swift.contains("MLModel(contentsOf:"));
    assert!(!swift.contains("downloadAndLoad("));
    assert!(!swift.contains("loadWithAutoRecovery("));
    assert!(swift.contains("var state = try TdtDecoderState()"));
    assert!(swift.contains("result.tokenTimings"));
    assert!(swift.contains("ws_asr_free"));
    let rust = fs::read_to_string(root().join("src/bridge.rs")).unwrap();
    assert!(rust.contains("ws_asr_free(output)"));
}

#[test]
fn cohere_bridge_loads_cached_models_and_owns_json_lifetime() {
    let swift = fs::read_to_string(root().join("swift/WhisperstreamCohereBridge.swift")).unwrap();
    assert!(swift.contains("CoherePipeline.loadModels("));
    assert!(!swift.contains("downloadAndLoad("));
    assert!(!swift.contains("DownloadUtils"));
    assert!(swift.contains("ws_cohere_free"));
    // Only the `x * x` re-exports (FluidAudio#1242): the fp16 `pow` encoder
    // and v3 decoder decode garbage on some Neural Engines.
    assert!(swift.contains("decoderVariant: .v4"));
    assert!(!swift.contains("decoderVariant: .v3"));
    // Windows parity: the duration-scaled cap and the repetition guard.
    assert!(swift.contains("maxNewTokens: Self.tokenBudget(sampleCount: samples.count)"));
    assert!(swift.contains("result.cappedWindows > 0"));
    assert!(swift.contains("Self.loopCut(result.tokenIds, capped: result.cappedWindows > 0)"));
    let worker = fs::read_to_string(root().join("src/worker.rs")).unwrap();
    assert!(worker.contains("\"cohere_encoder_v3.mlmodelc/model.mil\""));
    assert!(worker.contains("\"cohere_decoder_cache_external_v4.mlmodelc/model.mil\""));
    assert!(!worker.contains("\"cohere_encoder.mlmodelc/"));
    let rust = fs::read_to_string(root().join("src/bridge.rs")).unwrap();
    assert!(rust.contains("ws_cohere_free(output)"));
    let policy = fs::read_to_string(root().join("license-audit.toml")).unwrap();
    assert!(policy.contains("swift/WhisperstreamCohereBridge.swift"));
}

#[test]
fn diarize_bridge_loads_cached_models_and_owns_json_lifetime() {
    let swift = fs::read_to_string(root().join("swift/WhisperstreamDiarizeBridge.swift")).unwrap();
    assert!(swift.contains("MLModel(contentsOf:"));
    assert!(!swift.contains("loadFromHuggingFace("));
    assert!(!swift.contains("ModelHub"));
    assert!(swift.contains("ws_nemotron_free"));
    let manifest = fs::read_to_string(root().join("Package.swift")).unwrap();
    assert!(manifest.contains("traits: [\"Diarizer\"]"));
    let rust = fs::read_to_string(root().join("src/diarize.rs")).unwrap();
    assert!(rust.contains("ws_nemotron_free(output)"));
    for symbol in ["ws_nemotron_stream_create", "ws_nemotron_stream_append",
                   "ws_nemotron_stream_finish", "ws_nemotron_stream_destroy"] {
        assert!(swift.contains(symbol) && rust.contains(symbol), "{symbol} missing");
    }
    assert!(rust.contains("ws_nemotron_stream_destroy(self.0)"));
}
