"""Mac Nemotron 3 diarizer adapter: pins, registration, delivery and the helper child."""
from __future__ import annotations

import importlib
import json
import stat
import sys
import wave
from pathlib import Path

import pytest

from whisperstream import model_downloader as md
from whisperstream.meetings import diarizer_nemotron_mac as mac
from whisperstream.meetings import diarizer_registry as reg
from whisperstream.meetings.diarization import (
    DiarizationFailed,
    DiarizationModelMissing,
    DiarizationTimeout,
    SpeakerTurn,
)

MODEL = md.ModelId.NEMOTRON3_DIARIZATION_COREML
BUNDLE = "monolithic/v2/Nemotron3Diarizer_offline.mlmodelc/"
# Verified 2026-11-12 against the Hugging Face API (LFS sha256 and size) and
# local hashes of the downloaded files.
EXPECTED = {
    "learnable_sil_emb.bin": (2048, "d4417b3c0eabdf7c47032fac2b5b5a7ee83d819a6ddda8fd8eaf74e2b5cc4ac7"),
    BUNDLE + "analytics/coremldata.bin": (243, "491594df92282a4f2cef65e96d236e210a5c4627063e37e822ec858aaaad416d"),
    BUNDLE + "coremldata.bin": (758, "8b790c919c65744648c17290a26d3371e0e55db655310e7f8445080757b0bf08"),
    BUNDLE + "model.mil": (505274, "ea5673d9e9ec785e7c8fb628acd82f9f86214c46b6584eaacdb6faddcb3f0277"),
    BUNDLE + "weights/weight.bin": (198654080, "bab76e5f190d0e4a4e174e7fcb1e9beea58c6b2be56e665e2cac8fba6d10f7f1"),
}


def test_source_is_exact_pinned_revision_of_the_offline_preset():
    source = md.MODEL_SOURCES[MODEL.value]
    assert source["repo"] == "FluidInference/nemotron-3-diarization-coreml"
    assert source["revision"] == "25a90f97f254428d4b30374b76af9c74fdee8327"
    assert {n: (f["size"], f["sha256"]) for n, f in source["files"].items()} == EXPECTED
    assert "github" not in source
    spec = md.DOWNLOAD_REGISTRY[MODEL]
    assert spec.kind == "diarization"
    assert set(spec.files) == set(EXPECTED)
    assert spec.download_bytes == spec.installed_bytes == sum(size for size, _ in EXPECTED.values())


def test_engine_is_nemotron():
    engine = mac.engine()
    assert engine.id == reg.NEMOTRON_ENGINE_ID


@pytest.mark.parametrize(("platform_name", "registered"), [("darwin", True), ("win32", False), ("linux", False)])
def test_registers_only_on_macos(monkeypatch, platform_name, registered):
    # The Windows adapter registers the same engine id; the Mac module must not replace it there.
    monkeypatch.setattr(reg, "_engines", {})
    monkeypatch.setattr(sys, "platform", platform_name)
    importlib.reload(mac)
    assert (reg.NEMOTRON_ENGINE_ID in reg._engines) is registered


