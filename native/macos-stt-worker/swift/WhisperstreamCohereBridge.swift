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
                // The `x * x` re-exports only (FluidAudio#1242): an explicit
                // v4 never falls back to the v3 decoder, and FluidAudio picks
                // cohere_encoder_v3, which the worker requires. Word
                // timestamps load the FP32 alignment head on CPU and GPU (off
                // the Neural Engine) from cohere_alignment_head.mlmodelc and
                // alignment_tokenizer.json, which the worker also requires.
                loaded = try await CoherePipeline.loadModels(
                    encoderDir: root, decoderDir: root, vocabDir: root,
                    model: model, decoderVariant: .v4, wordTimestamps: true,
                    alignmentComputeUnits: .cpuAndGPU)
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
                var result = try await pipeline.transcribeLong(
                    audio: samples, models: models, language: hint,
                    transcriptMode: transcriptMode,
                    maxNewTokens: Self.tokenBudget(sampleCount: samples.count))
                // A decode that ran out of budget without the end token has
                // looped. Decoding is greedy, so decoding again with the
                // budget cut to one copy of the repeated tail yields exactly
                // the kept prefix, with FluidAudio's own text and word times.
                // If that second decode fails, the first result still stands.
                if result.cappedWindows > 0, samples.count <= Self.singleWindowSamples,
                   let keep = Self.collapseLoop(result.tokenIds),
                   let collapsed = try? await pipeline.transcribeLong(
                       audio: samples, models: models, language: hint,
                       transcriptMode: transcriptMode, maxNewTokens: keep) {
                    result = collapsed
                }
                var body: [String: Any] = ["text": result.text]
                if let timed = Self.wordTokens(text: result.text, timings: result.wordTimings,
                                               duration: Double(samples.count) / 16_000) {
                    body["tokens"] = timed.tokens
                    body["timestamps"] = timed.starts
                    body["durations"] = timed.durations
                }
                output = try JSONSerialization.data(withJSONObject: body)
            } catch { /* Transcript/audio/error content never reaches logs. */ }
        }
        completed.wait()
        guard let output = output, let encoded = String(data: output, encoding: .utf8) else { return nil }
        return strdup(encoded)
    }
}

extension CohereHandle {
    // Windows parity: the same token cap and loop rule as `cohere2_onnx.py`
    // (`token_budget`, `collapse_loop`). FluidAudio clamps the budget to its
    // decoder cache (251 outputs for the 2.0 prompt).
    static let maxNewTokensCeiling = 448
    static let tokensPerSecond = 12
    static let tokenFloor = 32
    static let repeatMaxPattern = 12
    static let loopMinRepeats = 20
    /// Audio FluidAudio decodes as one window; the app sends at most 20 s.
    static let singleWindowSamples = 35 * 16_000

    /// The decode cap for `sampleCount` samples of 16 kHz audio.
    static func tokenBudget(sampleCount: Int) -> Int {
        let seconds = max(0.0, Double(sampleCount) / 16_000)
        return min(maxNewTokensCeiling, tokenFloor + Int((seconds * Double(tokensPerSecond)).rounded(.up)))
    }

    /// The length to keep when `tokens` ends in a 1 to 12 token pattern
    /// repeated at least 20 times in a row (one copy stays); nil otherwise.
    /// Only applied to decodes that hit the budget without the end token.
    /// The budget can stop the last copy partway, so the run is measured back
    /// from the end one token at a time and the kept copy starts where it starts.
    static func collapseLoop(_ tokens: [Int]) -> Int? {
        let n = tokens.count
        for size in 1...repeatMaxPattern {
            if n < size * loopMinRepeats { break }
            var start = n - size
            while start > 0, tokens[start - 1] == tokens[start - 1 + size] { start -= 1 }
            if (n - start) / size >= loopMinRepeats { return start + size }
        }
        return nil
    }

    /// One `▁word` token per whitespace word of `text`, timed by FluidAudio's
    /// aligned words, in the sherpa token shape Parakeet already sends. The
    /// aligner skips words with no CTC labels (punctuation alone); those get a
    /// zero-length time at the previous word's end so the tokens still rejoin
    /// to exactly `text`. Any other mismatch (a no-space script, a stitched
    /// long-form cut) returns nil and the parent spaces words evenly.
    static func wordTokens(text: String, timings: [WordTiming]?, duration: Double)
        -> (tokens: [String], starts: [Double], durations: [Double])? {
        // TRANSCRIPT DATA - DO NOT LOG.
        guard let timings, !timings.isEmpty else { return nil }
        let words = text.split(whereSeparator: { $0.isWhitespace }).map(String.init)
        var tokens: [String] = []
        var starts: [Double] = []
        var durations: [Double] = []
        var next = 0
        var cursor = 0.0
        for word in words {
            if next < timings.count, timings[next].word == word {
                let timing = timings[next]
                next += 1
                let start = max(cursor, timing.startTime)
                let end = min(max(start, timing.endTime), duration)
                guard start.isFinite, end.isFinite, start < duration else { return nil }
                tokens.append("\u{2581}" + word)
                starts.append(start)
                durations.append(end - start)
                cursor = start
            } else {
                // Only label-free words may go untimed.
                guard word.unicodeScalars.allSatisfy({ !CharacterSet.alphanumerics.contains($0) }),
                      cursor < duration else { return nil }
                let at = starts.last.map { start in min(start + durations.last!, duration) } ?? cursor
                tokens.append("\u{2581}" + word)
                starts.append(max(cursor, min(at, duration - 0.001)))
                durations.append(0)
                cursor = starts.last!
            }
        }
        return next == timings.count && !tokens.isEmpty ? (tokens, starts, durations) : nil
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
