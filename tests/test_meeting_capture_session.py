"""Tests for meeting capture: sealed segments, the capture session and recovery.

Sources are fakes driven synchronously (``run_threads=False``) on a fake
clock, so alignment, windowing, degradation and crash recovery are
deterministic. Every test uses a temporary ``WHISPERSTREAM_DATA_DIR``.
"""
from __future__ import annotations

import sys

import numpy as np
import pytest

from whisperstream.meetings import capture_session as cs
from whisperstream.meetings.capture_session import (
    CommittedWindow,
    ComputerAudioStatus,
    MeetingCaptureSession,
    MicStatus,
    MicrophoneUnavailableError,
    SessionState,
    SourceEvent,
    SourceEventKind,
    StorageStatus,
    recover_interrupted_meetings,
)
from whisperstream.meetings.segment_writer import (
    MANIFEST_FILE,
    MeetingAudio,
    SegmentStorageError,
    SegmentWriter,
    decode_segment,
    dequantize,
    encode_segment,
    quantize,
    read_manifest,
    segment_file,
)

SR = 16_000
NS = 1_000_000_000


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    from whisperstream.transcript_store import TranscriptStore

    s = TranscriptStore()
    yield s
    s.close()


def _signal(n: int, seed: int, amp: float = 0.3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (amp * rng.uniform(-1, 1, n)).astype(np.float32)


def _q(x: np.ndarray) -> np.ndarray:
    return dequantize(quantize(x))


# --------------------------------------------------------------------------- #
# Store blob sealing
# --------------------------------------------------------------------------- #


def test_meeting_blob_is_bound_to_meeting_and_label(store):
    a = store.create_meeting()
    b = store.create_meeting()
    blob = store.seal_meeting_blob(a, "seg-000000", b"audio bytes")
    assert b"audio bytes" not in blob
    assert store.open_meeting_blob(a, "seg-000000", blob) == b"audio bytes"
    assert store.open_meeting_blob(a, "seg-000001", blob) is None
    assert store.open_meeting_blob(b, "seg-000000", blob) is None
    assert store.open_meeting_blob(a, "seg-000000", blob[:-1] + bytes([blob[-1] ^ 1])) is None
    with pytest.raises(ValueError):
        store.seal_meeting_blob(a, "../x", b"")


def test_meeting_blob_requires_key(store):
    from whisperstream.transcript_store import MeetingStoreUnavailableError

    mid = store.create_meeting()
    store.clear_data_key()
    with pytest.raises(MeetingStoreUnavailableError):
        store.seal_meeting_blob(mid, "manifest", b"x")


def test_meeting_ids_in_states(store):
    a = store.create_meeting()
    b = store.create_meeting()
    store.update_meeting(b, state="ready")
    assert store.meeting_ids_in_states(("recording",)) == [a]
    assert set(store.meeting_ids_in_states(["recording", "ready"])) == {a, b}
    with pytest.raises(ValueError):
        store.meeting_ids_in_states(("bogus",))


# --------------------------------------------------------------------------- #
# Segment format and writer
# --------------------------------------------------------------------------- #


def test_segment_roundtrip_and_malformed():
    data = quantize(np.stack([_signal(100, 1), _signal(100, 2)]))
    decoded = decode_segment(encode_segment(3, 300, data))
    assert decoded is not None
    assert (decoded.info.index, decoded.info.start, decoded.info.frames) == (3, 300, 100)
    np.testing.assert_array_equal(decoded.data, data)
    assert decode_segment(b"garbage") is None
    assert decode_segment(encode_segment(0, 0, data)[:-2]) is None


def _writer(store, segment_seconds=1.0, **kw):
    mid = store.create_meeting()
    w = SegmentWriter(store, mid, segment_seconds=segment_seconds, **kw)
    w.open()
    return mid, w


def test_writer_segments_read_back_across_boundaries(store):
    mid, w = _writer(store)
    mic, comp = _signal(int(2.5 * SR), 1), _signal(int(2.5 * SR), 2)
    for i in range(0, mic.size, 3000):
        w.append(quantize(np.stack([mic[i : i + 3000], comp[i : i + 3000]])))
    d = w.meeting_dir
    assert (d / segment_file(0)).exists() and (d / segment_file(1)).exists()
    assert not (d / segment_file(2)).exists()
    np.testing.assert_array_equal(w.read("mic", 10_000, 30_000), _q(mic[10_000:30_000]))
    np.testing.assert_array_equal(w.read("computer", 0, mic.size), _q(comp))
    assert w.buffered_frames <= SR  # only the open segment stays in memory
    manifest = w.finalize()
    assert manifest.complete and manifest.frames == mic.size
    assert [s.frames for s in manifest.segments] == [SR, SR, SR // 2]
    audio = MeetingAudio(store, mid)
    assert audio.duration_s == pytest.approx(2.5)
    np.testing.assert_array_equal(audio.read("mic", 0, mic.size), _q(mic))
    joined = np.concatenate([s.data for s in audio.iter_segments()], axis=1)
    np.testing.assert_array_equal(dequantize(joined[1]), _q(comp))


def test_writer_files_are_encrypted_at_rest(store):
    mid, w = _writer(store)
    w.append(quantize(np.stack([np.full(SR, 0.5, np.float32), np.zeros(SR, np.float32)])))
    w.finalize()
    for path in w.meeting_dir.iterdir():
        raw = path.read_bytes()
        assert b"WSMSEG1" not in raw and b'"frames"' not in raw


def test_writer_checkpoint_persists_open_segment(store):
    mid, w = _writer(store)
    w.append(quantize(np.stack([_signal(8000, 1), _signal(8000, 2)])))
    assert not (w.meeting_dir / segment_file(0)).exists()
    assert w.checkpoint()
    manifest = read_manifest(store, mid)
    assert manifest is not None and manifest.frames == 8000 and not manifest.complete


def test_writer_holds_segments_while_locked_then_flushes(store):
    key = store._data_key
    mid, w = _writer(store, max_pending_segments=3)
    store.clear_data_key()
    w.append(quantize(np.stack([_signal(2 * SR, 1), _signal(2 * SR, 2)])))
    assert w.pending_segments == 2
    assert not w.checkpoint()
    np.testing.assert_array_equal(w.read("mic", 0, 2 * SR), _q(_signal(2 * SR, 1)))
    store.set_data_key(key)
    w.append(quantize(np.zeros((2, 10), np.int16)))
    assert w.pending_segments == 0
    assert (w.meeting_dir / segment_file(1)).exists()


def test_writer_pending_bound_raises(store):
    mid, w = _writer(store, max_pending_segments=2)
    store.clear_data_key()
    with pytest.raises(SegmentStorageError):
        w.append(quantize(np.zeros((2, 3 * SR), np.float32)))


# --------------------------------------------------------------------------- #
# Session with fake sources
# --------------------------------------------------------------------------- #


class FakeClock:
    def __init__(self) -> None:
        self.now = 100 * NS

    def __call__(self) -> int:
        return self.now


class FakeSource:
    def __init__(self, *, fail_start: Exception | None = None) -> None:
        self.fail_start = fail_start
        self.on_audio = None
        self.on_event = None
        self.origin = None
        self.stopped = False
        self.position = 0

    def start(self, *, origin_ns, on_audio, on_event):
        if self.fail_start is not None:
            raise self.fail_start
        self.origin, self.on_audio, self.on_event = origin_ns, on_audio, on_event

    def push(self, block: np.ndarray, at_sample: int | None = None) -> None:
        self.on_audio(block, at_sample)
        self.position = (at_sample if at_sample is not None else self.position) + block.size

    def stop(self) -> None:
        self.stopped = True


class Harness:
    def __init__(self, store, *, computer=True, mic_fail=None, comp_fail=None, **kw):
        self.clock = FakeClock()
        self.mic = FakeSource(fail_start=mic_fail)
        self.comp = FakeSource(fail_start=comp_fail) if computer else None
        self.windows: list[CommittedWindow] = []
        self.statuses = []
        self.session = MeetingCaptureSession(
            store,
            mic_source=self.mic,
            computer_source=self.comp,
            window_sink=self.windows.append,
            status_sink=self.statuses.append,
            clock_ns=self.clock,
            run_threads=False,
            **kw,
        )

    def feed(self, mic: np.ndarray, comp: np.ndarray | None, block: int = 4000) -> None:
        for i in range(0, mic.size, block):
            self.mic.push(mic[i : i + block])
            if comp is not None and self.comp is not None:
                self.comp.push(comp[i : i + block])
            self.clock.now += block * NS // SR
            self.session.pump()
        self.session.drain_windows()


def _windows(h: Harness, channel: str):
    return [(w.start_sample, w.end_sample, w.final) for w in h.windows if w.channel == channel]


def test_session_records_both_channels_and_commits_windows(store):
    h = Harness(store, segment_seconds=60)
    mid = h.session.start(title="Weekly")
    assert store.get_meeting(mid)["state"] == "recording"
    n = 50 * SR
    mic, comp = _signal(n, 1), _signal(n, 2, amp=0.05)
    h.feed(mic, comp)
    # Windows commit while recording: 20 s windows, 2 s overlap (shared chunking).
    assert _windows(h, "mic") == [(0, 20 * SR, False), (18 * SR, 38 * SR, False)]
    result = h.session.stop()
    assert _windows(h, "mic")[-1] == (36 * SR, 50 * SR, True)
    assert _windows(h, "computer") == _windows(h, "mic")
    for w in h.windows:
        src = mic if w.channel == "mic" else comp
        np.testing.assert_array_equal(w.audio, _q(src[w.start_sample : w.end_sample]))
        assert w.start == w.start_sample / SR
    assert result.frames == n and result.duration_ms == 50_000
    assert result.computer is ComputerAudioStatus.ACTIVE and result.mic is MicStatus.ACTIVE
    row = store.get_meeting(mid)
    assert row["duration_ms"] == 50_000 and row["audio_path"] == f"meetings/{mid}"
    assert row["state"] == "recording"  # the controller moves it on
    audio = MeetingAudio(store, mid)
    assert audio.manifest.complete and audio.frames == n
    np.testing.assert_array_equal(audio.read("computer", 0, n), _q(comp))
    assert h.statuses[-1].state is SessionState.STOPPED
    assert h.mic.stopped and h.comp.stopped


def test_tail_window_not_emitted_when_last_window_reaches_end(store):
    h = Harness(store)
    h.session.start()
    h.feed(_signal(38 * SR, 1), _signal(38 * SR, 2))
    h.session.stop()
    h.session.drain_windows()
    assert _windows(h, "mic") == [(0, 20 * SR, False), (18 * SR, 38 * SR, False)]


def test_short_meeting_gets_one_final_window(store):
    h = Harness(store)
    h.session.start()
    h.feed(_signal(3 * SR, 1), _signal(3 * SR, 2))
    h.session.stop()
    assert _windows(h, "mic") == [(0, 3 * SR, True)]


def test_sources_are_aligned_on_the_session_clock(store):
    h = Harness(store)
    h.session.start()
    # Computer audio starts half a second late; the mic is on time.
    h.mic.push(_signal(SR, 1), at_sample=0)
    h.comp.push(np.ones(SR // 2, np.float32) * 0.25, at_sample=SR // 2)
    h.session.pump()
    h.session.stop()
    audio = MeetingAudio(store, h.session.meeting_id)
    comp = audio.read("computer", 0, SR)
    assert np.all(comp[: SR // 2] == 0) and np.all(comp[SR // 2 :] == pytest.approx(0.25, abs=1e-4))


def test_computer_audio_unavailable_degrades_to_mic_only(store):
    from whisperstream.windows_loopback_capture import LoopbackUnavailableError

    h = Harness(store, comp_fail=LoopbackUnavailableError("none"))
    h.session.start()
    assert h.session.status.computer is ComputerAudioStatus.UNAVAILABLE
    mic = _signal(25 * SR, 1)
    h.feed(mic, None)
    result = h.session.stop()
    assert result.computer is ComputerAudioStatus.UNAVAILABLE
    audio = MeetingAudio(store, result.meeting_id)
    assert audio.manifest.computer_status == "unavailable"
    assert not np.any(audio.read("computer", 0, audio.frames))
    np.testing.assert_array_equal(audio.read("mic", 0, mic.size), _q(mic))
    assert all(w.silent for w in h.windows if w.channel == "computer")
    assert not any(w.silent for w in h.windows if w.channel == "mic")


def test_computer_interruption_and_discontinuity_are_recorded(store):
    h = Harness(store)
    h.session.start()
    h.feed(_signal(2 * SR, 1), _signal(2 * SR, 2))
    h.comp.on_event(SourceEvent(SourceEventKind.DISCONTINUITY, 2 * SR))
    h.comp.on_event(SourceEvent(SourceEventKind.INTERRUPTED, 2 * SR))
    assert h.session.status.computer is ComputerAudioStatus.INTERRUPTED
    h.comp.on_event(SourceEvent(SourceEventKind.RECOVERED, 2 * SR))
    h.feed(_signal(SR, 3), _signal(SR, 4))
    result = h.session.stop()
    assert result.discontinuities == ({"channel": "computer", "sample": 2 * SR},)
    manifest = read_manifest(store, result.meeting_id)
    assert manifest.discontinuities == [{"channel": "computer", "sample": 2 * SR}]
    kinds = [s.computer for s in h.statuses]
    assert ComputerAudioStatus.INTERRUPTED in kinds and kinds[-1] is ComputerAudioStatus.ACTIVE


def test_computer_source_failure_mid_meeting_keeps_mic(store):
    h = Harness(store)
    h.session.start()
    h.feed(_signal(SR, 1), _signal(SR, 2))
    h.comp.on_event(SourceEvent(SourceEventKind.FAILED))
    h.feed(_signal(2 * SR, 3), None)
    result = h.session.stop()
    assert result.frames == 3 * SR
    assert result.computer is ComputerAudioStatus.UNAVAILABLE


def test_stalled_channel_is_dropped_so_memory_stays_bounded(store):
    h = Harness(store, max_lag_seconds=2.0)
    h.session.start()
    h.feed(_signal(5 * SR, 1), None)  # computer never delivers
    assert h.session.status.computer is ComputerAudioStatus.UNAVAILABLE
    assert h.session.status.frames >= 4 * SR


def test_microphone_failure_fails_start_and_removes_meeting(store, tmp_path):
    h = Harness(store, mic_fail=OSError("no device"))
    with pytest.raises(MicrophoneUnavailableError):
        h.session.start()
    with store._lock:
        assert store._conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0] == 0
    assert not any((tmp_path / "meetings").glob("*/" + MANIFEST_FILE))


def test_history_locked_fails_start(store):
    from whisperstream.transcript_store import MeetingStoreUnavailableError

    store.clear_data_key()
    h = Harness(store)
    with pytest.raises(MeetingStoreUnavailableError):
        h.session.start()


def test_storage_locked_too_long_fails_session(store):
    h = Harness(store, segment_seconds=1, max_pending_segments=2)
    h.session.start()
    store.clear_data_key()
    h.feed(_signal(4 * SR, 1), _signal(4 * SR, 2))
    assert h.session.status.state is SessionState.FAILED
    assert h.session.status.storage is StorageStatus.UNAVAILABLE


def test_orphan_sweep_keeps_recording_meeting_directory(store):
    h = Harness(store, segment_seconds=1)
    mid = h.session.start()
    h.feed(_signal(2 * SR, 1), _signal(2 * SR, 2))
    store.sweep_orphans()
    assert (store.meeting_dir(mid) / segment_file(0)).exists()
    h.session.stop()


# --------------------------------------------------------------------------- #
# Crash recovery
# --------------------------------------------------------------------------- #


def test_recovery_rebuilds_recording_after_simulated_crash(store, tmp_path):
    from whisperstream.transcript_store import TranscriptStore

    h = Harness(store, segment_seconds=1, checkpoint_seconds=0.5)
    mid = h.session.start()
    mic, comp = _signal(int(2.75 * SR), 1), _signal(int(2.75 * SR), 2)
    h.feed(mic, comp, block=2000)
    checkpointed = read_manifest(store, mid).frames
    assert checkpointed >= int(2.5 * SR)
    # Crash: no stop(); the process dies and a new store opens the data dir.
    store.close()
    fresh = TranscriptStore()
    try:
        results = recover_interrupted_meetings(fresh)
        assert [r.meeting_id for r in results] == [mid]
        r = results[0]
        assert r.state == "recovering" and r.frames == checkpointed and r.segments == 3
        row = fresh.get_meeting(mid)
        assert row["state"] == "recovering"
        assert row["duration_ms"] == checkpointed * 1000 // SR
        assert row["audio_path"] == f"meetings/{mid}"
        audio = MeetingAudio(fresh, mid)
        assert audio.manifest.recovered and audio.manifest.complete
        np.testing.assert_array_equal(audio.read("mic", 0, checkpointed), _q(mic[:checkpointed]))
        np.testing.assert_array_equal(audio.read("computer", 0, checkpointed), _q(comp[:checkpointed]))
        # Idempotent: nothing left in recording state.
        assert recover_interrupted_meetings(fresh) == []
    finally:
        fresh.close()


def test_recovery_skips_excluded_and_other_states_and_fails_empty(store):
    active = store.create_meeting()
    empty = store.create_meeting()
    done = store.create_meeting()
    store.update_meeting(done, state="ready")
    results = recover_interrupted_meetings(store, exclude=(active,))
    assert [(r.meeting_id, r.state) for r in results] == [(empty, "failed")]
    assert store.get_meeting(active)["state"] == "recording"
    assert store.get_meeting(done)["state"] == "ready"


def test_recovery_skips_unreadable_segment(store):
    h = Harness(store, segment_seconds=1, checkpoint_seconds=0.5)
    mid = h.session.start()
    h.feed(_signal(3 * SR, 1), _signal(3 * SR, 2))
    path = store.meeting_dir(mid) / segment_file(1)
    path.write_bytes(path.read_bytes()[:-1] + b"x")
    (r,) = recover_interrupted_meetings(store)
    assert r.segments == 2 and r.frames == 3 * SR
    audio = MeetingAudio(store, mid)
    assert not np.any(audio.read("mic", SR, 2 * SR))


# --------------------------------------------------------------------------- #
# Platform capability
# --------------------------------------------------------------------------- #


def test_capability_unavailable_off_windows_and_mac(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    cap = cs.meeting_capture_capability()
    assert not cap.available and not cap.computer_audio and cap.reason == "unsupported_platform"
    with pytest.raises(cs.MeetingCaptureUnavailableError):
        cs.windows_capture_sources()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows capability")
def test_capability_available_on_windows():
    cap = cs.meeting_capture_capability()
    assert cap.available and cap.reason is None


def test_capture_status_is_logged_only_when_it_changes(store, caplog):
    import logging

    h = Harness(store)
    with caplog.at_level(logging.INFO, logger=cs.logger.name):
        h.session.start()
        h.feed(_signal(5 * SR, 1), _signal(5 * SR, 2))  # 20 pumps, no change
        h.session.stop()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("meeting capture status ")]
    # Start (computer becomes active), then the stop transition; never per pump.
    assert len(lines) == len(set(lines)) <= 3
    assert any("state=stopped" in line for line in lines)


# --------------------------------------------------------------------------- #
# Windows microphone placement (MME gives no capture time)
# --------------------------------------------------------------------------- #

BLOCK = 416  # MME's default block at 16 kHz


def _arrivals(timeline, arrivals, size=BLOCK):
    return [timeline.place(size, a) for a in arrivals]


def test_mic_arrival_timeline_ignores_late_callback_jitter():
    tl = cs.MicArrivalTimeline()
    # Block k ends at (k + 1) * BLOCK; every few callbacks arrive up to 40 ms late.
    jitter = [0, 0, 640, 0, 300, 0, 0, 640] * 10
    out = _arrivals(tl, [(k + 1) * BLOCK + j for k, j in enumerate(jitter)])
    assert out[0] == 0 and all(at is None for at in out[1:])
    assert tl.reanchors == 0


def test_mic_arrival_timeline_follows_a_slow_device_clock():
    tl = cs.MicArrivalTimeline()
    # The device delivers 1% fewer samples than the session clock advances
    # (exaggerated drift), with late-arrival jitter on top.
    placed, received = [], 0
    for k in range(400):
        arrival = int((k + 1) * BLOCK * 1.01) + (640 if k % 5 == 2 else 0)
        at = tl.place(BLOCK, arrival)
        if at is not None:
            received = at
        placed.append(received)
        received += BLOCK
        # The placed timeline never falls more than tolerance plus about two windows'
        # worth of drift (160 samples each here) behind the true capture position.
        true_start = int(k * BLOCK * 1.01)
        assert true_start - placed[-1] <= cs.MIC_REANCHOR_TOLERANCE_SAMPLES + 2 * 200
    assert tl.reanchors >= 3


def test_mic_arrival_timeline_reanchors_early_arrivals_at_once():
    tl = cs.MicArrivalTimeline()
    # The first block arrived 50 ms late, so the anchor sits late; the next
    # on-time block cannot be jitter and pulls the timeline back immediately.
    assert tl.place(BLOCK, BLOCK + 800) == 800
    assert tl.place(BLOCK, 2 * BLOCK) == BLOCK
    assert tl.reanchors == 1


class _FakeMmeStream:
    def __init__(self, callback, finished_callback):
        self.callback = callback
        self.finished_callback = finished_callback
        self.samplerate = SR
        self.stopped = self.closed = False

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def close(self, ignore_errors=False):
        self.closed = True


class _FakeMmeSd:
    def __init__(self):
        self.streams = []

    def InputStream(self, *, samplerate, channels, dtype, device, callback, finished_callback):  # noqa: N802
        stream = _FakeMmeStream(callback, finished_callback)
        self.streams.append(stream)
        return stream


class _Overflow:
    input_overflow = True


def test_windows_mic_places_blocks_by_arrival_and_logs_counts(caplog):
    caplog.set_level("INFO")
    clock = {"ns": 0}
    sd = _FakeMmeSd()
    source = cs.WindowsMicSource(clock_ns=lambda: clock["ns"], sd_module=sd)
    audio = []
    source.start(origin_ns=0, on_audio=lambda b, at: audio.append((b.size, at)), on_event=lambda e: None)
    stream = sd.streams[-1]

    def deliver(end_sample, status=None):
        clock["ns"] = end_sample * NS // SR
        stream.callback(np.zeros((BLOCK, 1), dtype=np.float32), BLOCK, None, status)

    deliver(SR + BLOCK)              # first block anchored where it was captured
    deliver(SR + 2 * BLOCK)          # contiguous
    # An overflow lost 100 ms; once a second of blocks confirms it, the
    # timeline moves later instead of placing the rest 100 ms early.
    deliver(SR + 3 * BLOCK + 1600, _Overflow())
    for k in range(4, 50):
        deliver(SR + k * BLOCK + 1600)
    assert audio[0] == (BLOCK, SR) and audio[1] == (BLOCK, None)
    moved = [at for _, at in audio[2:] if at is not None]
    assert len(moved) == 1 and (moved[0] - SR - 1600) % BLOCK == 0
    source.stop()
    assert "meeting microphone timing overflows=1 reanchors=1" in caplog.text


# --------------------------------------------------------------------------- #
# Mid-meeting microphone switch
# --------------------------------------------------------------------------- #


class StartingSource(FakeSource):
    """Delivers a block while ``start`` is still running (a real stream can)."""

    def __init__(self, block: np.ndarray, at_sample: int) -> None:
        super().__init__()
        self.block, self.at = block, at_sample

    def start(self, *, origin_ns, on_audio, on_event):
        super().start(origin_ns=origin_ns, on_audio=on_audio, on_event=on_event)
        on_audio(self.block, self.at)


def test_switch_mic_continues_on_the_same_clock_with_a_zero_filled_gap(store):
    h = Harness(store, computer=False)
    mid = h.session.start()
    first = _signal(2 * SR, 1)
    h.mic.push(first, at_sample=0)
    h.session.pump()
    new = FakeSource()
    h.session.switch_mic(new)
    assert h.mic.stopped and new.origin == h.mic.origin
    # The old stream's late blocks are dropped; the new one starts 0.25 s later.
    h.mic.push(np.ones(SR, np.float32))
    second = _signal(SR, 3)
    new.push(second, at_sample=2 * SR + SR // 4)
    h.session.pump()
    result = h.session.stop()
    audio = MeetingAudio(store, mid)
    stored = audio.read("mic", 0, audio.frames)
    np.testing.assert_array_equal(stored[: 2 * SR], _q(first))
    assert not stored[2 * SR : 2 * SR + SR // 4].any()
    np.testing.assert_array_equal(stored[2 * SR + SR // 4 : 3 * SR + SR // 4], _q(second))
    assert result.mic is MicStatus.ACTIVE and h.session.mic_switches == 1
    assert {"channel": "mic", "sample": 2 * SR, "reason": "device_change"} in result.discontinuities
    assert audio.manifest.discontinuities == list(result.discontinuities)


def test_switch_mic_overlap_keeps_the_old_audio_and_takes_early_blocks(store):
    h = Harness(store, computer=False)
    mid = h.session.start()
    first = _signal(2 * SR, 1)
    h.mic.push(first, at_sample=0)
    # The new stream's first block (from start, before it takes over) begins
    # 0.1 s before the old stream's last sample: the overlap is trimmed.
    early = _signal(SR, 4)
    h.session.switch_mic(StartingSource(early, 2 * SR - SR // 10))
    h.session.pump()
    h.session.stop()
    audio = MeetingAudio(store, mid)
    stored = audio.read("mic", 0, audio.frames)
    np.testing.assert_array_equal(stored[: 2 * SR], _q(first))
    np.testing.assert_array_equal(stored[2 * SR : 2 * SR + SR - SR // 10], _q(early[SR // 10 :]))


class StartingBlocksSource(FakeSource):
    """Delivers several blocks while ``start`` runs; only the first is placed."""

    def __init__(self, block: np.ndarray, at_sample: int, size: int) -> None:
        super().__init__()
        self.block, self.at, self.size = block, at_sample, size

    def start(self, *, origin_ns, on_audio, on_event):
        super().start(origin_ns=origin_ns, on_audio=on_audio, on_event=on_event)
        for i in range(0, self.block.size, self.size):
            on_audio(self.block[i : i + self.size], self.at if i == 0 else None)


def test_switch_mic_overlap_longer_than_a_block_still_lands_on_time(store):
    h = Harness(store, computer=False)
    mid = h.session.start()
    first = _signal(2 * SR, 1)
    h.mic.push(first, at_sample=0)
    # 20 ms blocks whose first starts 300 ms before the old stream's end: the
    # whole overlap is trimmed, not just the first block, so the new mic is
    # not left 280 ms late.
    early = _signal(SR, 4)
    overlap = 3 * SR // 10
    h.session.switch_mic(StartingBlocksSource(early, 2 * SR - overlap, SR // 50))
    h.session.pump()
    h.session.stop()
    audio = MeetingAudio(store, mid)
    stored = audio.read("mic", 0, audio.frames)
    np.testing.assert_array_equal(stored[: 2 * SR], _q(first))
    np.testing.assert_array_equal(stored[2 * SR : 3 * SR - overlap], _q(early[overlap:]))


def _track_follows(placements: list[tuple[int, int | None]]) -> tuple[int, int]:
    """Feed ``(size, at_sample)`` blocks; return (track position, source position)."""
    track = cs._ChannelTrack()
    source = 0
    for size, at in placements:
        track.ingest(np.ones(size, np.float32), at)
        source = (source if at is None else at) + size
    return track.received, source


def test_track_follows_a_late_first_block_pulled_back_by_the_arrival_timeline():
    tl = cs.MicArrivalTimeline()
    arrivals = [BLOCK + 800] + [(k + 1) * BLOCK for k in range(1, 10)]
    track, source = _track_follows([(BLOCK, tl.place(BLOCK, a)) for a in arrivals])
    assert tl.reanchors == 1 and track == source == 10 * BLOCK


@pytest.mark.parametrize("step", [400, 960, 4800])
def test_track_follows_a_forward_then_back_reanchor(step):
    # A single late block re-anchors forward, the next on-time one back.
    track, source = _track_follows(
        [(320, 0), (320, 320 + step), (320, 640)] + [(320, None)] * (step // 320 + 3)
    )
    assert track == source


def test_failed_switch_keeps_the_old_microphone(store):
    h = Harness(store, computer=False)
    mid = h.session.start()
    h.mic.push(_signal(SR, 1), at_sample=0)
    with pytest.raises(cs.MicrophoneSwitchError):
        h.session.switch_mic(FakeSource(fail_start=OSError("device busy")))
    assert not h.mic.stopped and h.session.mic_switches == 0
    h.mic.push(_signal(SR, 2))
    h.session.pump()
    result = h.session.stop()
    assert result.mic is MicStatus.ACTIVE and result.discontinuities == ()
    audio = MeetingAudio(store, mid)
    np.testing.assert_array_equal(audio.read("mic", SR, 2 * SR), _q(_signal(SR, 2)))


def test_switch_recovers_a_failed_microphone(store):
    h = Harness(store, computer=False)
    h.session.start()
    h.mic.push(_signal(SR, 1), at_sample=0)
    h.mic.on_event(cs.SourceEvent(cs.SourceEventKind.FAILED))
    assert h.session.status.mic is MicStatus.FAILED
    new = FakeSource()
    h.session.switch_mic(new)
    assert h.session.status.mic is MicStatus.ACTIVE
    # The replaced stream's events no longer count.
    h.mic.on_event(cs.SourceEvent(cs.SourceEventKind.FAILED))
    assert h.session.status.mic is MicStatus.ACTIVE
    h.session.stop()


def test_switch_mic_refused_after_stop(store):
    h = Harness(store, computer=False)
    h.session.start()
    h.session.stop()
    with pytest.raises(RuntimeError):
        h.session.switch_mic(FakeSource())


def test_windows_switch_mic_does_not_fall_back_to_the_default(monkeypatch):
    from whisperstream.capture_contract import CaptureSelection

    monkeypatch.setattr(cs, "_resolve_meeting_mic", lambda selection: None)
    source = cs.windows_meeting_mic(CaptureSelection(legacy_name="USB Mic"))
    with pytest.raises(RuntimeError):
        source.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    # Choosing the system default opens it.
    sd = _FakeMmeSd()
    default = cs.WindowsMicSource(CaptureSelection(), sd_module=sd, fallback_to_default=False)
    default.start(origin_ns=0, on_audio=lambda *a: None, on_event=lambda e: None)
    assert len(sd.streams) == 1
