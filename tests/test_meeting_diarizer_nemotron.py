"""Nemotron 3 diarizer adapter for Windows (NeMo-Speech.cpp runtime)."""
from __future__ import annotations

import wave
from pathlib import Path

import pytest

from whisperstream.meetings import diarizer_nemotron_windows as nem
from whisperstream.meetings import diarizer_registry as reg
from whisperstream.meetings.diarization import (
    DiarizationFailed,
    DiarizationModelMissing,
    DiarizationTimeout,
    DiarizationWorkerCrashed,
    SpeakerTurn,
)

RTTM = """SPEAKER clip 1 31.251 1.088 <NA> <NA> speaker_2 <NA> <NA>
SPEAKER clip 1 1.971 4.148 <NA> <NA> speaker_1 <NA> <NA>
SPEAKER clip 1 6.000 2.000 <NA> <NA> speaker_2 <NA> <NA>
"""


def _wav(path: Path, seconds: float = 1.0) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return path


@pytest.fixture
def options(tmp_path: Path) -> nem.NemotronOptions:
    runtime = tmp_path / "nemo-speech.exe"
    runtime.write_bytes(b"exe")
    model = tmp_path / nem.MODEL_FILE
    model.write_bytes(b"gguf")
    return nem.NemotronOptions(runtime=runtime, model=model)


class FakeChild:
    def __init__(self, code: int | None, polls: int = 0) -> None:
        self._code = code
        self._polls = polls
        self.terminated = False
        self.closed = False

    @property
    def returncode(self) -> int | None:
        if self.terminated:
            return 1
        if self._polls > 0:
            self._polls -= 1
            return None
        return self._code

    def terminate(self) -> None:
        self.terminated = True

    def close(self) -> None:
        self.closed = True


def fake_spawn(results: list[tuple[int | None, str | None]], calls: list[list[str]], children: list[FakeChild]):
    def spawn(args: list[str], cwd: Path) -> FakeChild:
        calls.append(args)
        code, rttm = results[len(calls) - 1]
        if rttm is not None:
            Path(args[args.index("--output") + 1]).write_text(rttm, encoding="utf-8")
        child = FakeChild(code, polls=1)
        children.append(child)
        return child
    return spawn


def test_parse_rttm_numbers_speakers_by_first_appearance():
    assert nem.parse_rttm(RTTM) == [
        SpeakerTurn(1.971, 1.971 + 4.148, 0),
        SpeakerTurn(6.0, 8.0, 1),
        SpeakerTurn(31.251, 31.251 + 1.088, 1),
    ]


def test_parse_rttm_skips_other_lines_and_rejects_malformed():
    assert nem.parse_rttm("# comment\n\nSPKR-INFO x\n") == []
    with pytest.raises(DiarizationFailed):
        nem.parse_rttm("SPEAKER clip 1 abc 1.0 <NA> <NA> s1 <NA> <NA>\n")


def test_diarize_uses_auto_device_and_explicit_model(tmp_path, options):
    calls, children = [], []
    diarizer = nem.NemotronDiarizer(spawn=fake_spawn([(0, RTTM)], calls, children), poll_s=0)
    turns = diarizer.diarize(_wav(tmp_path / "a.wav"), options)
    assert len(turns) == 3
    args = calls[0]
    assert args[1] == "diarize"
    # The runtime downloads missing models unless given a path: always pass ours.
    assert args[args.index("--model") + 1] == str(options.model)
    assert args[args.index("--device") + 1] == "auto"
    assert args[args.index("--preset") + 1] == "v3-offline"
    assert all(child.closed for child in children)


def test_failed_gpu_run_retries_once_on_cpu(tmp_path, options):
    calls, children = [], []
    diarizer = nem.NemotronDiarizer(spawn=fake_spawn([(3, None), (0, RTTM)], calls, children), poll_s=0)
    assert len(diarizer.diarize(_wav(tmp_path / "a.wav"), options)) == 3
    assert [a[a.index("--device") + 1] for a in calls] == ["auto", "cpu"]


def test_both_runs_failing_raises(tmp_path, options):
    calls, children = [], []
    diarizer = nem.NemotronDiarizer(spawn=fake_spawn([(3, None), (3, None)], calls, children), poll_s=0)
    with pytest.raises(DiarizationWorkerCrashed):
        diarizer.diarize(_wav(tmp_path / "a.wav"), options)
    assert len(calls) == 2


