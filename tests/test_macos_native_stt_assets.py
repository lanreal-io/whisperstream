"""Darwin lifecycle for several pinned FluidAudio CoreML speech assets.

Parakeet v3, Cohere Transcribe 2 Nano and Transcribe 2 each live in their own
folder of one backend-private FluidAudio home. Miniature inventories keep the
transitions cheap; the production pins are checked for shape only.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from whisperstream.macos_model_lifecycle import (
    COHERE2_NANO_NATIVE_ASSET,
    COHERE2_NATIVE_ASSET,
    MACOS_FLUIDAUDIO_ASSET_ID,
    MACOS_NATIVE_STT_ASSETS,
    PARAKEET_V3_NATIVE_ASSET,
    MacosModelArtifact,
    MacosModelLifecycleAdapter,
    MacosModelStorage,
    _validate_fluidaudio_request,
    fluid_model_root,
    native_stt_asset_for_model,
)
from whisperstream.model_downloader import ModelId
from whisperstream.model_lifecycle_contract import (
    ModelAssetRef,
    ModelFailure,
    ModelFamily,
    ModelOperation,
    ModelOperationRequest,
    ModelState,
)


def _mini(asset, files: dict[str, bytes]):
    inventory = tuple(
        MacosModelArtifact(path, len(body), hashlib.sha256(body).hexdigest())
        for path, body in files.items()
    )
    return replace(asset, inventory=inventory), files


PARAKEET, PARAKEET_FILES = _mini(PARAKEET_V3_NATIVE_ASSET, {"Encoder.mlmodelc/model.mil": b"parakeet"})
NANO, NANO_FILES = _mini(COHERE2_NANO_NATIVE_ASSET, {
    "cohere_encoder_v3.mlmodelc/model.mil": b"nano-encoder",
    "vocab.json": b"{}",
    "cohere_alignment_head.mlmodelc/model.mil": b"nano-alignment-head",
    "alignment_tokenizer.json": b'{"model": {}}',
})
ALIGNMENT_FILES = ("cohere_alignment_head.mlmodelc/model.mil", "alignment_tokenizer.json")
LARGE, LARGE_FILES = _mini(COHERE2_NATIVE_ASSET, {"cohere_encoder_v3.mlmodelc/model.mil": b"large"})


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, _size: int):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class _Client:
    """Serves each asset's files at its exact pinned URL."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self._bodies = {
            asset.url(item): files[item.path]
            for asset, files in ((PARAKEET, PARAKEET_FILES), (NANO, NANO_FILES), (LARGE, LARGE_FILES))
            for item in asset.inventory
        }

    def stream(self, method: str, url: str) -> _Response:
        assert method == "GET"
        self.urls.append(url)
        return _Response(self._bodies[url])

    def close(self) -> None:
        return None


@pytest.fixture
def storage(tmp_path: Path) -> MacosModelStorage:
    return MacosModelStorage(
        default_home=tmp_path / "home",
        state_path=tmp_path / "app" / "macos-model-storage.json",
    )


def _adapter(storage: MacosModelStorage) -> tuple[MacosModelLifecycleAdapter, _Client]:
    client = _Client()
    return (
        MacosModelLifecycleAdapter(
            storage=storage, assets=(PARAKEET, NANO, LARGE), client_factory=lambda: client,
        ),
        client,
    )


def _request(generation: int, asset, operation=ModelOperation.ACQUIRE, token=None):
    return ModelOperationRequest(
        generation, operation, ModelAssetRef(asset.asset_id, ModelFamily.STT), destination_token=token,
    )


def test_logical_models_map_to_their_native_assets():
    assert native_stt_asset_for_model(ModelId.PARAKEET_V3_INT8) is PARAKEET_V3_NATIVE_ASSET
    assert native_stt_asset_for_model(ModelId.COHERE_TRANSCRIBE_2_NANO_INT8) is COHERE2_NANO_NATIVE_ASSET
    assert native_stt_asset_for_model(ModelId.COHERE_TRANSCRIBE_2_INT8) is COHERE2_NATIVE_ASSET
    for shared in (ModelId.PARAKEET_V2_INT8, ModelId.QWEN3_ASR_06B_INT8, ModelId.COHERE_TRANSCRIBE_INT8):
        assert native_stt_asset_for_model(shared) is None
    adapter = MacosModelLifecycleAdapter(storage=MacosModelStorage(
        default_home=Path("/nonexistent"), state_path=Path("/nonexistent/state.json")))
    assert adapter.stt_asset_id == MACOS_FLUIDAUDIO_ASSET_ID
    assert adapter.stt_asset_for_model(ModelId.COHERE_TRANSCRIBE_2_INT8) == COHERE2_NATIVE_ASSET.asset_id
    assert adapter.stt_asset_for_model(ModelId.QWEN3_ASR_06B_INT8) is None


