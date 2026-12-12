"""Tests for the Windows WASAPI loopback reader.

The format conversion, resampler, stream-clock timeline and reopen logic are
pure and run everywhere with fakes. The COM glue is exercised only by the
manual hardware check in the meeting-notes plan.
"""
from __future__ import annotations

import numpy as np
import pytest

from whisperstream import windows_loopback_capture as lb
from whisperstream.windows_loopback_capture import (
    LoopbackEventKind,
    LoopbackInvalidatedError,
    LoopbackReader,
    LoopbackTimeline,
    LoopbackUnavailableError,
    MixFormat,
    Packet,
    StreamResampler,
    downmix_to_mono,
    parse_mix_format,
)

OUT = 16_000
NS = 1_000_000_000


# --------------------------------------------------------------------------- #
# Format parsing and conversion
# --------------------------------------------------------------------------- #


def test_parse_float_and_pcm_formats():
    assert parse_mix_format(
        tag=lb.WAVE_FORMAT_IEEE_FLOAT, channels=2, rate=48_000, bits=32, block_align=8
    ) == MixFormat(48_000, 2, "float32", 8)
    assert parse_mix_format(
        tag=lb.WAVE_FORMAT_PCM, channels=1, rate=44_100, bits=16, block_align=2
    ) == MixFormat(44_100, 1, "int16", 2)
    ext_float = parse_mix_format(
        tag=lb.WAVE_FORMAT_EXTENSIBLE, channels=2, rate=48_000, bits=32,
        block_align=8, subformat=lb.KSDATAFORMAT_SUBTYPE_IEEE_FLOAT,
    )
    assert ext_float.sample_format == "float32"
    ext_pcm24 = parse_mix_format(
        tag=lb.WAVE_FORMAT_EXTENSIBLE, channels=2, rate=96_000, bits=24,
        block_align=6, subformat=lb.KSDATAFORMAT_SUBTYPE_PCM,
    )
    assert ext_pcm24.sample_format == "int24"
    ext_pcm32 = parse_mix_format(
        tag=lb.WAVE_FORMAT_EXTENSIBLE, channels=8, rate=48_000, bits=32,
        block_align=32, subformat=lb.KSDATAFORMAT_SUBTYPE_PCM,
    )
    assert ext_pcm32.sample_format == "int32"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tag": 0x0055, "channels": 2, "rate": 48_000, "bits": 16, "block_align": 4},
        {"tag": lb.WAVE_FORMAT_PCM, "channels": 2, "rate": 48_000, "bits": 8, "block_align": 2},
        {"tag": lb.WAVE_FORMAT_EXTENSIBLE, "channels": 2, "rate": 48_000, "bits": 32,
         "block_align": 8, "subformat": "{00000092-0000-0010-8000-00AA00389B71}"},
        {"tag": lb.WAVE_FORMAT_IEEE_FLOAT, "channels": 0, "rate": 48_000, "bits": 32, "block_align": 0},
        {"tag": lb.WAVE_FORMAT_IEEE_FLOAT, "channels": 2, "rate": 0, "bits": 32, "block_align": 8},
    ],
)
def test_unsupported_formats_are_unavailable(kwargs):
    with pytest.raises(LoopbackUnavailableError):
        parse_mix_format(**kwargs)


def test_downmix_float32_stereo_averages_channels():
    frames = np.array([[0.5, -0.5], [0.25, 0.75]], dtype=np.float32)
    out = downmix_to_mono(frames.tobytes(), MixFormat(48_000, 2, "float32", 8))
    assert out.dtype == np.float32
    np.testing.assert_allclose(out, [0.0, 0.5])


def test_downmix_int16_scales_to_unit_range():
    frames = np.array([[16384, 16384], [-32768, -32768]], dtype=np.int16)
    out = downmix_to_mono(frames.tobytes(), MixFormat(48_000, 2, "int16", 4))
    np.testing.assert_allclose(out, [0.5, -1.0])


def test_downmix_packed_int24():
    values = [4_194_304, -8_388_608]  # 0.5 and -1.0 in 24-bit
    raw = b"".join(v.to_bytes(3, "little", signed=True) for v in values)
    out = downmix_to_mono(raw, MixFormat(48_000, 1, "int24", 3))
    np.testing.assert_allclose(out, [0.5, -1.0])


def test_downmix_int32():
    frames = np.array([1 << 30, -(1 << 31)], dtype=np.int32)
    out = downmix_to_mono(frames.tobytes(), MixFormat(48_000, 1, "int32", 4))
    np.testing.assert_allclose(out, [0.5, -1.0])


def test_downmix_ignores_partial_trailing_frame():
    raw = np.zeros(5, dtype=np.float32).tobytes()  # 2.5 stereo frames
    out = downmix_to_mono(raw, MixFormat(48_000, 2, "float32", 8))
    assert out.shape == (2,)


