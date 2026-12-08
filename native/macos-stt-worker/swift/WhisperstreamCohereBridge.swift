// Original Whisperstream bridge for Cohere Transcribe 2 and 2 Nano.
// Loads exact downloaded CoreML files only; never FluidAudio download helpers.
import Foundation
import CoreML
import FluidAudio

private final class CohereHandle {
    let pipeline = CoherePipeline()
    var models: CoherePipeline.LoadedModels?

    // Rust serializes all operations. The semaphore keeps asynchronous Swift
    // model/inference work inside the synchronous, child-owned FFI lifetime.
    func load(root: URL, checkpoint: String) -> Bool {
        guard let model = CohereAsrConfig.Model(rawValue: checkpoint),
              model != .transcribeMarch2026 else { return false }
        let completed = DispatchSemaphore(value: 0)
        var loaded: CoherePipeline.LoadedModels?
        Task {
            defer { completed.signal() }
            do {
                // Encoder and decoder stay on the Neural Engine (FluidAudio's
                // default): on the GPU the encoder weights are materialised at
                // full precision and resident memory grows by gigabytes.
                loaded = try await CoherePipeline.loadModels(
                    encoderDir: root, decoderDir: root, vocabDir: root,
                    model: model, decoderVariant: .v3)
            } catch { /* Rust publishes only a fixed content-free error. */ }
        }
        completed.wait()
        models = loaded
        return loaded != nil
    }

    func transcribe(_ samples: [Float], language: String?, mode: String) -> UnsafeMutablePointer<CChar>? {
        // TRANSCRIPT DATA - DO NOT LOG.
        // Audio, token strings, native results and error details stay private
        // to this owned pipe; never print or log any of them.
        guard let models = models,
              let transcriptMode = CohereAsrConfig.TranscriptMode(rawValue: mode) else { return nil }
        var hint: CohereAsrConfig.Language?
        if let language {
            guard let parsed = CohereAsrConfig.Language(rawValue: language) else { return nil }
            hint = parsed
        }
        let pipeline = self.pipeline
        let completed = DispatchSemaphore(value: 0)
        var output: Data?
        Task {
            defer { completed.signal() }
            do {
                let result = try await pipeline.transcribeLong(
                    audio: samples, models: models, language: hint,
                    transcriptMode: transcriptMode)
                // No word timings: the 2.0 alignment heads are not exported.
                output = try JSONSerialization.data(withJSONObject: ["text": result.text])
            } catch { /* Transcript/audio/error content never reaches logs. */ }
        }
        completed.wait()
        guard let output = output, let encoded = String(data: output, encoding: .utf8) else { return nil }
        return strdup(encoded)
    }
}

@_cdecl("ws_cohere_create")
public func wsCohereCreate() -> UnsafeMutableRawPointer {
    Unmanaged.passRetained(CohereHandle()).toOpaque()
}

@_cdecl("ws_cohere_load")
public func wsCohereLoad(_ handle: UnsafeMutableRawPointer, _ root: UnsafePointer<CChar>,
                         _ checkpoint: UnsafePointer<CChar>) -> Int32 {
    let owner = Unmanaged<CohereHandle>.fromOpaque(handle).takeUnretainedValue()
    return owner.load(root: URL(fileURLWithPath: String(cString: root)),
                      checkpoint: String(cString: checkpoint)) ? 1 : 0
}

@_cdecl("ws_cohere_ready")
public func wsCohereReady(_ handle: UnsafeMutableRawPointer) -> Int32 {
    Unmanaged<CohereHandle>.fromOpaque(handle).takeUnretainedValue().models == nil ? 0 : 1
}

/// `language` may be null to let the model detect it; `mode` is "clean" or "verbatim".
@_cdecl("ws_cohere_transcribe")
public func wsCohereTranscribe(_ handle: UnsafeMutableRawPointer, _ samples: UnsafePointer<Float>, _ count: Int,
                               _ language: UnsafePointer<CChar>?, _ mode: UnsafePointer<CChar>) -> UnsafeMutablePointer<CChar>? {
    let owner = Unmanaged<CohereHandle>.fromOpaque(handle).takeUnretainedValue()
    return owner.transcribe(Array(UnsafeBufferPointer(start: samples, count: count)),
                            language: language.map { String(cString: $0) },
                            mode: String(cString: mode))
}

@_cdecl("ws_cohere_free")
public func wsCohereFree(_ output: UnsafeMutablePointer<CChar>?) { free(output) }

@_cdecl("ws_cohere_destroy")
public func wsCohereDestroy(_ handle: UnsafeMutableRawPointer) {
    Unmanaged<CohereHandle>.fromOpaque(handle).release()
}