def test_production_pins_are_exact_and_distinct():
    folders = {asset.folder for asset in MACOS_NATIVE_STT_ASSETS}
    assert len(folders) == len(MACOS_NATIVE_STT_ASSETS)
    for asset in MACOS_NATIVE_STT_ASSETS:
        assert len(asset.revision) == 40 and int(asset.revision, 16) >= 0
        assert all(len(item.sha256) == 64 for item in asset.inventory)
    for asset in (COHERE2_NANO_NATIVE_ASSET, COHERE2_NATIVE_ASSET):
        paths = {item.path for item in asset.inventory}
        # Exactly what the native worker loads: the `x * x` re-exports
        # (encoder v3, decoder v4), vocab and the word-timestamp head and
        # tokenizer. The fp16 `pow` exports (FluidAudio#1242) stay out.
        assert {path.split("/", 1)[0] for path in paths} == {
            "cohere_encoder_v3.mlmodelc", "cohere_decoder_cache_external_v4.mlmodelc", "vocab.json",
            "cohere_alignment_head.mlmodelc", "alignment_tokenizer.json",
        }
        assert "cohere_encoder_v3.mlmodelc/weights/weight.bin" in paths
        assert "cohere_decoder_cache_external_v4.mlmodelc/weights/weight.bin" in paths
        assert "cohere_alignment_head.mlmodelc/weights/weight.bin" in paths
        assert not any(".mlpackage" in path for path in paths)
    assert COHERE2_NANO_NATIVE_ASSET.source_prefix == "q8/"
    assert COHERE2_NATIVE_ASSET.source_prefix == "f16/"
    assert COHERE2_NANO_NATIVE_ASSET.revision == "98f452ae43451bd13c66d9a9ef697f439c5e8a61"
    assert COHERE2_NATIVE_ASSET.revision == "ac0591f6573091690500983ac4645e098f51cecc"
    assert COHERE2_NANO_NATIVE_ASSET.size_bytes == 585_262_001
    assert COHERE2_NATIVE_ASSET.size_bytes == 4_341_786_917


def test_acquire_installs_only_the_requested_asset(storage):
    adapter, client = _adapter(storage)
    result = adapter.execute(_request(1, NANO))
    assert (result.state, result.failure, result.changed) == (ModelState.READY, ModelFailure.NONE, True)
    assert all("/resolve/" + NANO.revision + "/q8/" in url for url in client.urls)
    nano_root = fluid_model_root(storage.active_home, NANO.folder)
    assert (nano_root / "vocab.json").read_bytes() == b"{}"
    assert not fluid_model_root(storage.active_home).exists()
    assert adapter.snapshot(ModelAssetRef(PARAKEET.asset_id, ModelFamily.STT)).state is ModelState.ABSENT
    assert adapter.snapshot(ModelAssetRef(NANO.asset_id, ModelFamily.STT)).verified is True


def test_delete_removes_one_asset_and_keeps_the_others(storage):
    adapter, _ = _adapter(storage)
    for generation, asset in enumerate((PARAKEET, NANO), start=1):
        assert adapter.execute(_request(generation, asset)).state is ModelState.READY
    result = adapter.execute(_request(3, NANO, ModelOperation.DELETE))
    assert (result.state, result.changed) == (ModelState.ABSENT, True)
    assert adapter.snapshot(ModelAssetRef(PARAKEET.asset_id, ModelFamily.STT)).state is ModelState.READY


def test_relocation_moves_every_verified_asset(storage, tmp_path):
    adapter, _ = _adapter(storage)
    for generation, asset in enumerate((PARAKEET, NANO), start=1):
        assert adapter.execute(_request(generation, asset)).state is ModelState.READY
    source_home = storage.active_home
    token = adapter.register_destination(tmp_path / "moved")
    activations = []
    result = adapter.execute_relocation(
        _request(3, PARAKEET, ModelOperation.RELOCATE, token), activate=lambda: activations.append(1),
    )
    assert (result.state, result.failure) == (ModelState.READY, ModelFailure.NONE)
    assert activations == [1]
    assert storage.active_home == (tmp_path / "moved").resolve()
    for asset in (PARAKEET, NANO):
        assert adapter.snapshot(ModelAssetRef(asset.asset_id, ModelFamily.STT)).verified is True
        assert not fluid_model_root(source_home, asset.folder).exists()
    assert not fluid_model_root(storage.active_home, LARGE.folder).exists()


def test_relocation_refuses_a_destination_holding_any_asset_folder(storage, tmp_path):
    adapter, _ = _adapter(storage)
    assert adapter.execute(_request(1, PARAKEET)).state is ModelState.READY
    fluid_model_root(tmp_path / "taken", COHERE2_NATIVE_ASSET.folder).mkdir(parents=True)
    with pytest.raises(ValueError):
        adapter.register_destination(tmp_path / "taken")


