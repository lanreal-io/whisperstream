// Original Whisperstream computer-audio capture for meetings.
//
// A Core Audio process tap (macOS 14.2+) on every process's output, mixed to
// mono, read through a private aggregate device. The helper streams raw
// float32 mono samples at the aggregate device's rate with their host time; the
// Python parent resamples to 16 kHz and places them on the meeting clock with
// the same timeline code as the Windows loopback reader.
//
// Apple references:
//   https://developer.apple.com/documentation/coreaudio/capturing-system-audio-with-core-audio-taps
//   https://developer.apple.com/documentation/coreaudio/catapdescription
//   https://developer.apple.com/documentation/coreaudio/audiohardwarecreateprocesstap(_:_:)
// The app's Info.plist carries NSAudioCaptureUsageDescription. macOS asks for
// "System Audio Recording" the first time capture starts; while access is
// denied the tap delivers silence rather than an error.
//
// Wire format on stdout, little-endian:
//   header: "WSA1", u32 version (1), f64 sample rate, u32 channels (1),
//           u64 host clock now (ns)
//   packet: u32 frames, u32 flags (bit 0: host time missing), u64 host time
//           of the first frame (ns), frames x f32 samples
// The header's rate is the aggregate device's nominal rate, which the IO proc
// delivers at: the output device clocks the aggregate, so a 44.1 kHz output
// delivers 44.1 kHz even though the tap's own format reports 48 kHz. If that
// rate changes, capture ends with stage=rate_changed so the parent reopens
// with a new header. Capture stops when stdin reaches EOF. Failures print one
// content-free line to stderr ("system_audio_failed stage=<stage>
// status=<OSStatus>") and exit 2.
//
// MEETING AUDIO - DO NOT LOG. Samples go only to the owned stdout pipe.

import Foundation
import CoreAudio
import AudioToolbox
import Darwin

private let wireMagic: [UInt8] = Array("WSA1".utf8)
private let wireVersion: UInt32 = 1
private let flagHostTimeMissing: UInt32 = 1

private struct TapFailure: Error {
    let stage: String
    let status: OSStatus
}

/// Writes whole buffers to stdout; a closed pipe ends capture.
private final class PipeWriter {
    private(set) var broken = false

    func write(_ bytes: UnsafeRawBufferPointer) {
        guard !broken, var base = bytes.baseAddress else { return }
        var remaining = bytes.count
        while remaining > 0 {
            let written = Darwin.write(STDOUT_FILENO, base, remaining)
            if written < 0 {
                if errno == EINTR { continue }
                broken = true
                return
            }
            remaining -= written
            base = base.advanced(by: written)
        }
    }

    func write(_ data: [UInt8]) {
        data.withUnsafeBytes { write($0) }
    }
}

private func appendLE<T: FixedWidthInteger>(_ value: T, to bytes: inout [UInt8]) {
    withUnsafeBytes(of: value.littleEndian) { bytes.append(contentsOf: $0) }
}

private func check(_ status: OSStatus, _ stage: String) throws {
    if status != noErr { throw TapFailure(stage: stage, status: status) }
}

private func defaultOutputDevice() throws -> AudioDeviceID {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultOutputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var device = AudioDeviceID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    try check(AudioObjectGetPropertyData(
        AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &device), "default_output")
    if device == kAudioObjectUnknown { throw TapFailure(stage: "default_output", status: -1) }
    return device
}

private func deviceUID(_ device: AudioDeviceID) throws -> String {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioDevicePropertyDeviceUID,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var uid: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    try check(AudioObjectGetPropertyData(device, &address, 0, nil, &size, &uid), "output_uid")
    // The property follows the Copy rule: the caller releases the string.
    guard let value = uid?.takeRetainedValue() else { throw TapFailure(stage: "output_uid", status: -1) }
    return value as String
}

private let nominalRateAddress = AudioObjectPropertyAddress(
    mSelector: kAudioDevicePropertyNominalSampleRate,
    mScope: kAudioObjectPropertyScopeGlobal,
    mElement: kAudioObjectPropertyElementMain)

private func nominalRate(_ device: AudioObjectID) throws -> Float64 {
    var address = nominalRateAddress
    var rate: Float64 = 0
    var size = UInt32(MemoryLayout<Float64>.size)
    try check(AudioObjectGetPropertyData(device, &address, 0, nil, &size, &rate), "aggregate_rate")
    guard rate >= 8_000, rate <= 384_000 else { throw TapFailure(stage: "aggregate_rate", status: -1) }
    return rate
}