def test_timeout_terminates_the_child(tmp_path, options):
    children: list[FakeChild] = []

    def spawn(args, cwd):
        child = FakeChild(None, polls=10**9)
        children.append(child)
        return child

    diarizer = nem.NemotronDiarizer(spawn=spawn, base_timeout=0.0, timeout_per_audio_second=0.0, poll_s=0)
    with pytest.raises(DiarizationTimeout):
        diarizer.diarize(_wav(tmp_path / "a.wav"), options)
    assert children and all(c.terminated and c.closed for c in children)


def test_missing_model_or_runtime_is_reported_without_spawning(tmp_path, options):
    def spawn(args, cwd):
        raise AssertionError("must not spawn")

    options.model.unlink()
    with pytest.raises(DiarizationModelMissing):
        nem.NemotronDiarizer(spawn=spawn).diarize(_wav(tmp_path / "a.wav"), options)


def test_child_environment_cannot_reach_curl(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    env = {k.upper() for k in nem.child_env()}
    assert "PATH" not in env and "SYSTEMROOT" in env


def test_ensure_requires_the_runtime(monkeypatch):
    monkeypatch.setattr(nem, "find_runtime", lambda: None)
    with pytest.raises(DiarizationModelMissing):
        nem.ensure_nemotron_model()


def test_engine_is_selected_only_when_its_runtime_exists(monkeypatch):
    engine = nem.nemotron_engine()
    assert engine.id == reg.NEMOTRON_ENGINE_ID
    monkeypatch.setattr(nem, "find_runtime", lambda: Path("nemo-speech.exe"))
    reg.register_engine(engine)
    try:
        assert [e.id for e in reg.resolve_engines("auto")] == ["nemotron3"]
        # No runtime: no engine at all, never a fallback.
        monkeypatch.setattr(nem, "find_runtime", lambda: None)
        assert reg.resolve_engines("auto") == []
    finally:
        reg.unregister_engine(reg.NEMOTRON_ENGINE_ID)


# --------------------------------------------------------------------------- #
# Live stream (fake worker process)
# --------------------------------------------------------------------------- #

import numpy as np  # noqa: E402

from whisperstream.meetings.diarization import DiarizationAudioError  # noqa: E402
from whisperstream.meetings.live_diarization import LiveDiarization  # noqa: E402
from whisperstream.stt_worker_process import (  # noqa: E402
    SttWorkerExited,
    SttWorkerRemoteError,
    SttWorkerRequestTimeout,
)


class FakeProcess:
    """Scripted replies per operation; records requests and how it was stopped."""

    def __init__(self, replies=None, fail=None) -> None:
        self.replies = {"load": [{"device": "gpu"}], **(replies or {})}
        self.fail = fail or {}
        self.requests: list[tuple[str, dict, bytes, float]] = []
        self.terminated: list[bool] = []
        self.shut_down = False

    def start(self, timeout):
        if "start" in self.fail:
            raise self.fail["start"]
        return {}

    def request(self, operation, *, body=None, payload=b"", timeout=0.0):
        self.requests.append((operation, dict(body or {}), payload, timeout))
        if operation in self.fail:
            raise self.fail[operation]
        queue = self.replies.get(operation, [])
        return queue.pop(0) if queue else {"turns": []}

    def shutdown(self, timeout):
        self.shut_down = True

    def terminate_owned_worker(self, *, expected):
        self.terminated.append(expected)


@pytest.fixture
def stream_options(options):
    (options.runtime.parent / nem.C_API_DLL).write_bytes(b"dll")
    return options


def test_stream_loads_v3_offline_with_explicit_model_and_backend_pid(stream_options):
    process = FakeProcess()
    stream = nem.NemotronStream(stream_options, process_factory=lambda: process)
    op, body, _, _ = process.requests[0]
    assert op == "load" and stream.device == "gpu"
    assert body["preset"] == "v3-offline" and body["device"] == "auto"
    assert body["model"] == str(stream_options.model)
    assert body["runtime_dir"] == str(stream_options.runtime.parent)
    assert body["backend_pid"] > 0
    cpu = FakeProcess()
    nem.NemotronStream(stream_options, device="cpu", process_factory=lambda: cpu)
    assert cpu.requests[0][1]["device"] == "cpu"


def test_stream_feeds_pcm16_pieces_polls_once_and_finishes(stream_options):
    process = FakeProcess(replies={
        "feed": [{"turns": [[0.5, 2.0, 0]]}, {"turns": [[2.5, 4.0, 1]]}, {"turns": []}],
        "finish": [{"turns": [[70.0, 75.0, 0]]}],
    })
    stream = nem.NemotronStream(stream_options, process_factory=lambda: process)
    stream.feed(np.ones(int(nem.MAX_FEED_SECONDS * 16000) + 16000, dtype=np.int16))  # two pieces
    stream.feed(np.full(16000, 0.5, dtype=np.float32))
    feeds = [r for r in process.requests if r[0] == "feed"]
    assert [len(r[2]) // 2 for r in feeds] == [int(nem.MAX_FEED_SECONDS * 16000), 16000, 16000]
    assert np.frombuffer(feeds[2][2], dtype="<i2")[0] == 16384  # float scaled to PCM16
    assert all(r[3] > 0 for r in feeds)
    assert stream.poll() == [SpeakerTurn(0.5, 2.0, 0), SpeakerTurn(2.5, 4.0, 1)]
    assert stream.poll() == []
    assert stream.finish() == [SpeakerTurn(70.0, 75.0, 0)]
    assert process.shut_down and process.terminated == [True]
    stream.close()
    stream.close()
    assert process.terminated == [True]
    with pytest.raises(DiarizationFailed):
        stream.feed(np.zeros(10, dtype=np.int16))


@pytest.mark.parametrize("error, expected", [
    (SttWorkerRequestTimeout("t"), DiarizationTimeout),
    (SttWorkerExited.__new__(SttWorkerExited), DiarizationWorkerCrashed),
    (SttWorkerRemoteError({"code": "native_error"}), DiarizationFailed),
    (SttWorkerRemoteError({"code": "audio_invalid"}), DiarizationAudioError),
    (OSError("pipe"), DiarizationWorkerCrashed),
], ids=["timeout", "crash", "native", "audio", "pipe"])
def test_any_feed_failure_kills_the_child_and_raises(stream_options, error, expected):
    process = FakeProcess(fail={"feed": error})
    stream = nem.NemotronStream(stream_options, process_factory=lambda: process)
    with pytest.raises(expected):
        stream.feed(np.zeros(16000, dtype=np.int16))
    assert process.terminated == [False]
    with pytest.raises(DiarizationFailed):
        stream.poll()


def test_malformed_reply_and_failed_load_kill_the_child(stream_options):
    process = FakeProcess(replies={"feed": [{"turns": [[5.0, 1.0, 0]]}]})
    stream = nem.NemotronStream(stream_options, process_factory=lambda: process)
    with pytest.raises(DiarizationFailed):
        stream.feed(np.zeros(16000, dtype=np.int16))
    assert process.terminated == [False]
    process = FakeProcess(fail={"load": SttWorkerRemoteError({"code": "model_missing"})})
    with pytest.raises(DiarizationModelMissing):
        nem.NemotronStream(stream_options, process_factory=lambda: process)
    assert process.terminated == [False]


def test_stream_needs_the_c_api_dll_and_model(options):
    spawned = []
    with pytest.raises(DiarizationModelMissing):
        nem.NemotronStream(options, process_factory=lambda: spawned.append(1))
    assert spawned == []


def test_stream_child_has_no_path_and_does_not_inherit(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\x\AppData\Local")
    env = {k.upper() for k in nem.stream_child_env()}
    assert "PATH" not in env and {"SYSTEMROOT", "LOCALAPPDATA"} <= env
    process = nem._stream_process()
    assert process.backend == "diarize_stream" and process._inherit_environment is False
    assert "PATH" not in {k.upper() for k in process._environment}


def test_engine_streams_and_live_runner_falls_back_on_child_crash(stream_options):
    assert nem.nemotron_engine().stream is nem.open_nemotron_stream
    processes = []

    def make_stream(_options):
        process = FakeProcess(fail={"feed": SttWorkerRequestTimeout("t")})
        processes.append(process)
        return nem.NemotronStream(stream_options, process_factory=lambda: process)

    engine = reg.DiarizerEngine(id="nemotron3", available=lambda: True,
                                ensure=lambda **_: stream_options, make=nem.NemotronDiarizer,
                                stream=make_stream)
    live = LiveDiarization(engine)
    live.add_window("mic", 0, np.zeros(16000, dtype=np.int16))
    assert live.finish({"mic": 16000}) is None
    assert processes and processes[0].terminated == [False]