def _helper(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "helper.py"
    script.write_text(f"#!{sys.executable}\nimport json, sys, time\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_available_requires_apple_silicon_mac_and_executable_helper(monkeypatch, tmp_path):
    helper = _helper(tmp_path, "pass")
    monkeypatch.setattr(mac, "helper_path", lambda: helper)
    monkeypatch.setattr(mac.sys, "platform", "darwin")
    monkeypatch.setattr(mac.platform, "machine", lambda: "arm64")
    assert mac.available()
    monkeypatch.setattr(mac.platform, "machine", lambda: "x86_64")
    assert not mac.available()
    monkeypatch.setattr(mac.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(mac, "helper_path", lambda: tmp_path / "missing")
    assert not mac.available()
    monkeypatch.setattr(mac.sys, "platform", "win32")
    assert not mac.available()


def test_ensure_downloads_missing_files_with_raw_byte_progress(monkeypatch, tmp_path):
    root = tmp_path / "models"
    monkeypatch.setattr(md, "model_dir", lambda model: root)
    calls, progress = [], []

    def fake_download(model, dest, *, progress_callback=None, cancel_event=None):
        calls.append((model, dest, cancel_event))
        progress_callback(10, None)
        progress_callback(10**12, None)

    monkeypatch.setattr(md, "download", fake_download)
    options = mac.ensure(progress_callback=lambda d, t: progress.append((d, t)), cancel_event="cancel")
    total = sum(size for size, _ in EXPECTED.values())
    assert calls == [(MODEL, root, "cancel")]
    assert progress == [(10, total), (total, total)]
    assert options == mac.NemotronMacOptions(model_root=root, preset="offline")


def test_ensure_skips_download_when_installed(monkeypatch, tmp_path):
    _install(tmp_path)
    monkeypatch.setattr(md, "model_dir", lambda model: tmp_path)
    monkeypatch.setattr(md, "download", lambda *a, **k: pytest.fail("no download expected"))
    assert mac.ensure().model_root == tmp_path


def _install(root: Path) -> None:
    for name in EXPECTED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x")


def _wav(path: Path, seconds: float = 1.0) -> Path:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\0\0" * int(16000 * seconds))
    return path


# The fake helper is a POSIX shell script; Windows cannot execute it, and this
# Mac-only engine never runs there (merge lanes run on Windows, where these skip).
posix_helper = pytest.mark.skipif(sys.platform == "win32", reason="fake helper is a POSIX script")

@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "models"
    _install(root)
    return mac.NemotronMacOptions(model_root=root), _wav(tmp_path / "in.wav")


@posix_helper
def test_diarize_runs_helper_with_exact_arguments_and_parses_turns(tmp_path, installed):
    options, wav = installed
    argv_file = tmp_path / "argv.json"
    helper = _helper(tmp_path, (
        f"json.dump(sys.argv[1:], open({str(argv_file)!r}, 'w'))\n"
        "print(json.dumps({'turns': [[1.5, 2.0, 1], [0.0, 1.0, 0]], 'frames': 200}))"
    ))
    turns = mac.NemotronMacDiarizer(helper=helper).diarize(wav, options)
    assert turns == [SpeakerTurn(0.0, 1.0, 0), SpeakerTurn(1.5, 2.0, 1)]
    assert json.loads(argv_file.read_text()) == [
        "--diarize-nemotron", str(options.model_root), "offline", str(wav)]


@posix_helper
@pytest.mark.parametrize("body", [
    "sys.exit(1)",
    "print('not json')",
    "print(json.dumps({'turns': [[2.0, 1.0, 0]]}))",
    "print(json.dumps({'no_turns': []}))",
])
def test_helper_failures_are_typed(tmp_path, installed, body):
    options, wav = installed
    with pytest.raises(DiarizationFailed):
        mac.NemotronMacDiarizer(helper=_helper(tmp_path, body)).diarize(wav, options)


@posix_helper
def test_helper_timeout_is_killed_and_typed(tmp_path, installed):
    options, wav = installed
    helper = _helper(tmp_path, "time.sleep(30)")
    diarizer = mac.NemotronMacDiarizer(helper=helper, base_timeout=0.5, timeout_per_audio_second=0)
    with pytest.raises(DiarizationTimeout):
        diarizer.diarize(wav, options)


def test_missing_model_file_is_typed_before_running(tmp_path, installed):
    options, wav = installed
    (options.model_root / BUNDLE / "weights/weight.bin").unlink()
    helper = _helper(tmp_path, "raise SystemExit('must not run')")
    with pytest.raises(DiarizationModelMissing):
        mac.NemotronMacDiarizer(helper=helper).diarize(wav, options)


# --------------------------------------------------------------- live stream

_STREAM_HELPER = (
    "import sys\n"
    "out = sys.stdout\n"
    "print(json.dumps({'ready': True}), flush=True)\n"
    "total = 0\n"
    "log = open(sys.argv[-2] + '/../stream-input.bin', 'wb')\n"
    "while True:\n"
    "    data = sys.stdin.buffer.read(3200)\n"
    "    if not data:\n"
    "        break\n"
    "    log.write(data); log.flush()\n"
    "    total += len(data) // 2\n"
    "    if total >= 16000 and total - len(data) // 2 < 16000:\n"
    "        print(json.dumps({'turns': [[0.0, 0.5, 0]]}), flush=True)\n"
    "{tail}"
)


def _stream_helper(tmp_path, tail="print(json.dumps({'turns': [[0.6, 1.2, 1]]})); print(json.dumps({'done': True}), flush=True)\n"):
    return _helper(tmp_path, _STREAM_HELPER.replace("{tail}", tail))


def _poll_until(stream, count, timeout=5.0):
    import time
    got, deadline = [], time.monotonic() + timeout
    while len(got) < count and time.monotonic() < deadline:
        got += stream.poll()
        time.sleep(0.02)
    return got


def test_engine_streams():
    assert mac.engine().stream is mac.NemotronMacStream


@posix_helper
def test_stream_feeds_pcm16_and_returns_turns_from_poll_and_finish(tmp_path, installed):
    import numpy as np
    options, _ = installed
    stream = mac.NemotronMacStream(options, helper=_stream_helper(tmp_path))
    stream.feed(np.full(8000, 1000, dtype=np.int16))
    stream.feed(np.full(8000, 0.5, dtype=np.float32))  # float input becomes PCM16
    assert _poll_until(stream, 1) == [SpeakerTurn(0.0, 0.5, 0)]
    assert stream.finish() == [SpeakerTurn(0.6, 1.2, 1)]
    stream.close()
    stream.close()  # idempotent
    data = np.frombuffer((options.model_root.parent / "stream-input.bin").read_bytes(), dtype="<i2")
    assert data[:8000].tolist() == [1000] * 8000 and data[8000:].tolist() == [16384] * 8000


@posix_helper
def test_stream_passes_model_root_and_preset(tmp_path, installed):
    options, _ = installed
    argv_file = tmp_path / "argv.json"
    helper = _helper(tmp_path, (
        f"json.dump(sys.argv[1:], open({str(argv_file)!r}, 'w'))\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "sys.stdin.buffer.read()\n"
        "print(json.dumps({'done': True}), flush=True)"
    ))
    stream = mac.NemotronMacStream(options, helper=helper)
    assert stream.finish() == []
    assert json.loads(argv_file.read_text()) == ["--diarize-nemotron-stream", str(options.model_root), "offline"]


@posix_helper
@pytest.mark.parametrize("body", [
    "print(json.dumps({'ready': True}), flush=True); sys.exit(1)",
    "print('not json', flush=True); sys.stdin.buffer.read()",
    "print(json.dumps({'ready': True})); print(json.dumps({'turns': [[2.0, 1.0, 0]]}), flush=True); sys.stdin.buffer.read()",
])
def test_stream_helper_failures_raise(tmp_path, installed, body):
    import time
    options, _ = installed
    stream = mac.NemotronMacStream(options, helper=_helper(tmp_path, body))
    time.sleep(0.5)
    with pytest.raises((DiarizationFailed, mac.DiarizationWorkerCrashed)):
        stream.feed(b"\0\0" * 100)
        stream.poll()
        stream.finish()
    stream.close()


@posix_helper
def test_stream_finish_timeout_kills_helper(tmp_path, installed):
    options, _ = installed
    helper = _helper(tmp_path, "print(json.dumps({'ready': True}), flush=True)\nsys.stdin.buffer.read()\ntime.sleep(30)")
    stream = mac.NemotronMacStream(options, helper=helper, finish_timeout=0.5)
    with pytest.raises(DiarizationTimeout):
        stream.finish()
    assert stream._process.poll() is not None


def test_stream_requires_installed_models(tmp_path, installed):
    options, _ = installed
    (options.model_root / "learnable_sil_emb.bin").unlink()
    with pytest.raises(DiarizationModelMissing):
        mac.NemotronMacStream(options, helper=_helper(tmp_path, "raise SystemExit('must not run')"))