def test_source_requests_allow_each_pinned_asset_path_only():
    decoder = next(item for item in COHERE2_NANO_NATIVE_ASSET.inventory
                   if item.path.startswith("cohere_decoder_cache_external_v4.mlmodelc/"))
    nano_url = COHERE2_NANO_NATIVE_ASSET.url(decoder)
    _validate_fluidaudio_request(httpx.Request("GET", nano_url))
    assert "cohere_decoder_cache_external_v4.mlmodelc" in nano_url
    unpinned = nano_url.replace("cohere_decoder_cache_external_v4.mlmodelc", "cohere_decoder_cache_external_v3.mlmodelc")
    with pytest.raises(RuntimeError):
        _validate_fluidaudio_request(httpx.Request("GET", unpinned))
    other_revision = nano_url.replace(COHERE2_NANO_NATIVE_ASSET.revision, "main")
    with pytest.raises(RuntimeError):
        _validate_fluidaudio_request(httpx.Request("GET", other_revision))


def test_install_holding_the_pow_exports_is_replaced_by_the_next_download(storage, monkeypatch):
    """An install from the earlier pins (fp16 `pow` exports, FluidAudio#1242)
    reads as not downloaded, and acquiring replaces the whole folder, so the
    old graphs never stay beside the re-exports."""
    from whisperstream import macos_stt_manager

    adapter, _ = _adapter(storage)
    nano_root = fluid_model_root(storage.active_home, NANO.folder)
    old_files = {
        "cohere_encoder.mlmodelc/model.mil": b"pow-encoder",
        "cohere_decoder_cache_external_v3.mlmodelc/model.mil": b"pow-decoder",
        "vocab.json": b"{}",
    }
    for relative, body in old_files.items():
        (nano_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (nano_root / relative).write_bytes(body)

    nano_ref = ModelAssetRef(NANO.asset_id, ModelFamily.STT)
    assert adapter.snapshot(nano_ref).state is ModelState.PARTIAL
    monkeypatch.setattr("whisperstream.macos_model_lifecycle.native_stt_asset_for_model", lambda _m: NANO)
    monkeypatch.setattr(macos_stt_manager, "macos_native_model_root", lambda _m: nano_root)
    assert macos_stt_manager.macos_native_model_present(ModelId.COHERE_TRANSCRIBE_2_NANO_INT8) is False

    result = adapter.execute(_request(1, NANO))
    assert (result.state, result.failure, result.changed) == (ModelState.READY, ModelFailure.NONE, True)
    assert not (nano_root / "cohere_encoder.mlmodelc").exists()
    assert not (nano_root / "cohere_decoder_cache_external_v3.mlmodelc").exists()
    assert (nano_root / "cohere_encoder_v3.mlmodelc/model.mil").read_bytes() == b"nano-encoder"
    assert macos_stt_manager.macos_native_model_present(ModelId.COHERE_TRANSCRIBE_2_NANO_INT8) is True


def _write(root: Path, files: dict[str, bytes]) -> None:
    for relative, body in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(body)


def test_install_missing_the_alignment_files_reads_as_not_downloaded(storage, monkeypatch):
    """A folder from the text-only pin (no word-timestamp head or tokenizer)
    is not a usable install: the worker requires both while timestamps are on."""
    from whisperstream import macos_stt_manager

    adapter, _ = _adapter(storage)
    nano_root = fluid_model_root(storage.active_home, NANO.folder)
    _write(nano_root, {k: v for k, v in NANO_FILES.items() if k not in ALIGNMENT_FILES})

    assert adapter.snapshot(ModelAssetRef(NANO.asset_id, ModelFamily.STT)).state is ModelState.PARTIAL
    monkeypatch.setattr("whisperstream.macos_model_lifecycle.native_stt_asset_for_model", lambda _m: NANO)
    monkeypatch.setattr(macos_stt_manager, "macos_native_model_root", lambda _m: nano_root)
    assert macos_stt_manager.macos_native_model_present(ModelId.COHERE_TRANSCRIBE_2_NANO_INT8) is False

    (nano_root / ALIGNMENT_FILES[1]).write_bytes(NANO_FILES[ALIGNMENT_FILES[1]])
    assert macos_stt_manager.macos_native_model_present(ModelId.COHERE_TRANSCRIBE_2_NANO_INT8) is False


def test_acquire_downloads_only_files_the_folder_lacks(storage):
    """Files already present with the pinned digest are kept; a stale one is replaced."""
    adapter, client = _adapter(storage)
    nano_root = fluid_model_root(storage.active_home, NANO.folder)
    present = {k: v for k, v in NANO_FILES.items() if k not in ALIGNMENT_FILES}
    present["vocab.json"] = b"stale"
    _write(nano_root, present)

    progress = []
    result = adapter.execute(_request(1, NANO), on_progress=lambda p: progress.append(p.completed_bytes))
    assert (result.state, result.failure, result.changed) == (ModelState.READY, ModelFailure.NONE, True)
    fetched = sorted(url.rsplit("/q8/", 1)[1] for url in client.urls)
    assert fetched == sorted([*ALIGNMENT_FILES, "vocab.json"])
    assert (nano_root / "vocab.json").read_bytes() == b"{}"
    assert adapter.snapshot(ModelAssetRef(NANO.asset_id, ModelFamily.STT)).verified is True
    assert progress[-1] == NANO.size_bytes
