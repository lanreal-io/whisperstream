"""Live Nemotron stream worker: device choice, settled turns and failures (fake C API)."""
from __future__ import annotations

import ctypes as C
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from whisperstream import stt_worker_diarize_stream as ds
from whisperstream.stt_worker_protocol import PROTOCOL_VERSION, SttWorkerValidationError

SR = 16000


class FakeLib:
    """The diar C API over a scripted segment list; 10 ms frames follow pushed audio."""

    def __init__(self, segments, *, gpu_fails=False, fail=None, frontier_lag_s=0.0):
        self.segments = list(segments)  # (start, end, 1-based speaker)
        self.gpu_fails = gpu_fails
        self.fail = fail or set()
        self.lag = frontier_lag_s
        self.gpus: list[int] = []
        self.presets: list[bytes] = []
        self.models: list[bytes] = []
        self.pushed = 0
        self.finished = False
        self.closed = 0
        self.destroyed = 0

    def nemo_speech_diar_create(self, cfg, out):
        cfg = cfg._obj
        self.gpus.append(cfg.gpu)
        self.presets.append(cfg.preset)
        self.models.append(cfg.model_path)
        if "create" in self.fail or (cfg.gpu >= 0 and self.gpu_fails):
            return 3
        out._obj.value = 1
        return 0

    def nemo_speech_diar_destroy(self, model):
        self.destroyed += 1

    def nemo_speech_diar_seconds_per_frame(self, model):
        return 0.01

    def nemo_speech_diar_stream_open(self, model, out):
        out._obj.value = 2
        return 0

    def nemo_speech_diar_stream_push_f32(self, stream, samples, n, rate):
        assert rate == SR
        if "push" in self.fail:
            return 5
        self.pushed += n
        return 0

    def nemo_speech_diar_stream_finish(self, stream):
        self.finished = True
        return 0

    def nemo_speech_diar_stream_close(self, stream):
        self.closed += 1

    def _frontier(self):
        audio = self.pushed / SR
        return audio if self.finished else max(0.0, audio - self.lag)

    def nemo_speech_diar_frame_count(self, stream):
        return int(round(self._frontier() * 100))

    def nemo_speech_diar_segments(self, stream, cfg, out, capacity, count):
        visible = [s for s in self.segments if s[0] < self._frontier()]
        visible = [(s, min(e, self._frontier()), k) for s, e, k in visible]
        count._obj.value = len(visible)
        if out is not None:
            assert capacity >= len(visible)
            for i, (s, e, k) in enumerate(visible):
                out[i].start_time, out[i].end_time, out[i].speaker = s, e, k
        return 0


def request(operation, body=None):
    return SimpleNamespace(backend=ds.BACKEND, operation=operation, body=body or {})


@pytest.fixture
def paths(tmp_path: Path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"gguf")
    return {"runtime_dir": str(tmp_path), "model": str(model), "preset": "v3-offline"}


def runtime(lib, watched=None):
    return ds.DiarizeStreamWorkerRuntime(
        library_loader=lambda directory: lib,
        watch_backend=(watched.append if watched is not None else lambda pid: None))


def pcm(seconds: float) -> bytes:
    return np.zeros(int(seconds * SR), dtype="<i2").tobytes()


def test_hello_and_auto_device_prefers_the_gpu(paths):
    lib = FakeLib([])
    watched: list[int] = []
    rt = runtime(lib, watched)
    hello, _ = rt.dispatch(request("hello", {"supported_versions": [PROTOCOL_VERSION]}), b"")
    assert hello["engine_id"] == "diarize_stream"
    reply, _ = rt.dispatch(request("load", {**paths, "device": "auto", "backend_pid": 4321}), b"")
    assert reply["device"] == "gpu" and lib.gpus == [0]
    assert lib.presets == [b"v3-offline"] and lib.models == [paths["model"].encode()]
    assert watched == [4321]


def test_auto_falls_back_to_cpu_and_cpu_never_tries_the_gpu(paths):
    lib = FakeLib([], gpu_fails=True)
    reply, _ = runtime(lib).dispatch(request("load", {**paths, "device": "auto"}), b"")
    assert reply["device"] == "cpu" and lib.gpus == [0, -1]
    lib = FakeLib([])
    reply, _ = runtime(lib).dispatch(request("load", {**paths, "device": "cpu"}), b"")
    assert reply["device"] == "cpu" and lib.gpus == [-1]


