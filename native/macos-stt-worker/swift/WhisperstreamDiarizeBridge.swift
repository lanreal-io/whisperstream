// Original Whisperstream bridge for Nemotron 3 speaker diarization (meetings).
import CoreML
import Foundation
import FluidAudio

// Presets the app may request. Each maps to one monolithic CoreML bundle in the
// pinned `FluidInference/nemotron-3-diarization-coreml` layout.
private func nemotronPreset(_ name: String) -> Nemotron3Config? {
    switch name {
    case "offline": return .offline
    case "fast128": return .fast128
    case "fast32": return .fast32
    default: return nil
    }
}

/// Build a diarizer from the exact cached files under `root`
/// (`monolithic/v2/<bundle>.mlmodelc` and `learnable_sil_emb.bin`). Never calls
/// FluidAudio's download helpers.
private func makeDiarizer(root: URL, config: Nemotron3Config) throws -> Nemotron3Diarizer? {
    let silence = try Data(contentsOf: root.appendingPathComponent("learnable_sil_emb.bin"))
    guard silence.count == config.preEncoderDims * MemoryLayout<Float>.size else { return nil }
    let mlConfig = MLModelConfiguration()
    mlConfig.computeUnits = .all
    let bundle = root.appendingPathComponent(config.hubSubdirectory)
        .appendingPathComponent(config.modelFileName)
    let model = try MLModel(contentsOf: bundle, configuration: mlConfig)
    let models = try Nemotron3Models(
        config: config, model: model,
        silenceEmbedding: silence.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) })
    return Nemotron3Diarizer(config: config, models: models)
}

private func ownedJSON(_ object: [String: Any]) -> UnsafeMutablePointer<CChar>? {
    guard let data = try? JSONSerialization.data(withJSONObject: object),
        let encoded = String(data: data, encoding: .utf8)
    else { return nil }
    return strdup(encoded)
}

/// Diarize 16 kHz mono samples with the cached model under `root`.
///
/// Returns owned JSON `{"turns": [[start, end, speaker], ...], "frames": n}` or
/// nil on any failure. AUDIO AND TIMINGS ARE MEETING DATA - DO NOT LOG.
@_cdecl("ws_nemotron_diarize")
public func wsNemotronDiarize(
    _ rootPath: UnsafePointer<CChar>, _ presetName: UnsafePointer<CChar>,
    _ samples: UnsafePointer<Float>, _ count: Int
) -> UnsafeMutablePointer<CChar>? {
    guard let config = nemotronPreset(String(cString: presetName)) else { return nil }
    let root = URL(fileURLWithPath: String(cString: rootPath))
    let audio = Array(UnsafeBufferPointer(start: samples, count: count))
    do {
        guard let diarizer = try makeDiarizer(root: root, config: config) else { return nil }
        let (probabilities, frames) = try diarizer.processComplete(audio)
        let segments = Nemotron3Diarizer.segments(
            probabilities: probabilities, frameCount: frames, numSpeakers: config.numSpeakers)
        let turns: [[Any]] = segments.map {
            [Double($0.startSeconds), Double($0.endSeconds), $0.speakerIndex]
        }
        return ownedJSON(["turns": turns, "frames": frames])
    } catch {
        return nil  // Rust reports only a fixed stage name.
    }
}

// MARK: - Streaming (live meeting labels)

/// One channel's live diarization: audio in as it arrives, finished turns out.
///
/// Turns are cut exactly as `Nemotron3Diarizer.segments` cuts the whole-file
/// probabilities (activity above 0.5, at least 0.2 s, 10 ms frames), but
/// incrementally: a turn is emitted once it ends, and turns still open are
/// closed at `finish`. FluidAudio's streaming path is frame-exact with
/// `processComplete`, so the turns equal the after-meeting pass's turns.
private final class NemotronStream {
    let diarizer: Nemotron3Diarizer
    let numSpeakers: Int
    private var frame = 0
    private var openStart: [Int?]