private func tapFormat(_ tap: AudioObjectID) throws -> AudioStreamBasicDescription {
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioTapPropertyFormat,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var format = AudioStreamBasicDescription()
    var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
    try check(AudioObjectGetPropertyData(tap, &address, 0, nil, &size, &format), "tap_format")
    let isFloat = (format.mFormatFlags & kAudioFormatFlagIsFloat) != 0
    guard format.mFormatID == kAudioFormatLinearPCM, isFloat, format.mBitsPerChannel == 32,
          format.mSampleRate >= 8_000, format.mSampleRate <= 384_000 else {
        throw TapFailure(stage: "tap_format", status: -1)
    }
    return format
}

@available(macOS 14.2, *)
private final class SystemAudioTap {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private let queue = DispatchQueue(label: "io.lanreal.whisperstream.system-audio", qos: .userInitiated)
    private let writer = PipeWriter()
    private var scratch: [Float] = []
    private var packet: [UInt8] = []
    private var rate: Float64 = 0
    private var rateListener: AudioObjectPropertyListenerBlock?
    private let changeLock = NSLock()
    private var changed = false

    /// True once the aggregate's rate differs from the one in the header.
    var rateChanged: Bool {
        changeLock.lock(); defer { changeLock.unlock() }
        return changed
    }

    func start() throws {
        // Every process's output, mixed to mono, excluding nothing. The tap
        // only listens: muteBehavior stays unmuted so playback is unchanged.
        let description = CATapDescription(monoGlobalTapButExcludeProcesses: [])
        description.uuid = UUID()
        description.isPrivate = true
        description.muteBehavior = .unmuted
        description.name = "Whisperstream meeting audio"
        try check(AudioHardwareCreateProcessTap(description, &tapID), "create_tap")
        // Validates that the tap delivers float32; its rate is not the one the
        // IO proc runs at (see the header comment).
        _ = try tapFormat(tapID)

        // The aggregate device takes its clock from the current output device
        // and exposes the tap as its input stream.
        let outputUID = try deviceUID(try defaultOutputDevice())
        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "Whisperstream meeting audio",
            kAudioAggregateDeviceUIDKey: "io.lanreal.whisperstream.meeting-tap.\(UUID().uuidString)",
            kAudioAggregateDeviceMainSubDeviceKey: outputUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
            kAudioAggregateDeviceTapListKey: [[
                kAudioSubTapDriftCompensationKey: true,
                kAudioSubTapUIDKey: description.uuid.uuidString,
            ]],
        ]
        try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID), "create_aggregate")
        rate = try nominalRate(aggregateID)
        let listener: AudioObjectPropertyListenerBlock = { [weak self] _, _ in self?.checkRate() }
        var address = nominalRateAddress
        try check(AudioObjectAddPropertyListenerBlock(aggregateID, &address, queue, listener), "rate_listener")
        rateListener = listener
        // A change between the read above and registering the listener is
        // never notified; check once on the listener's queue.
        queue.sync { checkRate() }

        var header: [UInt8] = wireMagic
        appendLE(wireVersion, to: &header)
        appendLE(rate.bitPattern, to: &header)
        appendLE(UInt32(1), to: &header)

        try check(AudioDeviceCreateIOProcIDWithBlock(&procID, aggregateID, queue) {
            [weak self] _, inputData, inputTime, _, _ in
            self?.deliver(inputData, inputTime)
        }, "create_ioproc")

        // The header must precede every packet, so it is written before IO
        // starts. Its clock value lets the parent check that host time and its
        // own monotonic clock share a base.
        appendLE(AudioConvertHostTimeToNanos(AudioGetCurrentHostTime()), to: &header)
        writer.write(header)
        try check(AudioDeviceStart(aggregateID, procID), "start")
    }

    /// Runs on `queue`. Flags a rate change; delivery stops at once so no
    /// sample is sent under the wrong rate.
    private func checkRate() {
        guard let current = try? nominalRate(aggregateID), current != rate else { return }
        changeLock.lock(); changed = true; changeLock.unlock()
    }

    /// Runs on `queue`. Mixes every channel of every buffer to mono.
    private func deliver(_ inputData: UnsafePointer<AudioBufferList>, _ inputTime: UnsafePointer<AudioTimeStamp>) {
        guard !writer.broken, !rateChanged else { return }
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inputData))
        var frames = 0
        var channels = 0
        for buffer in buffers where buffer.mData != nil && buffer.mNumberChannels > 0 {
            let count = Int(buffer.mDataByteSize) / (MemoryLayout<Float>.size * Int(buffer.mNumberChannels))
            frames = frames == 0 ? count : min(frames, count)
            channels += Int(buffer.mNumberChannels)
        }
        guard frames > 0, channels > 0 else { return }
        if scratch.count < frames { scratch = [Float](repeating: 0, count: frames) }
        for index in 0..<frames { scratch[index] = 0 }
        for buffer in buffers where buffer.mData != nil && buffer.mNumberChannels > 0 {
            let stride = Int(buffer.mNumberChannels)
            let samples = buffer.mData!.assumingMemoryBound(to: Float.self)
            for frame in 0..<frames {
                var sum: Float = 0
                for channel in 0..<stride { sum += samples[frame * stride + channel] }
                scratch[frame] += sum
            }
        }
        let scale = 1 / Float(channels)

        let timestamp = inputTime.pointee
        let hostValid = timestamp.mFlags.contains(.hostTimeValid)
        packet.removeAll(keepingCapacity: true)
        appendLE(UInt32(frames), to: &packet)
        appendLE(hostValid ? 0 : flagHostTimeMissing, to: &packet)
        appendLE(hostValid ? AudioConvertHostTimeToNanos(timestamp.mHostTime) : 0, to: &packet)
        for index in 0..<frames { appendLE((scratch[index] * scale).bitPattern, to: &packet) }
        writer.write(packet)
    }

    func stop() {
        if aggregateID != kAudioObjectUnknown {
            if let rateListener {
                var address = nominalRateAddress
                _ = AudioObjectRemovePropertyListenerBlock(aggregateID, &address, queue, rateListener)
                self.rateListener = nil
            }
            if let procID {
                _ = AudioDeviceStop(aggregateID, procID)
                _ = AudioDeviceDestroyIOProcID(aggregateID, procID)
            }
            procID = nil
            _ = AudioHardwareDestroyAggregateDevice(aggregateID)
            aggregateID = AudioObjectID(kAudioObjectUnknown)
        }
        if tapID != kAudioObjectUnknown {
            _ = AudioHardwareDestroyProcessTap(tapID)
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
        queue.sync {}
    }
}