# --------------------------------------------------------------------------- #
# Resampler
# --------------------------------------------------------------------------- #


def _tone(rate: int, seconds: float, freq: float, amp: float = 0.05) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


@pytest.mark.parametrize("in_rate", [48_000, 44_100, 96_000, 22_050])
def test_resampler_length_tracks_duration(in_rate):
    r = StreamResampler(in_rate, OUT)
    x = _tone(in_rate, 2.0, 440)
    out = np.concatenate([r.process(x), r.flush()])
    assert abs(out.size - round(x.size * OUT / in_rate)) <= 1
    assert r.emitted == out.size


def test_resampler_preserves_in_band_tone():
    r = StreamResampler(48_000, OUT)
    x = _tone(48_000, 1.0, 440)
    out = np.concatenate([r.process(x), r.flush()])
    core = out[800:-800]
    assert abs(_rms(core) - 0.05 / np.sqrt(2)) < 0.002
    t = np.arange(out.size) / OUT
    expected = 0.05 * np.sin(2 * np.pi * 440 * t)
    assert np.max(np.abs(core - expected[800:-800])) < 0.002


def test_resampler_attenuates_above_nyquist():
    r = StreamResampler(48_000, OUT)
    x = _tone(48_000, 1.0, 12_000, amp=0.5)
    out = np.concatenate([r.process(x), r.flush()])
    assert _rms(out[800:-800]) < 0.5 / np.sqrt(2) * 10 ** (-30 / 20)


def test_resampler_streaming_matches_one_shot():
    x = _tone(44_100, 1.0, 1000)
    one = StreamResampler(44_100, OUT)
    whole = np.concatenate([one.process(x), one.flush()])
    many = StreamResampler(44_100, OUT)
    rng = np.random.default_rng(3)
    parts, i = [], 0
    while i < x.size:
        n = int(rng.integers(1, 900))
        parts.append(many.process(x[i : i + n]))
        i += n
    parts.append(many.flush())
    np.testing.assert_allclose(np.concatenate(parts), whole, atol=1e-6)


def test_resampler_same_rate_is_identity():
    r = StreamResampler(OUT, OUT)
    x = _tone(OUT, 0.5, 300)
    out = np.concatenate([r.process(x[:1000]), r.process(x[1000:]), r.flush()])
    np.testing.assert_array_equal(out, x)


# --------------------------------------------------------------------------- #
# Stream-clock timeline (gap filling)
# --------------------------------------------------------------------------- #


def _flat(pieces):
    return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)


def test_timeline_contiguous_packets_pass_through():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    a = np.ones(480, dtype=np.float32)
    out = _flat(tl.packet(a, position=0) + tl.packet(a, position=480))
    assert out.size == 960
    assert tl.written == 960


def test_timeline_fills_gap_from_stream_clock_not_packet_count():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    a = np.ones(480, dtype=np.float32)
    tl.packet(a, position=0)
    out = _flat(tl.packet(a, position=48_480))  # one second of silence elapsed
    assert out.size == 48_000 + 480
    assert np.all(out[:48_000] == 0)
    assert np.all(out[48_000:] == 1)
    assert tl.written == 48_960


def test_timeline_small_jitter_is_not_corrected():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    a = np.ones(480, dtype=np.float32)
    tl.packet(a, position=0)
    out = _flat(tl.packet(a, position=480 + 200))
    assert out.size == 480


def test_timeline_trims_overlap_after_idle_fill():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    fill = _flat(tl.idle(now_position=48_000))
    assert fill.size == 48_000 - 4800 and np.all(fill == 0)
    # A late packet whose capture time predates the filled frontier.
    a = np.ones(4800, dtype=np.float32)
    out = _flat(tl.packet(a, position=40_000))
    assert out.size == 4800 - (43_200 - 40_000)
    assert tl.written == 44_800


def test_timeline_packet_entirely_before_frontier_is_dropped():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    tl.idle(now_position=96_000)
    assert tl.packet(np.ones(480, dtype=np.float32), position=0) == []