    init(diarizer: Nemotron3Diarizer) {
        self.diarizer = diarizer
        self.numSpeakers = diarizer.config.numSpeakers
        self.openStart = Array(repeating: nil, count: diarizer.config.numSpeakers)
        diarizer.reset()
    }

    private func emit(_ start: Int, _ end: Int, _ speaker: Int, into turns: inout [[Any]]) {
        let frameSeconds: Float = 0.01
        guard Float(end - start) * frameSeconds >= 0.2 else { return }
        turns.append([Double(Float(start) * frameSeconds), Double(Float(end) * frameSeconds), speaker])
    }

    private func consume(_ chunks: [Nemotron3ChunkResult], into turns: inout [[Any]]) {
        for chunk in chunks {
            for local in 0..<chunk.frameCount {
                for speaker in 0..<numSpeakers {
                    let active = chunk.probabilities[local * numSpeakers + speaker] > 0.5
                    if active, openStart[speaker] == nil {
                        openStart[speaker] = frame
                    } else if !active, let start = openStart[speaker] {
                        emit(start, frame, speaker, into: &turns)
                        openStart[speaker] = nil
                    }
                }
                frame += 1
            }
        }
    }

    func append(_ samples: [Float]) throws -> [[Any]] {
        diarizer.appendAudio(samples)
        var turns: [[Any]] = []
        consume(try diarizer.processBufferedAudio(), into: &turns)
        return turns
    }

    func finish() throws -> [[Any]] {
        var turns: [[Any]] = []
        consume(try diarizer.finishStream(), into: &turns)
        for speaker in 0..<numSpeakers {
            if let start = openStart[speaker] {
                emit(start, frame, speaker, into: &turns)
                openStart[speaker] = nil
            }
        }
        return turns
    }
}

@_cdecl("ws_nemotron_stream_create")
public func wsNemotronStreamCreate(
    _ rootPath: UnsafePointer<CChar>, _ presetName: UnsafePointer<CChar>
) -> UnsafeMutableRawPointer? {
    guard let config = nemotronPreset(String(cString: presetName)) else { return nil }
    let root = URL(fileURLWithPath: String(cString: rootPath))
    guard let diarizer = try? makeDiarizer(root: root, config: config) else { return nil }
    return Unmanaged.passRetained(NemotronStream(diarizer: diarizer)).toOpaque()
}

/// Feed samples; returns owned JSON `{"turns": [...]}` of turns finished so far
/// (possibly empty) or nil on failure. MEETING DATA - DO NOT LOG.
@_cdecl("ws_nemotron_stream_append")
public func wsNemotronStreamAppend(
    _ handle: UnsafeMutableRawPointer, _ samples: UnsafePointer<Float>, _ count: Int
) -> UnsafeMutablePointer<CChar>? {
    let stream = Unmanaged<NemotronStream>.fromOpaque(handle).takeUnretainedValue()
    let audio = Array(UnsafeBufferPointer(start: samples, count: count))
    guard let turns = try? autoreleasepool(invoking: { try stream.append(audio) }) else { return nil }
    return ownedJSON(["turns": turns])
}

/// Flush the tail and close open turns; returns owned JSON or nil on failure.
@_cdecl("ws_nemotron_stream_finish")
public func wsNemotronStreamFinish(_ handle: UnsafeMutableRawPointer) -> UnsafeMutablePointer<CChar>? {
    let stream = Unmanaged<NemotronStream>.fromOpaque(handle).takeUnretainedValue()
    guard let turns = try? autoreleasepool(invoking: { try stream.finish() }) else { return nil }
    return ownedJSON(["turns": turns])
}

@_cdecl("ws_nemotron_stream_destroy")
public func wsNemotronStreamDestroy(_ handle: UnsafeMutableRawPointer) {
    Unmanaged<NemotronStream>.fromOpaque(handle).release()
}

@_cdecl("ws_nemotron_free")
public func wsNemotronFree(_ output: UnsafeMutablePointer<CChar>?) { free(output) }