private func fail(_ stage: String, _ status: OSStatus) -> Int32 {
    FileHandle.standardError.write("system_audio_failed stage=\(stage) status=\(status)\n".data(using: .utf8)!)
    return 2
}

/// Runs capture until stdin reaches EOF. Returns the process exit code.
@_cdecl("ws_system_audio_capture_main")
public func wsSystemAudioCaptureMain() -> Int32 {
    guard #available(macOS 14.2, *) else { return fail("unsupported_os", -1) }
    signal(SIGPIPE, SIG_IGN)
    let tap = SystemAudioTap()
    do {
        try tap.start()
    } catch let failure as TapFailure {
        tap.stop()
        return fail(failure.stage, failure.status)
    } catch {
        tap.stop()
        return fail("unknown", -1)
    }
    // The parent closes stdin to stop capture; any read error also stops it.
    // A rate change ends capture too, checked between short polls.
    var byte: UInt8 = 0
    var input = pollfd(fd: STDIN_FILENO, events: Int16(POLLIN), revents: 0)
    while !tap.rateChanged {
        let ready = poll(&input, 1, 200)
        if ready < 0 && errno != EINTR { break }
        if ready <= 0 { continue }
        let count = read(STDIN_FILENO, &byte, 1)
        if count == 0 || (count < 0 && errno != EINTR) { break }
    }
    let rateChanged = tap.rateChanged
    tap.stop()
    return rateChanged ? fail("rate_changed", 0) : 0
}

/// 1 when this macOS can create process taps, else 0. Creates nothing.
@_cdecl("ws_system_audio_supported")
public func wsSystemAudioSupported() -> Int32 {
    if #available(macOS 14.2, *) { return 1 }
    return 0
}
