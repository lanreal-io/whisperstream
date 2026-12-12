"""Tests for meeting echo cancellation: frame plumbing, the hybrid gate and routes.

The AEC3 engine is replaced by a fake "perfect canceller" (output = mic minus
reference, delayed by the real engine's 128-sample latency), so the gate's
alignment, decisions, spans and replay are deterministic. One optional test
exercises the real livekit engine when it is installed.
"""
from __future__ import annotations

import numpy as np
import pytest

from tests._speech_fixture import requires_speech_fixture, speech_audio
from tests.test_meeting_capture_session import SR, Harness, _q, store  # noqa: F401 - fixture
from whisperstream.meetings import echo_cancel as ec
from whisperstream.meetings.capture_session import EchoCancelState, SourceEvent, SourceEventKind
from whisperstream.meetings.echo_cancel import (
    FRAME_SAMPLES,
    EchoGate,
    EchoMask,
    EchoParams,
    OutputRoute,
    replay_mask,
    route_needs_aec,
)
from whisperstream.meetings.segment_writer import MeetingAudio, read_manifest
from whisperstream.windows_loopback_capture import (
    LoopbackEventKind,
    output_route_from_endpoint,
)

F = FRAME_SAMPLES
# Frames the engine output trails its input: AEC3 latency plus the mic lead.
ENGINE_LAG_FRAMES = -(-(ec.AEC3_LATENCY_SAMPLES + ec.DEFAULT_PARAMS.engine_mic_delay_samples) // F)


class FakeCanceller:
    """Removes the reference exactly; output lags input by ``latency`` samples.

    The gate feeds the mic ``engine_mic_delay_samples`` late, so the fake
    delays the reference by the same amount, as AEC3's delay estimator would.
    """

    def __init__(
        self,
        latency: int = ec.AEC3_LATENCY_SAMPLES,
        fail_after: int | None = None,
        ref_delay: int = ec.DEFAULT_PARAMS.engine_mic_delay_samples,
    ) -> None:
        self._delay = np.zeros(latency, dtype=np.int32)
        self._ref = np.zeros(ref_delay, dtype=np.int32)
        self.frames = 0
        self.fail_after = fail_after

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        if self.fail_after is not None and self.frames >= self.fail_after:
            raise RuntimeError("engine failed")
        self.frames += 1
        refs = np.concatenate([self._ref, reference.astype(np.int32)])
        reference, self._ref = refs[:F], refs[F:]
        stream = np.concatenate([self._delay, mic.astype(np.int32) - reference])
        out, self._delay = stream[:F], stream[F:]
        return np.clip(out, -32768, 32767).astype(np.int16)


class Factory:
    def __init__(self, cls: type[FakeCanceller] | None = None, **kw) -> None:
        self.cls = cls or FakeCanceller
        self.kw = kw
        self.engines: list[FakeCanceller] = []

    def __call__(self) -> FakeCanceller:
        engine = self.cls(**self.kw)
        self.engines.append(engine)
        return engine


def _scene(seconds: float = 3.0, near_frames: tuple[int, int] = (100, 150), seed: int = 0):
    """Reference playing throughout; mic = echo (== reference) + local burst + noise."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    ref = (0.1 * rng.uniform(-1, 1, n)).astype(np.float32)
    near = np.zeros(n, np.float32)
    lo, hi = near_frames
    near[lo * F : hi * F] = (0.1 * rng.uniform(-1, 1, (hi - lo) * F)).astype(np.float32)
    noise = (0.001 * rng.uniform(-1, 1, n)).astype(np.float32)
    mic = _q(ref + near + noise)
    return mic, _q(ref)


def _run(mic, ref, *, block: int = 4000, params: EchoParams = ec.DEFAULT_PARAMS, factory=None):
    gate = EchoGate(factory or Factory(), params=params)
    for i in range(0, mic.size, block):
        gate.push(mic[i : i + block], ref[i : i + block])
    gate.finish()
    return gate


# --------------------------------------------------------------------------- #
# Frame plumbing and the decision rule
# --------------------------------------------------------------------------- #


def test_echo_frames_are_masked_and_local_speech_is_kept():
    mic, ref = _scene()
    gate = _run(mic, ref)
    flags = gate.mask.flags()
    assert flags.size == mic.size // F
    protect = ec.DEFAULT_PARAMS.protect_frames
    assert not flags[100 - protect : 150 + protect].any()  # local talker and its edges
    assert flags[5 : 100 - protect].all() and flags[150 + protect : -1].all()  # echo only


def test_latency_is_compensated_to_the_frame():
    mic, ref = _scene()
    gate = _run(mic, ref, params=EchoParams(protect_frames=0))
    flags = gate.mask.flags()
    assert not flags[100:150].any()
    assert flags[99] and flags[150]  # neighbours of the burst are pure echo


def test_wrong_latency_would_misalign_decisions():
    mic, ref = _scene()
    gate = EchoGate(Factory(), params=EchoParams(protect_frames=0), latency_samples=0)
    gate.push(mic, ref)
    gate.finish()
    flags = gate.mask.flags()
    assert not flags[150]  # the delayed output carries the burst into the frame after


def _tone(n: int, hz: float, amplitude: float = 0.1) -> np.ndarray:
    return (amplitude * np.sin(2 * np.pi * hz * np.arange(n) / SR)).astype(np.float32)


def test_surviving_band_counts_tell_broadband_from_narrowband():
    rng = np.random.default_rng(1)
    n = 20 * F
    noise = rng.uniform(-0.1, 0.1, n)
    silence = np.zeros(n)
    assert (ec.surviving_band_counts(noise, noise) == len(ec.BAND_EDGES_HZ) - 1).all()
    assert (ec.surviving_band_counts(_tone(n, 1000.0), _tone(n, 1000.0)) <= 2).all()
    assert (ec.surviving_band_counts(noise, 0.01 * noise) == 0).all()  # 40 dB removed everywhere
    assert (ec.surviving_band_counts(silence, silence) == 0).all()  # silence never survives


def test_narrowband_residual_alone_is_masked_like_echo():
    # What AEC3 leaves on laptop speakers: echo surviving in one band while the
    # reference plays, with no broadband (speech-like) survival nearby.
    mic, ref = _scene(near_frames=(0, 0))
    mic = _q(mic + np.concatenate([np.zeros(100 * F), _tone(50 * F, 1000.0), np.zeros(mic.size - 150 * F)]))
    flags = _run(mic, ref).mask.flags()
    assert flags[100:150].all()
    old = _run(mic, ref, params=EchoParams(broad_bands=0, confirm_frames=0)).mask.flags()
    assert not old[100:150].any()  # the previous rule kept it, with its protection


def test_short_broadband_burst_is_residual_echo_not_speech():
    # Leftover echo on monitor speakers came back in broadband bursts of
    # 20-50 ms; each used to protect 300+ ms of echo around it.
    mic, ref = _scene(near_frames=(120, 123))
    flags = _run(mic, ref).mask.flags()
    assert flags[100:145].all()
    old = _run(mic, ref, params=EchoParams(confirm_min_run=1)).mask.flags()
    assert not old[120 - ec.DEFAULT_PARAMS.protect_frames : 123].any()


def test_a_syllable_long_broadband_survival_is_kept():
    run = ec.DEFAULT_PARAMS.confirm_min_run
    mic, ref = _scene(near_frames=(120, 120 + run))
    flags = _run(mic, ref).mask.flags()
    assert not flags[120 : 120 + run].any()


def _decide_streaming(features, have_steps, params=ec.DEFAULT_PARAMS):
    """Run the gate's incremental decision over precomputed features."""
    gate = EchoGate(Factory(), params=params, active=False)
    pos, n = 0, features.mic_db.size
    for have in [*have_steps, n]:
        gate._mic_db += list(features.mic_db[pos:have])
        gate._can_db += list(features.cancelled_db[pos:have])
        gate._ref_db += list(features.ref_db[pos:have])
        gate._act += list(features.active[pos:have])
        gate._bands += list(features.bands[pos:have])
        pos = have
        gate._decide(final=have == n)
    return gate.mask.flags()


def test_decisions_wait_for_the_whole_surviving_run():
    # A narrowband survivor confirmed only by a speech onset 30 frames later:
    # deciding before that onset's run is long enough must not differ from
    # deciding with the whole meeting at hand.
    n, k = 200, 100
    mic, can = np.full(n, -30.0), np.full(n, -60.0)
    can[k + 8] = -40.0
    can[k + 38 : k + 46] = -32.0
    bands = np.zeros(n, dtype=np.int16)
    bands[k + 38 : k + 46] = 5
    features = ec.FrameFeatures(mic, can, np.full(n, -30.0), np.ones(n, dtype=bool), bands)
    batch = ec.decide_echo(features)
    for have in range(k + 30, k + 60):
        np.testing.assert_array_equal(_decide_streaming(features, [have]), batch)


def test_narrowband_survival_next_to_local_speech_stays_protected():
    # A local word (broadband) followed by a voiced tail that survives in few
    # bands: the tail is within the confirmation window, so it is kept.
    mic, ref = _scene(near_frames=(100, 130))
    mic = _q(mic + np.concatenate([np.zeros(130 * F), _tone(20 * F, 500.0), np.zeros(mic.size - 150 * F)]))
    flags = _run(mic, ref).mask.flags()
    protect = ec.DEFAULT_PARAMS.protect_frames
    assert not flags[100 - protect : 150 + protect].any()
    assert flags[150 + protect + ec.DEFAULT_PARAMS.confirm_frames : -1].all()


def test_streaming_matches_one_shot_for_any_block_size():
    mic, ref = _scene(seed=3)
    one = _run(mic, ref, block=mic.size).mask.flags()
    for block in (1, 159, 777, 4000):
        np.testing.assert_array_equal(_run(mic, ref, block=block).mask.flags(), one)


def test_decisions_wait_for_lookahead_and_finish_decides_all():
    mic, ref = _scene()
    gate = EchoGate(Factory())
    gate.push(mic[: 2 * SR + 37], ref[: 2 * SR + 37])
    pushed_frames = (2 * SR + 37) // F
    lag = ec.DEFAULT_PARAMS.lookahead_frames + ENGINE_LAG_FRAMES
    assert gate.decided == (pushed_frames - lag) * F
    assert gate.mask.frames * F == gate.decided
    gate.finish()
    assert gate.mask.frames == pushed_frames + 1  # the partial frame counts, never echo
    assert not gate.mask.flags()[-1]


def test_inactive_spans_skip_the_engine_and_never_mask():
    mic, ref = _scene()
    factory = Factory()
    gate = EchoGate(factory)
    gate.push(mic[:SR], ref[:SR])
    gate.set_active(False)  # headphones from here
    gate.push(mic[SR : 2 * SR + 50], ref[SR : 2 * SR + 50])
    gate.set_active(True)
    gate.push(mic[2 * SR + 50 :], ref[2 * SR + 50 :])
    gate.finish()
    # Changes apply from the next unprocessed frame (here the buffered partial
    # frame at 2 s); each span gets a fresh engine.
    assert gate.spans == [[0, SR], [2 * SR, mic.size // F * F]]
    assert len(factory.engines) == 2
    flags = gate.mask.flags()
    assert not flags[SR // F : 2 * SR // F].any()
    assert flags[(2 * SR) // F + 10 : -1].any()


def test_engine_unavailable_disables_masking():
    mic, ref = _scene()
    gate = EchoGate(lambda: None)
    gate.push(mic, ref)
    gate.finish()
    assert gate.unavailable and not gate.ran and gate.spans == []
    assert not gate.mask.flags().any()


def test_engine_failure_stops_cancellation_without_raising():
    mic, ref = _scene()
    gate = _run(mic, ref, factory=Factory(fail_after=50))
    assert gate.failed and gate.spans == [[0, 50 * F]]
    flags = gate.mask.flags()
    assert flags.size == mic.size // F
    assert not flags[50:].any()


def test_replay_over_stored_channels_reproduces_the_live_mask():
    mic, ref = _scene(seconds=4.0, near_frames=(220, 260), seed=7)
    live = EchoGate(Factory())
    for i in range(0, mic.size, 4000):
        if i == 2 * SR:
            live.set_active(False)
        if i == 3 * SR:
            live.set_active(True)
        live.push(mic[i : i + 4000], ref[i : i + 4000])
    live.finish()
    channels = {"mic": mic, "computer": ref}
    replayed = replay_mask(
        lambda ch, lo, hi: channels[ch][lo:hi], mic.size, live.spans, engine_factory=Factory()
    )
    assert replayed is not None
    np.testing.assert_array_equal(replayed.flags(), live.mask.flags())


def test_replay_treats_an_open_span_as_running_to_the_end():
    mic, ref = _scene()
    channels = {"mic": mic, "computer": ref}
    read = lambda ch, lo, hi: channels[ch][lo:hi]  # noqa: E731
    closed = replay_mask(read, mic.size, [[0, mic.size]], engine_factory=Factory())
    opened = replay_mask(read, mic.size, [[0, -1]], engine_factory=Factory())
    np.testing.assert_array_equal(opened.flags(), closed.flags())
    assert replay_mask(read, mic.size, [], engine_factory=Factory()) is None


def test_mask_apply_zeroes_echo_frames_at_any_offset_and_keeps_dtype():
    mask = EchoMask([False, True, False, True])
    samples = np.ones(3 * F, np.int16)
    out = mask.apply(samples, start_sample=F // 2)  # covers frames 0..3 partially
    assert out.dtype == np.int16
    assert out[: F // 2].all() and not out[F // 2 : F // 2 + F].any()
    assert out[F // 2 + F : F // 2 + 2 * F].all() and not out[F // 2 + 2 * F :].any()
    assert samples.all()  # input untouched
    assert np.array_equal(EchoMask().apply(samples, 0), samples)


def test_real_aec3_engine_cancels_when_installed():
    if not ec.aec_available():
        pytest.skip("livekit AEC3 not installed")
    rng = np.random.default_rng(1)
    ref = (0.1 * rng.uniform(-1, 1, 6 * SR)).astype(np.float32)
    echo = np.concatenate([np.zeros(800, np.float32), 0.5 * ref[:-800]])  # 50 ms path
    gate = EchoGate()
    gate.push(_q(echo), _q(ref))
    gate.finish()
    assert gate.ran and not gate.failed
    assert gate.mask.flags()[3 * SR // F :].mean() > 0.9  # converged: echo masked


@requires_speech_fixture
@pytest.mark.parametrize("early_ms", [0, 20, 80])
def test_real_aec3_cancels_echo_that_does_not_trail_its_reference(early_ms):
    """A capture re-anchor can leave the stored echo level with or ahead of
    its reference. AEC3 cancels only echo that trails the reference, so the
    gate feeds the mic late; without the lead all of this echo leaks."""
    if not ec.aec_available():
        pytest.skip("livekit AEC3 not installed")
    speech, sample_rate = speech_audio()
    assert sample_rate == SR
    ref = 0.5 * np.tile(speech, -(-10 * SR // speech.size))[: 10 * SR]
    lead = early_ms * SR // 1000
    echo = 0.3 * np.concatenate([ref[lead:], np.zeros(lead, np.float32)])
    echo += (0.0005 * np.random.default_rng(0).uniform(-1, 1, echo.size)).astype(np.float32)
    gate = EchoGate()
    gate.push(_q(echo), _q(ref))
    gate.finish()
    flags = gate.mask.flags()[4 * SR // F :]
    loud = ec._frame_db(echo[4 * SR : 4 * SR + flags.size * F]) > -45
    assert flags[loud].mean() > 0.95


def _gappy_scene(gap_at: int | None):
    """Far end in 200 ms bursts, room noise throughout, no local talker; an
    optional 20 ms zero-filled mic gap (a capture re-anchor) at frame ``gap_at``."""
    rng = np.random.default_rng(3)
    n = 6 * SR
    ref = (0.1 * rng.uniform(-1, 1, n)).astype(np.float32)
    ref[(np.arange(n) // (20 * F)) % 2 == 1] = 0.0  # 200 ms on, 200 ms off
    mic = ref + (0.001 * rng.uniform(-1, 1, n)).astype(np.float32)
    if gap_at is not None:
        mic[gap_at * F : (gap_at + 2) * F] = 0.0
    return _q(mic), _q(ref)


def test_digital_silence_never_sets_the_cancelled_floor():
    # Without the exclusion, the gap drops the floor ~50 dB under the room
    # noise; for the next 3 s every far-end pause looks like surviving local
    # speech and protects the echo around it.
    gap = 230  # inside a far-end pause
    clean = _run(*_gappy_scene(None)).mask.flags()
    gapped = _run(*_gappy_scene(gap)).mask.flags()
    window = slice(gap + 10, gap + 300)
    assert clean[window].sum() > 50
    np.testing.assert_array_equal(gapped[window], clean[window])


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("form_factor", "enumerator", "route"),
    [
        (1, "HDAUDIO", OutputRoute.SPEAKERS), (2, "USB", OutputRoute.SPEAKERS),
        (9, "HDAUDIO", OutputRoute.SPEAKERS), (5, "USB", OutputRoute.HEADPHONES),
        (5, "BTHHFENUM", OutputRoute.HEADPHONES), (6, None, OutputRoute.HEADPHONES),
        (3, "BTHENUM", OutputRoute.HEADPHONES),
        # A wired jack or USB-C adapter cannot tell headphones from speakers.
        (3, "USB", OutputRoute.UNKNOWN), (3, "HDAUDIO", OutputRoute.UNKNOWN), (3, None, OutputRoute.UNKNOWN),
        (0, "ROOT", OutputRoute.UNKNOWN), (10, None, OutputRoute.UNKNOWN), (None, None, OutputRoute.UNKNOWN),
    ],
)
def test_endpoint_route_classification(form_factor, enumerator, route):
    assert output_route_from_endpoint(form_factor, enumerator) is route


def test_only_headphones_skip_cancellation():
    assert not route_needs_aec(OutputRoute.HEADPHONES)
    assert route_needs_aec(OutputRoute.SPEAKERS) and route_needs_aec(OutputRoute.UNKNOWN)


def test_loopback_reader_reports_the_route_of_each_opened_endpoint():
    from tests.test_windows_loopback_capture import FakeClient, FakeClock, FakeWatch, Sink, _reader

    clock = FakeClock()
    clients = []

    def factory():
        client = FakeClient(clock)
        client.output_route = OutputRoute.HEADPHONES if not clients else OutputRoute.SPEAKERS
        clients.append(client)
        return client

    watch = FakeWatch()
    sink = Sink()
    reader = _reader(clock, factory, sink, watch)
    reader.begin()
    clock.advance(0.5)
    reader.step()
    watch.changed = True  # default output switched
    clock.advance(0.5)
    reader.step()
    routes = [(e.kind, e.route) for e in sink.events if e.kind is LoopbackEventKind.ROUTE]
    assert routes == [
        (LoopbackEventKind.ROUTE, OutputRoute.HEADPHONES),
        (LoopbackEventKind.ROUTE, OutputRoute.SPEAKERS),
    ]


def test_loopback_reader_skips_route_for_clients_that_do_not_classify():
    from tests.test_windows_loopback_capture import FakeClient, FakeClock, Sink, _reader

    clock = FakeClock()
    sink = Sink()
    reader = _reader(clock, lambda: FakeClient(clock), sink)
    reader.begin()
    assert all(e.kind is not LoopbackEventKind.ROUTE for e in sink.events)


# --------------------------------------------------------------------------- #
# Capture session wiring
# --------------------------------------------------------------------------- #


def _gate_factory():
    return EchoGate(Factory())


def _meeting(n_seconds: int = 25, seed: int = 0):
    rng = np.random.default_rng(seed)
    n = n_seconds * SR
    comp = (0.1 * rng.uniform(-1, 1, n)).astype(np.float32)
    near = np.zeros(n, np.float32)
    lo, hi = min(5 * SR, n // 2), min(6 * SR, n // 2 + SR // 4)
    near[lo:hi] = (0.1 * rng.uniform(-1, 1, hi - lo)).astype(np.float32)
    noise = (0.001 * rng.uniform(-1, 1, n)).astype(np.float32)
    return comp + near + noise, comp


def test_session_masks_mic_windows_and_records_the_run(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    mid = h.session.start()
    mic, comp = _meeting()
    h.feed(mic, comp)
    result = h.session.stop()
    h.session.drain_windows()
    assert result.echo_cancel is EchoCancelState.RAN
    first = next(w for w in h.windows if w.channel == "mic" and w.index == 0)
    raw = _q(mic[: first.end_sample])
    # Echo-only audio is silenced; the local talker (5-6 s) is untouched.
    assert not first.audio[SR : 4 * SR].any()
    np.testing.assert_array_equal(first.audio[5 * SR : 6 * SR], raw[5 * SR : 6 * SR])
    comp_window = next(w for w in h.windows if w.channel == "computer" and w.index == 0)
    np.testing.assert_array_equal(comp_window.audio, _q(comp[: comp_window.end_sample]))
    # Raw channels are stored unchanged; the manifest says where AEC ran.
    audio = MeetingAudio(store, mid)
    np.testing.assert_array_equal(audio.read("mic", 0, mic.size), _q(mic))
    echo = read_manifest(store, mid).echo_cancel
    assert echo["state"] == "ran" and echo["engine"] == ec.ENGINE_NAME
    assert echo["spans"] == [[0, mic.size // F * F]]
    assert h.session.echo_mask is not None


def test_mic_windows_wait_for_final_echo_decisions(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    h.session.start()
    mic, comp = _meeting()
    h.feed(mic[: 20 * SR], comp[: 20 * SR])
    assert [w.channel for w in h.windows] == ["computer"]
    # The window is formed once its last frame clears the decision lookahead
    # (plus the engine lag), in pump-sized blocks.
    wait = (ec.DEFAULT_PARAMS.lookahead_frames + ENGINE_LAG_FRAMES) * F
    end = 20 * SR + -(-wait // 4000) * 4000
    h.feed(mic[20 * SR : end - 4000], comp[20 * SR : end - 4000])
    assert [w.channel for w in h.windows] == ["computer"]
    h.feed(mic[end - 4000 : end], comp[end - 4000 : end])
    assert sorted(w.channel for w in h.windows) == ["computer", "mic"]


def test_headphones_route_skips_cancellation(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    mid = h.session.start()
    h.comp.on_event(SourceEvent(SourceEventKind.ROUTE, 0, OutputRoute.HEADPHONES))
    mic, comp = _meeting(5)
    h.feed(mic, comp)
    result = h.session.stop()
    h.session.drain_windows()
    assert result.echo_cancel is EchoCancelState.HEADPHONES
    window = next(w for w in h.windows if w.channel == "mic")
    np.testing.assert_array_equal(window.audio, _q(mic))
    assert read_manifest(store, mid).echo_cancel["spans"] == []
    assert h.session.echo_mask is None


class RoutedSource:
    """A computer source that classifies its own route (the Mac hook)."""

    def __init__(self, inner, route: str) -> None:
        self._inner = inner
        self.route = route
        self.polls = 0

    def output_route(self) -> str:
        self.polls += 1
        return self.route

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_source_route_probe_is_polled_at_start_on_device_change_and_periodically(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    routed = RoutedSource(h.comp, "headphones")
    h.session._computer_source = routed
    h.session.start()
    assert routed.polls == 1
    mic, comp = _meeting(8)
    h.feed(mic[: 2 * SR], comp[: 2 * SR])
    assert routed.polls == 3  # about once a second (the feed advances 0.25 s per pump)
    routed.route = "speakers"
    h.comp.on_event(SourceEvent(SourceEventKind.DISCONTINUITY, 2 * SR))
    assert routed.polls == 4
    h.feed(mic[2 * SR :], comp[2 * SR :])
    result = h.session.stop()
    assert result.echo_cancel is EchoCancelState.RAN
    spans = h.session._gate.spans
    # The change applies once it has held for 2 s, not at the device change.
    assert len(spans) == 1 and 4 * SR <= spans[0][0] <= 5 * SR


def test_route_flap_shorter_than_the_hold_is_ignored(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    routed = RoutedSource(h.comp, "headphones")
    h.session._computer_source = routed
    h.session.start()
    mic, comp = _meeting(8)
    h.feed(mic[: 2 * SR], comp[: 2 * SR])
    # A Bluetooth headset entering call mode reads as something else briefly.
    routed.route = "unknown"
    h.feed(mic[2 * SR : 3 * SR], comp[2 * SR : 3 * SR])
    routed.route = "headphones"
    h.feed(mic[3 * SR :], comp[3 * SR :])
    assert h.session.stop().echo_cancel is EchoCancelState.HEADPHONES
    assert h.session._gate.spans == []


def test_pushed_route_events_are_held_before_applying(store):  # noqa: F811
    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    h.session.start()
    h.comp.on_event(SourceEvent(SourceEventKind.ROUTE, 0, OutputRoute.HEADPHONES))  # first: at once
    mic, comp = _meeting(8)
    h.feed(mic[: 2 * SR], comp[: 2 * SR])
    h.comp.on_event(SourceEvent(SourceEventKind.ROUTE, 2 * SR, OutputRoute.SPEAKERS))
    h.feed(mic[2 * SR :], comp[2 * SR :])
    h.session.stop()
    spans = h.session._gate.spans
    assert len(spans) == 1 and 4 * SR <= spans[0][0] <= 5 * SR


def test_combined_route_is_headphones_only_when_every_output_is():
    H, S, U = OutputRoute.HEADPHONES, OutputRoute.SPEAKERS, OutputRoute.UNKNOWN
    assert ec.combine_output_routes([H]) is H
    assert ec.combine_output_routes([H, H]) is H
    assert ec.combine_output_routes([H, S]) is S
    assert ec.combine_output_routes([H, U]) is U
    assert ec.combine_output_routes([]) is U


def test_windows_running_output_route_folds_active_endpoints():
    from whisperstream.meetings.capture_session import WindowsLoopbackSource
    from whisperstream.windows_loopback_capture import running_output_route

    H, S = OutputRoute.HEADPHONES, OutputRoute.SPEAKERS
    assert running_output_route(lambda: (H, [])) is H
    assert running_output_route(lambda: (H, [H])) is H
    # Headset is the default, but a call plays on the laptop speakers too.
    assert running_output_route(lambda: (H, [S])) is S

    def broken():
        raise OSError("com")

    assert running_output_route(broken) is OutputRoute.UNKNOWN
    assert WindowsLoopbackSource(route=lambda: S).output_route() is S


def test_echo_cancellation_is_off_by_default(store):  # noqa: F811
    h = Harness(store)
    mid = h.session.start()
    mic, comp = _meeting(3)
    h.feed(mic, comp)
    assert h.session.stop().echo_cancel is EchoCancelState.OFF
    assert read_manifest(store, mid).echo_cancel is None


def test_recovered_manifest_keeps_echo_spans(store, tmp_path):  # noqa: F811
    from whisperstream.meetings.capture_session import recover_interrupted_meetings
    from whisperstream.transcript_store import TranscriptStore

    h = Harness(
        store, echo_cancellation=True, echo_gate_factory=_gate_factory,
        segment_seconds=1, checkpoint_seconds=0.5,
    )
    mid = h.session.start()
    mic, comp = _meeting(3)
    h.feed(mic, comp, block=2000)
    store.close()  # crash: no stop()
    fresh = TranscriptStore()
    try:
        recover_interrupted_meetings(fresh)
        echo = read_manifest(fresh, mid).echo_cancel
        assert echo["state"] == "ran" and echo["spans"][0][0] == 0 and echo["spans"][0][1] == -1
    finally:
        fresh.close()


# --------------------------------------------------------------------------- #
# Controller: dev flag and re-processing from stored audio
# --------------------------------------------------------------------------- #


def test_dev_flag_disables_meeting_echo_cancellation(monkeypatch):
    from whisperstream.meetings import controller as ctl

    monkeypatch.delenv(ctl.MEETING_AEC_ENV, raising=False)
    assert ctl.meeting_echo_cancellation_enabled()
    for value in ("0", "off", "false"):
        monkeypatch.setenv(ctl.MEETING_AEC_ENV, value)
        assert not ctl.meeting_echo_cancellation_enabled()


def test_reprocessing_replays_recorded_spans_and_masks_the_mic(store, monkeypatch):  # noqa: F811
    import time

    from tests import test_meetings_api as api
    from whisperstream.meetings import controller as ctl

    if not ec.aec_available():
        pytest.skip("livekit AEC3 not installed")
    monkeypatch.delenv(ctl.MEETING_AEC_ENV, raising=False)
    seen = {}

    def fake_replay(read, frames, spans, **kw):
        seen["spans"] = [list(s) for s in spans]
        return EchoMask(np.ones(frames // F + 1, bool))  # everything is echo

    monkeypatch.setattr(ctl, "replay_mask", fake_replay)
    h = api.Harness(store)
    try:
        mid = h.record(6.0)
        time.sleep(0.6)
        h.controller._active.session.stop()
        manifest_spans = read_manifest(store, mid).echo_cancel["spans"]
        assert manifest_spans and manifest_spans[0][0] == 0
        mask = h.controller._replay_echo_mask(store, mid)
        assert seen["spans"] == manifest_spans
        h.controller._transcribe_from_audio(store, mid, None)
        raw_calls = h.engines[-1].calls
        h.controller._transcribe_from_audio(store, mid, mask)
        assert raw_calls > 0 and h.engines[-1].calls == 0  # masked mic is silent
    finally:
        h.controller._active = None
        h.controller.shutdown()


class ConvergingCanceller(FakeCanceller):
    """Stateful: passes the mic through until it has converged, like AEC3 after a reset."""

    CONVERGE_FRAMES = 40

    def process(self, mic: np.ndarray, reference: np.ndarray) -> np.ndarray:
        out = super().process(mic, reference)
        return out if self.frames > self.CONVERGE_FRAMES else mic.astype(np.int16)


def test_gate_restart_starts_a_fresh_span_that_replays_the_same():
    mic, ref = _scene(3.0, near_frames=(250, 260))
    factory = Factory(cls=ConvergingCanceller)
    gate = EchoGate(factory)
    gate.push(mic[: SR], ref[: SR])
    gate.restart_at(SR + 100)
    gate.push(mic[SR:], ref[SR:])
    gate.finish()
    restart = -(-(SR + 100) // F) * F  # the first frame at or after the switch
    assert gate.spans == [[0, restart], [restart, mic.size // F * F]]
    assert len(factory.engines) == 2
    channels = {"mic": mic, "computer": ref}
    replayed = replay_mask(
        lambda ch, lo, hi: channels[ch][lo:hi], mic.size, gate.spans, engine_factory=ConvergingCanceller
    )
    # The fresh engine re-converges after the restart, live and in replay alike.
    assert not gate.mask.flags()[restart // F : restart // F + 20].any()
    np.testing.assert_array_equal(replayed.flags(), gate.mask.flags())


def test_session_mic_switch_restarts_echo_cancellation(store):  # noqa: F811
    from tests.test_meeting_capture_session import FakeSource

    h = Harness(store, echo_cancellation=True, echo_gate_factory=_gate_factory)
    mid = h.session.start()
    mic, comp = _meeting(10)
    h.feed(mic[: 4 * SR], comp[: 4 * SR])
    new = FakeSource()
    h.session.switch_mic(new)
    h.mic = new  # feed() pushes the microphone through h.mic
    h.feed(mic[4 * SR :], comp[4 * SR :])
    h.session.stop()
    spans = read_manifest(store, mid).echo_cancel["spans"]
    assert spans == [[0, 4 * SR], [4 * SR, mic.size // F * F]]