def _stream(tl, *, delivered_rate, declared_rate, seconds, block=512):
    """Packets delivered at ``delivered_rate``, placed by a clock at ``declared_rate``."""
    for index in range(int(seconds * delivered_rate) // block):
        host_s = index * block / delivered_rate
        tl.packet(np.ones(block, dtype=np.float32), position=int(host_s * declared_rate))


def test_timeline_counts_fills_from_a_stream_slower_than_its_declared_rate():
    # A Mac tap that declared 48 kHz on a 44.1 kHz output: every 0.63 s the
    # stream falls 50 ms behind and gets a zero fill.
    tl = LoopbackTimeline(tolerance_frames=2400, idle_margin_frames=4800)
    _stream(tl, delivered_rate=44_100, declared_rate=48_000, seconds=5)
    assert tl.fills == 7 and tl.trims == 0
    honest = LoopbackTimeline(tolerance_frames=2205, idle_margin_frames=4410)
    _stream(honest, delivered_rate=44_100, declared_rate=44_100, seconds=5)
    assert honest.fills == 0 and honest.trims == 0


def test_timeline_counts_trims_but_not_idle_fills():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    tl.idle(now_position=48_000)
    tl.packet(np.ones(4800, dtype=np.float32), position=40_000)
    assert tl.fills == 0 and tl.trims == 1


def test_timeline_silent_flag_zeroes_data():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    out = _flat(tl.packet(np.ones(480, dtype=np.float32), position=0, silent=True))
    assert out.size == 480 and np.all(out == 0)


def test_timeline_idle_does_not_fill_within_margin():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    tl.packet(np.ones(48_000, dtype=np.float32), position=0)
    assert tl.idle(now_position=48_000 + 4000) == []
    assert _flat(tl.idle(now_position=48_000 + 6000)).size == 1200


def test_timeline_packet_without_position_appends():
    tl = LoopbackTimeline(tolerance_frames=480, idle_margin_frames=4800)
    tl.packet(np.ones(10, dtype=np.float32), position=None)
    tl.packet(np.ones(10, dtype=np.float32), position=None)
    assert tl.written == 20


# --------------------------------------------------------------------------- #
# Reader with fake clients
# --------------------------------------------------------------------------- #


class FakeClock:
    def __init__(self, start_ns: int = 10 * NS) -> None:
        self.now = start_ns

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * NS)


class FakeClient:
    def __init__(self, clock: FakeClock, rate: int = 48_000) -> None:
        self.clock = clock
        self.format = MixFormat(rate, 2, "float32", 8)
        self.pending: list[Packet] = []
        self.started = False
        self.closed = False
        self.fail_read: Exception | None = None

    @property
    def mix_format(self) -> MixFormat:
        return self.format

    def start(self) -> None:
        self.started = True

    def wait(self, timeout_ms: int) -> bool:
        return bool(self.pending)

    def read(self):
        if self.fail_read is not None:
            raise self.fail_read
        packets, self.pending = self.pending, []
        return packets

    def queue_tone(self, seconds: float, *, amp: float = 0.05, at_ns: int | None = None) -> None:
        rate = self.format.sample_rate
        mono = _tone(rate, seconds, 440, amp)
        stereo = np.repeat(mono[:, None], 2, axis=1)
        self.pending.append(
            Packet(stereo.tobytes(), mono.size, at_ns if at_ns is not None else self.clock.now, 0)
        )

    def close(self) -> None:
        self.closed = True


class FakeWatch:
    def __init__(self) -> None:
        self.changed = False
        self.closed = False

    def consume(self) -> bool:
        changed, self.changed = self.changed, False
        return changed

    def close(self) -> None:
        self.closed = True


class Sink:
    def __init__(self) -> None:
        self.blocks: list[np.ndarray] = []
        self.starts: list[int] = []
        self.events: list = []

    def audio(self, block: np.ndarray, start_sample: int) -> None:
        self.starts.append(start_sample)
        self.blocks.append(block)

    def event(self, ev) -> None:
        self.events.append(ev)

    @property
    def total(self) -> int:
        return sum(b.size for b in self.blocks)

    @property
    def audio_all(self) -> np.ndarray:
        return _flat(self.blocks)


def _reader(clock, factory, sink, watch=None):
    return LoopbackReader(
        on_audio=sink.audio,
        on_event=sink.event,
        client_factory=factory,
        device_watch_factory=(lambda: watch) if watch is not None else (lambda: FakeWatch()),
        clock_ns=clock,
        origin_ns=clock.now,
        idle_margin_s=0.2,
        retry_s=1.0,
    )


def _assert_contiguous(sink: Sink) -> None:
    pos = 0
    for start, block in zip(sink.starts, sink.blocks):
        assert start == pos
        pos += block.size


def test_reader_silence_produces_continuous_zero_timeline():
    clock = FakeClock()
    client = FakeClient(clock)
    sink = Sink()
    r = _reader(clock, lambda: client, sink)
    r.begin()
    for _ in range(20):
        clock.advance(0.1)
        r.step()
    r.end()
    _assert_contiguous(sink)
    assert abs(sink.total - 2 * OUT) <= 2
    assert np.all(sink.audio_all == 0)
    assert client.closed


