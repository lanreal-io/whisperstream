"""Pinned diarization model sources for meeting notes (Nemotron 3 only)."""
from __future__ import annotations

from unittest.mock import patch

from whisperstream import model_downloader as d

WINDOWS = d.ModelId.DIARIZATION_NEMOTRON3
MAC = d.ModelId.NEMOTRON3_DIARIZATION_COREML

# The artifacts reviewed for redistribution.
WINDOWS_PIN = (
    "nvidia/Nemotron-3-Diarization", "f667ed73aee57d40cc39428eb768b4fd87a0a29e",
    {"Nemotron-3-Diarization.q8_0.gguf": (107012128,
                                          "08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1")},
)


def test_windows_source_is_the_reviewed_pinned_revision():
    repo, revision, files = WINDOWS_PIN
    source = d.MODEL_SOURCES[WINDOWS.value]
    assert source["repo"] == repo
    assert source["revision"] == revision
    assert {n: (f["size"], f["sha256"]) for n, f in source["files"].items()} == files
    assert "github" not in source
    spec = d.DOWNLOAD_REGISTRY[WINDOWS]
    assert spec.kind == "diarization"
    assert spec.backend is None
    assert set(spec.files) == set(files)
    assert spec.download_bytes == spec.installed_bytes == sum(size for size, _ in files.values())


def test_nemotron_is_the_only_diarization_model_family():
    # The sherpa-onnx fallback (pyannote segmentation-3.0, TitaNet small) was
    # removed on 2026-11-13; nothing may download it again.
    diarization = {mid for mid, spec in d.DOWNLOAD_REGISTRY.items() if spec.kind == "diarization"}
    assert diarization == {WINDOWS, MAC}
    for removed in ("sherpa-onnx-pyannote-segmentation-3-0", "nemo-en-titanet-small"):
        assert removed not in d.MODEL_SOURCES
        assert removed not in {mid.value for mid in d.ModelId}


def test_diarization_models_are_outside_stt_cleanup(tmp_path):
    with patch("whisperstream.config_manager.get_models_root", return_value=tmp_path):
        for mid in (WINDOWS, MAC):
            d.model_dir(mid).mkdir(parents=True)
            (d.model_dir(mid) / "keep.bin").write_bytes(b"x")
        d.delete_unused_stt_models({d.ModelId.PARAKEET_V3_INT8})
        assert all(d.model_dir(mid).exists() for mid in (WINDOWS, MAC))
