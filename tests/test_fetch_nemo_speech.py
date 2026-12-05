"""NeMo-Speech.cpp staging: pinned archive, own folder, no Microsoft runtime DLLs."""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_nemo_speech as fns  # noqa: E402

ROOT = fns._ROOT_PREFIX


def _archive(tmp_path: Path, *, drop: str | None = None) -> Path:
    cache = tmp_path / "dist" / "cache" / "nemo-speech" / fns.NEMO_SPEECH_VERSION
    cache.mkdir(parents=True)
    path = cache / fns.NEMO_SPEECH_ARTIFACT
    with zipfile.ZipFile(path, "w") as zf:
        for name in (*fns.REQUIRED_BIN_FILES, "nemo_speech_nmt_c.dll", "vcruntime140.dll", "msvcp140.dll"):
            if name != drop:
                zf.writestr(f"{ROOT}bin/{name}", f"bytes of {name}")
        for name in (*fns.REQUIRED_LICENSE_FILES, "third_party/ggml/LICENSE"):
            zf.writestr(f"{ROOT}{fns.LICENSES_PREFIX}{name}", f"text of {name}")
        zf.writestr(f"{ROOT}share/nemo-speech/model-index.json", "{}")
    return path


def _pin(monkeypatch, archive: Path) -> None:
    monkeypatch.setattr(fns, "NEMO_SPEECH_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())


def test_stages_runtime_and_licenses_into_its_own_folder(tmp_path, monkeypatch):
    archive = _archive(tmp_path)
    _pin(monkeypatch, archive)
    stale = fns.staged_dir(tmp_path) / "old.dll"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")

    target = fns.stage_nemo_speech(tmp_path)

    assert target == tmp_path / "src-tauri" / "binaries" / "nemo-speech"
    names = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    assert set(fns.REQUIRED_BIN_FILES) <= names
    # The live stream loads the ASR C API; the NMT one is not shipped.
    assert "nemo_speech_asr_c.dll" in names
    assert {"licenses/LICENSE", "licenses/NOTICE", "licenses/third_party/ggml/LICENSE"} <= names
    # Not redistributed: unused C-API wrappers, Microsoft runtime DLLs, the model
    # index (without it the runtime cannot download models on its own), stale files.
    assert not names & {"nemo_speech_nmt_c.dll", "vcruntime140.dll", "msvcp140.dll", "old.dll"}
    assert not any("model-index" in n for n in names)


def test_hash_mismatch_stops_before_touching_the_staged_folder(tmp_path, monkeypatch):
    _archive(tmp_path)
    monkeypatch.setattr(fns, "NEMO_SPEECH_SHA256", "0" * 64)
    kept = fns.staged_dir(tmp_path) / "nemo-speech.exe"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"previous")
    with pytest.raises(SystemExit):
        fns.stage_nemo_speech(tmp_path)
    assert kept.read_bytes() == b"previous"


def test_missing_runtime_file_is_rejected(tmp_path, monkeypatch):
    archive = _archive(tmp_path, drop="ggml-vulkan.dll")
    _pin(monkeypatch, archive)
    with pytest.raises(SystemExit):
        fns.stage_nemo_speech(tmp_path)