def test_reader_places_tone_after_silence_on_the_clock():
    clock = FakeClock()
    client = FakeClient(clock)
    sink = Sink()
    r = _reader(clock, lambda: client, sink)
    r.begin()
    for _ in range(10):  # one second of silence, no packets
        clock.advance(0.1)
        r.step()
    client.queue_tone(0.5, at_ns=clock.now)
    clock.advance(0.5)
    r.step()
    clock.advance(0.1)
    r.step()
    r.end()
    out = sink.audio_all
    _assert_contiguous(sink)
    onset = int(np.argmax(np.abs(out) > 0.01))
    assert abs(onset - OUT) < 80  # tone starts one second in (within 5 ms)
    assert 0.045 < float(np.max(np.abs(out))) <= 0.051


def test_reader_reopens_on_default_device_change_with_discontinuity():
    clock = FakeClock()
    clients = [FakeClient(clock, 48_000), FakeClient(clock, 44_100)]
    made: list[FakeClient] = []

    def factory():
        c = clients[len(made)]
        made.append(c)
        return c

    watch = FakeWatch()
    sink = Sink()
    r = _reader(clock, factory, sink, watch)
    r.begin()
    clients[0].queue_tone(0.5)
    clock.advance(0.5)
    r.step()
    watch.changed = True
    clock.advance(0.3)
    r.step()
    assert clients[0].closed and len(made) == 2
    clients[1].queue_tone(0.5)
    clock.advance(0.5)
    r.step()
    clock.advance(0.2)
    r.step()
    r.end()
    _assert_contiguous(sink)
    kinds = [e.kind for e in sink.events]
    assert LoopbackEventKind.DISCONTINUITY in kinds
    disc = next(e for e in sink.events if e.kind is LoopbackEventKind.DISCONTINUITY)
    assert abs(disc.sample - int(0.8 * OUT)) < 400
    assert abs(sink.total - int(1.5 * OUT)) < 400
    assert clients[1].closed


def test_reader_reopens_after_invalidation():
    clock = FakeClock()
    clients = [FakeClient(clock), FakeClient(clock)]
    made: list[FakeClient] = []

    def factory():
        c = clients[len(made)]
        made.append(c)
        return c

    sink = Sink()
    r = _reader(clock, factory, sink)
    r.begin()
    clock.advance(0.2)
    r.step()
    clients[0].fail_read = LoopbackInvalidatedError("invalidated")
    clock.advance(0.2)
    r.step()
    assert len(made) == 2 and clients[0].closed
    clock.advance(0.5)
    r.step()
    r.end()
    _assert_contiguous(sink)
    assert any(e.kind is LoopbackEventKind.DISCONTINUITY for e in sink.events)


def test_reader_degrades_then_recovers_while_zero_filling():
    clock = FakeClock()
    good = FakeClient(clock)
    attempts = {"n": 0}

    def factory():
        attempts["n"] += 1
        if attempts["n"] == 1:
            return first
        if attempts["n"] in (2, 3):
            raise LoopbackUnavailableError("no endpoint")
        return good

    first = FakeClient(clock)
    sink = Sink()
    r = _reader(clock, factory, sink)
    r.begin()
    first.fail_read = LoopbackInvalidatedError("gone")
    clock.advance(0.1)
    r.step()  # invalidated, reopen fails
    assert any(e.kind is LoopbackEventKind.UNAVAILABLE for e in sink.events)
    for _ in range(25):
        clock.advance(0.1)
        r.step()
    assert any(e.kind is LoopbackEventKind.RECOVERED for e in sink.events)
    r.end()
    _assert_contiguous(sink)
    assert abs(sink.total - int(2.6 * OUT)) < 400
    assert attempts["n"] == 4


def test_reader_begin_raises_typed_error_when_unavailable():
    clock = FakeClock()
    sink = Sink()

    def factory():
        raise LoopbackUnavailableError("none")

    r = _reader(clock, factory, sink)
    with pytest.raises(LoopbackUnavailableError):
        r.begin()


def test_reader_end_closes_device_watch():
    clock = FakeClock()
    watch = FakeWatch()
    sink = Sink()
    r = _reader(clock, lambda: FakeClient(clock), sink, watch)
    r.begin()
    r.end()
    assert watch.closed


def test_unexpected_read_error_is_treated_as_invalidation():
    clock = FakeClock()
    clients = [FakeClient(clock), FakeClient(clock)]
    made: list[FakeClient] = []

    def factory():
        c = clients[len(made)]
        made.append(c)
        return c

    sink = Sink()
    r = _reader(clock, factory, sink)
    r.begin()
    clients[0].fail_read = OSError("boom")
    clock.advance(0.1)
    r.step()
    r.end()
    assert len(made) == 2


def test_availability_flag_matches_platform():
    import sys

    if sys.platform != "win32":
        assert lb.loopback_capture_available() is False