def test_feed_reports_settled_turns_once_and_finish_the_rest(paths):
    segments = [(0.5, 2.0, 1), (2.5, 6.0, 2), (6.2, 9.0, 1), (9.5, 11.0, 2)]
    lib = FakeLib(segments, frontier_lag_s=1.0)
    rt = runtime(lib)
    rt.dispatch(request("load", paths), b"")
    first, _ = rt.dispatch(request("feed"), pcm(8))   # frontier 7.0, cutoff 4.0
    assert first["turns"] == [[0.5, 2.0, 0]]          # 0-based speakers
    second, _ = rt.dispatch(request("feed"), pcm(5))  # frontier 12.0, cutoff 9.0
    assert second["turns"] == [[2.5, 6.0, 1], [6.2, 9.0, 0]]
    rest, _ = rt.dispatch(request("finish"), b"")
    assert rest["turns"] == [[9.5, 11.0, 1]]
    assert lib.pushed == 13 * SR


def test_settled_turns_that_change_later_fail_the_stream(paths):
    lib = FakeLib([(0.5, 2.0, 1)], frontier_lag_s=0.0)
    rt = runtime(lib)
    rt.dispatch(request("load", paths), b"")
    assert rt.dispatch(request("feed"), pcm(6))[0]["turns"] == [[0.5, 2.0, 0]]
    lib.segments = [(0.5, 2.0, 2)]  # relabelled after it was reported
    with pytest.raises(ds.StreamUnstable):
        rt.dispatch(request("feed"), pcm(1))


@pytest.mark.parametrize("payload", [b"\0", pcm(ds.MAX_FEED_SAMPLES / SR + 1)],
                         ids=["odd", "oversized"])
def test_feed_rejects_odd_or_oversized_audio(paths, payload):
    rt = runtime(FakeLib([]))
    rt.dispatch(request("load", paths), b"")
    with pytest.raises(ds.StreamAudioInvalid):
        rt.dispatch(request("feed"), payload)


def test_native_errors_and_missing_files(paths, tmp_path):
    rt = runtime(FakeLib([], fail={"push"}))
    rt.dispatch(request("load", paths), b"")
    with pytest.raises(ds.StreamNativeError) as info:
        rt.dispatch(request("feed"), pcm(1))
    assert info.value.code == "native_error"
    with pytest.raises(ds.StreamNativeError):
        runtime(FakeLib([], fail={"create"})).dispatch(request("load", paths), b"")
    with pytest.raises(ds.StreamModelUnavailable):
        runtime(FakeLib([])).dispatch(request("load", {**paths, "model": str(tmp_path / "none")}), b"")
    with pytest.raises(ds.StreamModelUnavailable):
        ds._load_library(tmp_path)  # no nemo_speech_asr_c.dll here


def test_invalid_settings_and_order(paths):
    rt = runtime(FakeLib([]))
    with pytest.raises(SttWorkerValidationError):
        rt.dispatch(request("feed"), pcm(1))
    with pytest.raises(SttWorkerValidationError):
        rt.dispatch(request("load", {**paths, "device": "gpu7"}), b"")
    rt.dispatch(request("load", paths), b"")
    rt.dispatch(request("finish"), b"")
    with pytest.raises(SttWorkerValidationError):
        rt.dispatch(request("feed"), pcm(1))


def test_shutdown_releases_stream_then_model(paths):
    lib = FakeLib([])
    rt = runtime(lib)
    rt.dispatch(request("load", paths), b"")
    reply, should_exit = rt.dispatch(request("shutdown"), b"")
    assert should_exit and reply["loaded"] is False
    assert (lib.closed, lib.destroyed) == (1, 1)


def test_struct_layouts_match_the_header():
    # x64: size_t, char*, int32 (+pad), char*, 6x int32; segment: 2 doubles + int32.
    assert C.sizeof(ds._ModelConfig) == 8 + 8 + 8 + 8 + 6 * 4
    assert C.sizeof(ds._Segment) == 24
