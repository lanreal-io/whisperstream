"""Darwin owner for the verified FluidAudio CoreML speech model lifecycle.

The shared contract sees logical assets, generations, progress, and opaque
tokens only. This module alone owns the FluidAudio cache layout, pinned public
artifact URLs, backend-private storage selection, staging paths, and cleanup.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import shutil
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

import httpx

from .atomic_io import atomic_write_json
from .model_downloader import (
    DownloadCancelled,
    copy_tree_with_progress,
    download_file_with_sha256,
)
from .model_lifecycle_contract import (
    ModelAssetRef,
    ModelFailure,
    ModelFamily,
    ModelLifecycleAdapter,
    ModelOperation,
    ModelOperationRequest,
    ModelOperationResult,
    ModelProgress,
    ModelSnapshot,
    ModelState,
    ProgressCallback,
)


class _CleanupFailure(OSError):
    """An exact lifecycle-owned staging/backup cleanup did not complete."""


class _ActivationFailure(OSError):
    """The relocated model could not replace the live worker generation."""


class _ClientFactoryFailure(Exception):
    """The pinned public model source client could not be constructed."""


def _remove_tree(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise _CleanupFailure("model lifecycle cleanup failed") from exc


MACOS_FLUIDAUDIO_ASSET_ID = "nemo-parakeet-tdt-0.6b-v3"
FLUIDAUDIO_MODEL_REPOSITORY = "FluidInference/parakeet-tdt-0.6b-v3-coreml"
FLUIDAUDIO_MODEL_REVISION = "aed02740059203c4a87495924f685de3722ae9ce"
_FLUIDAUDIO_MODEL_FOLDER = "parakeet-tdt-0.6b-v3"


@dataclass(frozen=True)
class MacosModelArtifact:
    path: str
    size: int
    sha256: str

    def __post_init__(self) -> None:
        relative = Path(self.path)
        if (
            not self.path
            or relative.is_absolute()
            or ".." in relative.parts
            or self.size < 0
            or len(self.sha256) != 64
        ):
            raise ValueError("invalid model artifact metadata")


# Reviewed public inventory from mac-stt-loop Unit 01 evidence. The resolved
# Hugging Face revision, byte counts, and digests are immutable acquisition
# inputs. Do not replace them with FluidAudio's moving `main` downloader.
FLUIDAUDIO_MODEL_INVENTORY = (
    MacosModelArtifact("Decoder.mlmodelc/analytics/coremldata.bin", 243, "4238c4e81ecd0dc94bd7dfbb60f7e2cc824107c1ffe0387b8607b72833dba350"),
    MacosModelArtifact("Decoder.mlmodelc/coremldata.bin", 554, "18647af085d87bd8f3121c8a9b4d4564c1ede038dab63d295b4e745cf2d7fb99"),
    MacosModelArtifact("Decoder.mlmodelc/metadata.json", 3427, "a39e93cd8371b8ded92635c7804fcd0590f0d1dd9415c6d19a0484be073077d9"),
    MacosModelArtifact("Decoder.mlmodelc/model.mil", 13110, "ef2a0a281695398a62fde86ac269c68f73d5b578d7ed3b31f2ba91a2d1ea1f35"),
    MacosModelArtifact("Decoder.mlmodelc/weights/weight.bin", 23604992, "48adf0f0d47c406c8253d4f7fef967436a39da14f5a65e66d5a4b407be355d41"),
    MacosModelArtifact("Encoder.mlmodelc/analytics/coremldata.bin", 243, "42e638870d73f26b332918a3496ce36793fbb413a81cbd3d16ba01328637a105"),
    MacosModelArtifact("Encoder.mlmodelc/coremldata.bin", 485, "d48034a167a82e88fc3df64f60af963ab3983538271175b8319e7d5720a0fb86"),
    MacosModelArtifact("Encoder.mlmodelc/metadata.json", 2921, "da24da9cca943fb29d7fa8e376d57fca7cb3aa08ca51b956b0b0e56813f087e9"),
    MacosModelArtifact("Encoder.mlmodelc/model.mil", 959769, "ed7b19156ca29fa7dfd6891deb9fda4b0e8893f68597c985d135736546a43808"),
    MacosModelArtifact("Encoder.mlmodelc/weights/weight.bin", 445187200, "e2020f323703477a5b21d7c2d282c403e371afb5962e79877e3033e73ba6f421"),
    MacosModelArtifact("JointDecisionv3.mlmodelc/analytics/coremldata.bin", 243, "26def4bf73dd56d29dee21c8ef97cb8969e62f6120ed1adc91e46828e2737b6c"),
    MacosModelArtifact("JointDecisionv3.mlmodelc/coremldata.bin", 521, "f5fc08b741400f0088492c9e839418b1e18522f19cba28d361dd030c5f398342"),
    MacosModelArtifact("JointDecisionv3.mlmodelc/metadata.json", 3453, "d9307211b9a37e0f0ac260c7660b1571a3de25841035cfdf9b58fd40425f890f"),
    MacosModelArtifact("JointDecisionv3.mlmodelc/model.mil", 11775, "be60732943389a047175111a83f8839f3eb39d4803adafa828a0871b2f39818d"),
    MacosModelArtifact("JointDecisionv3.mlmodelc/weights/weight.bin", 12642764, "4e0e63d840032f7f07ddb1d64446051166281e5491bf22da8a945c41f6eedb3e"),
    MacosModelArtifact("Preprocessor.mlmodelc/analytics/coremldata.bin", 243, "c9beeb989c8d66f8be11df59bc6df277ec76cee404f6865b46243835ef562f6d"),
    MacosModelArtifact("Preprocessor.mlmodelc/coremldata.bin", 486, "dbde3f2300842c1fd51ef3ff948a0bcffe65ffd2dca10707f2509f32c1d65b1d"),
    MacosModelArtifact("Preprocessor.mlmodelc/metadata.json", 2841, "2a98699e22d279dd37fa1d238aeb1c6db1df0d6fad687775324157689d8f3acf"),
    MacosModelArtifact("Preprocessor.mlmodelc/model.mil", 28181, "4b8518a956450fec57f06c2a21bdffc26973f7f1fa6842fb38fe917f896b6b93"),
    MacosModelArtifact("Preprocessor.mlmodelc/weights/weight.bin", 491072, "129b76e3aeafa8afa3ea76d995b964b145fe83700d579f6ff42c4c38fa0968ea"),
    MacosModelArtifact("config.json", 2, "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"),
    MacosModelArtifact("parakeet_v3_vocab.json", 151122, "7ec60e05f1b24480736ec0eed40900f4626bce1fa9a60fd700ec7e2a59198735"),
    MacosModelArtifact("parakeet_vocab.json", 151122, "7ec60e05f1b24480736ec0eed40900f4626bce1fa9a60fd700ec7e2a59198735"),
)


# Cohere Transcribe 2 Nano (q8: INT8 encoder + FP16 decoder) and Transcribe 2
# (f16; its weights do not survive INT8) as FluidInference's CoreML exports of
# the official CohereLabs Apache-2.0 weights, pinned for FluidAudio 0.18.6.
# Only the compiled models FluidAudio loads are fetched; the repo's .mlpackage
# sources are not. Each sha256 was verified against the Hugging Face LFS oid.
COHERE2_NANO_COREML_ASSET_ID = "fluidaudio-cohere-transcribe-2.0-nano-coreml-q8"
COHERE2_NANO_COREML_REPOSITORY = "FluidInference/cohere-transcribe-2.0-nano-coreml"
COHERE2_NANO_COREML_REVISION = "e662d2c9cf781c4a6303f023d99999e8acfcbe87"
COHERE2_NANO_COREML_INVENTORY = (
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/analytics/coremldata.bin", 243, "59e1059c7766ca10b1bb9117628781d57bbce5109e99dd43a8bef008ddcc62ad"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/coremldata.bin", 1127, "4aee9019bf9be03b38543480feb7a76e01a415762bd96474f8f2f591705dd277"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/metadata.json", 8727, "2b0cea92a591f7870656c67c443da500fd7fcaae1cdb9988f09d077533e8cf45"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/model.mil", 198499, "664cb97f69c9385d15f3fec2d14dea3fb67bd0d69fed42cbcc83d88182a34d4f"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/weights/weight.bin", 167981120, "466109cd7329c4c821a9dcd6fe100280aa07a64c7f2882a40788243d6403417f"),
    MacosModelArtifact("cohere_encoder.mlmodelc/analytics/coremldata.bin", 243, "c150fc09c261bf8463ba41155267c03c19dbf2be7312077f32c618e26aee574d"),
    MacosModelArtifact("cohere_encoder.mlmodelc/coremldata.bin", 540, "576fc238202d7677759121887a2fc97c904a330cafc08d40dbf77b4d83608769"),
    MacosModelArtifact("cohere_encoder.mlmodelc/metadata.json", 2869, "f8514a5765b65fcb6851df62365d1d93b1f2399b587834039532d6e4bf3ee5de"),
    MacosModelArtifact("cohere_encoder.mlmodelc/model.mil", 1301280, "2b6bcd7b39131ff3b87268781fdcaa14a8c13cef2fd6cb8b48500e23be20c5b8"),
    MacosModelArtifact("cohere_encoder.mlmodelc/weights/weight.bin", 359977728, "6c7432dab450c7ada136c3b7efaceaac68cbddfba32c0cf664b07e79c8229475"),
    MacosModelArtifact("vocab.json", 322131, "43439bf10b6818ed8df748a119abd0c8bd8d4d783baf5fa470d3a16903311076"),
)
COHERE2_COREML_ASSET_ID = "fluidaudio-cohere-transcribe-2.0-coreml-f16"
COHERE2_COREML_REPOSITORY = "FluidInference/cohere-transcribe-2.0-coreml"
COHERE2_COREML_REVISION = "3e9a4f2e3a86282173b26554533434beae79d29e"
COHERE2_COREML_INVENTORY = (
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/analytics/coremldata.bin", 243, "ceee88110bdce7450ccb21e0f7286af986c5acb8f6e7721488776845c14e947f"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/coremldata.bin", 1623, "d9a0aa9779e24b34c2ea1b26b6dd64aad71794c0f5ae46ddc7e7f212e601555d"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/metadata.json", 13820, "b6129b912736a3bdfe623f6250a867bdf6f195b462bbcbdd73dcc5ca61738fc5"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/model.mil", 384935, "55ba0e3730db1446d0fe64ec5bebc6e747acb13643ef199c10b97399cd9b588e"),
    MacosModelArtifact("cohere_decoder_cache_external_v3.mlmodelc/weights/weight.bin", 302232128, "d71006f19f7e9cd97f866df295583a691e7613a2de032f30d108628291e433b0"),
    MacosModelArtifact("cohere_encoder.mlmodelc/analytics/coremldata.bin", 243, "36d7fd4ffdf65c7ce919526544c90c3f3676b511b2bc64fd28105de67568f1d2"),
    MacosModelArtifact("cohere_encoder.mlmodelc/coremldata.bin", 540, "fa871747683994d31cb6458a4a0a3628a33cf24ce6d8dedc61475d2d63d2f1e3"),
    MacosModelArtifact("cohere_encoder.mlmodelc/metadata.json", 2813, "f51096fb5eac61672ab66a69614ec5eef7f1b31ce706b42f40f61d44e1df08c9"),
    MacosModelArtifact("cohere_encoder.mlmodelc/model.mil", 2321010, "2d40435845772c5c5295200276528a98d0e86517376208648fd9e43792c91953"),
    MacosModelArtifact("cohere_encoder.mlmodelc/weights/weight.bin", 3949896320, "60d281eac35b82692881902d0bdb6cb2eeadd0ccd9d56268f69a350f764fac25"),
    MacosModelArtifact("vocab.json", 322131, "43439bf10b6818ed8df748a119abd0c8bd8d4d783baf5fa470d3a16903311076"),
)


@dataclass(frozen=True)
class MacosNativeSttAsset:
    """One pinned FluidAudio CoreML model and where the Mac worker loads it."""

    asset_id: str
    model_id: str  # The shared logical ModelId value the picker and config use.
    repository: str
    revision: str
    source_prefix: str  # Repository subfolder holding the files, e.g. "q8/".
    folder: str  # Folder under FluidAudio/Models; the native worker's contract.
    inventory: tuple[MacosModelArtifact, ...]

    def url(self, item: MacosModelArtifact) -> str:
        encoded = quote(self.source_prefix + item.path, safe="/")
        return f"https://huggingface.co/{self.repository}/resolve/{self.revision}/{encoded}"

    @property
    def size_bytes(self) -> int:
        return sum(item.size for item in self.inventory)


PARAKEET_V3_NATIVE_ASSET = MacosNativeSttAsset(
    MACOS_FLUIDAUDIO_ASSET_ID, "nemo-parakeet-tdt-0.6b-v3", FLUIDAUDIO_MODEL_REPOSITORY,
    FLUIDAUDIO_MODEL_REVISION, "", _FLUIDAUDIO_MODEL_FOLDER, FLUIDAUDIO_MODEL_INVENTORY,
)
COHERE2_NANO_NATIVE_ASSET = MacosNativeSttAsset(
    COHERE2_NANO_COREML_ASSET_ID, "cohere-transcribe-2-nano-int8", COHERE2_NANO_COREML_REPOSITORY,
    COHERE2_NANO_COREML_REVISION, "q8/", "cohere-transcribe-2.0-nano-coreml", COHERE2_NANO_COREML_INVENTORY,
)
COHERE2_NATIVE_ASSET = MacosNativeSttAsset(
    COHERE2_COREML_ASSET_ID, "cohere-transcribe-2-int8", COHERE2_COREML_REPOSITORY,
    COHERE2_COREML_REVISION, "f16/", "cohere-transcribe-2.0-coreml", COHERE2_COREML_INVENTORY,
)
MACOS_NATIVE_STT_ASSETS = (PARAKEET_V3_NATIVE_ASSET, COHERE2_NANO_NATIVE_ASSET, COHERE2_NATIVE_ASSET)


def native_stt_asset_for_model(model_id: object) -> MacosNativeSttAsset | None:
    """The FluidAudio asset that serves a logical STT ModelId on Mac, if any.

    Other Mac STT models (Parakeet v2, Qwen, Transcribe 1) use the shared
    registry ONNX files and the sherpa workers, as on Windows.
    """
    value = getattr(model_id, "value", model_id)
    return next((asset for asset in MACOS_NATIVE_STT_ASSETS if asset.model_id == value), None)


_FLUIDAUDIO_CDN_HOSTS = frozenset({
    "us.aws.cdn.hf.co",
    "cas-bridge.xethub.hf.co",
    "cdn-lfs.huggingface.co",
    "cdn-lfs-us-1.huggingface.co",
    "cdn-lfs-eu-1.huggingface.co",
})


def _validate_fluidaudio_request(request: httpx.Request) -> None:
    """Keep the native artifact source independent of registry edition policy."""
    url = request.url
    if (
        request.method != "GET"
        or url.scheme != "https"
        or url.port not in (None, 443)
        or url.userinfo
        or "authorization" in request.headers
        or "cookie" in request.headers
    ):
        raise RuntimeError("FluidAudio model source request is not allowed")
    if url.host in _FLUIDAUDIO_CDN_HOSTS:
        return
    if url.host == "huggingface.co":
        # HF may redirect small files to its resolve-cache endpoint. Both
        # forms still name the exact reviewed repository, revision and file.
        for asset in MACOS_NATIVE_STT_ASSETS:
            prefixes = (
                f"/{asset.repository}/resolve/{asset.revision}/{asset.source_prefix}",
                f"/api/resolve-cache/models/{asset.repository}/{asset.revision}/{asset.source_prefix}",
            )
            if any(
                url.path == prefix + item.path
                for prefix in prefixes
                for item in asset.inventory
            ):
                return
    raise RuntimeError("FluidAudio model source request is not allowed")


def _new_fluidaudio_http_client() -> httpx.Client:
    # This existing native source is not the registry's HF fallback. Keep its
    # pinned acquisition usable without enabling public registry providers.
    return httpx.Client(
        timeout=httpx.Timeout(connect=30.0, read=60.0, write=None, pool=None),
        follow_redirects=True,
        event_hooks={"request": [_validate_fluidaudio_request]},
    )


def fluid_models_dir(home: Path) -> Path:
    return Path(home) / "Library" / "Application Support" / "FluidAudio" / "Models"


def fluid_model_root(home: Path, folder: str = _FLUIDAUDIO_MODEL_FOLDER) -> Path:
    return fluid_models_dir(home) / folder


def _default_home() -> Path:
    value = os.environ.get("CFFIXED_USER_HOME", "").strip() or os.environ.get(
        "HOME", ""
    ).strip()
    if not value:
        raise RuntimeError("macOS model storage requires a user home")
    return Path(value).expanduser().resolve()


class MacosModelStorage:
    """Persist one backend-private FluidAudio home behind opaque tokens."""

    def __init__(self, *, default_home: Path, state_path: Path) -> None:
        self.default_home = Path(default_home).expanduser().resolve()
        self.state_path = Path(state_path)
        self._destinations: dict[str, Path] = {}
        self._active_home = self.default_home
        self._active_token = "macos-storage-default"
        self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            if payload.get("schema_version") != 1:
                return
            raw_home = payload.get("active_home")
            raw_token = payload.get("active_token")
            if isinstance(raw_home, str) and isinstance(raw_token, str) and raw_token:
                self._active_home = Path(raw_home).expanduser().resolve()
                self._active_token = raw_token
                self._destinations[raw_token] = self._active_home
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return

    @property
    def active_home(self) -> Path:
        return self._active_home

    @property
    def active_token(self) -> str:
        return self._active_token

    @property
    def active_model_root(self) -> Path:
        return fluid_model_root(self._active_home)

    def model_root(self, asset: MacosNativeSttAsset) -> Path:
        return fluid_model_root(self._active_home, asset.folder)

    def worker_environment(self) -> dict[str, str]:
        home = str(self._active_home)
        return {"HOME": home, "CFFIXED_USER_HOME": home}

    def register_destination(self, destination_home: Path) -> str:
        destination = Path(destination_home).expanduser().resolve()
        self._validate_destination(destination)
        if destination == self._active_home:
            return self._active_token
        token = f"macos-storage-{secrets.token_hex(12)}"
        self._destinations[token] = destination
        return token

    def _validate_destination(self, destination: Path) -> None:
        current = self._active_home
        if destination == current:
            return
        if current in destination.parents or destination in current.parents:
            raise ValueError("model storage destinations cannot be nested")
        if any(fluid_model_root(destination, asset.folder).exists() for asset in MACOS_NATIVE_STT_ASSETS):
            raise ValueError("model storage destination is occupied")

    def resolve_destination(self, token: str) -> Path | None:
        if token == self._active_token:
            return self._active_home
        destination = self._destinations.get(token)
        if destination is not None:
            return destination
        if not token.startswith("macos-native:"):
            return None
        from .history_security_contract import FileWorkflowKind
        from .macos_history_security import MacosNativeSelectionRegistry

        native = MacosNativeSelectionRegistry().consume(
            token,
            expected_kind=FileWorkflowKind.SELECT_MODEL_STORAGE,
        )
        if native is None:
            return None
        destination = Path(native.path).expanduser().resolve()
        self._validate_destination(destination)
        self._destinations[token] = destination
        return destination

    def release_destination(self, token: str) -> None:
        if token != self._active_token:
            self._destinations.pop(token, None)
            if token.startswith("macos-native:"):
                from .macos_history_security import MacosNativeSelectionRegistry

                try:
                    MacosNativeSelectionRegistry().discard([token])
                except OSError:
                    # The process-local destination is already gone. A corrupt
                    # or inaccessible registry remains fail-closed and must not
                    # turn a typed terminal result into an unhandled exception.
                    pass

    def commit(self, token: str) -> None:
        destination = self.resolve_destination(token)
        if destination is None:
            raise ValueError("unknown storage token")
        self._commit_location(token, destination)

    def _commit_location(self, token: str, destination: Path) -> None:
        payload = {
            "schema_version": 1,
            "active_token": token,
            "active_home": str(destination),
        }
        atomic_write_json(self.state_path, payload)
        self._active_token = token
        self._active_home = destination

    def restore(self, token: str, destination_home: Path) -> None:
        destination = Path(destination_home).expanduser().resolve()
        self._destinations[token] = destination
        self._commit_location(token, destination)


def create_macos_model_storage() -> MacosModelStorage:
    from .config_manager import get_app_dir

    return MacosModelStorage(
        default_home=_default_home(),
        state_path=get_app_dir() / "macos-model-storage-v1.json",
    )


class MacosModelLifecycleAdapter:
    """Verified acquisition and transactional storage for the Mac STT assets.

    Each FluidAudio CoreML model is one asset in its own folder of a single
    backend-private FluidAudio home. Acquire, verify and delete act on one
    asset; relocation moves every verified asset together, since the worker
    reads them all from that one home.
    """

    # The Parakeet asset id doubles as the "Darwin native lifecycle" marker
    # that the server composition checks; see stt_asset_for_model for others.
    stt_asset_id = MACOS_FLUIDAUDIO_ASSET_ID

    def __init__(
        self,
        *,
        storage: MacosModelStorage | None = None,
        inventory: Iterable[MacosModelArtifact] = FLUIDAUDIO_MODEL_INVENTORY,
        client_factory: Callable[[], httpx.Client] = _new_fluidaudio_http_client,
        assets: Iterable[MacosNativeSttAsset] | None = None,
    ) -> None:
        self.storage = storage or create_macos_model_storage()
        if assets is None:
            parakeet = replace(PARAKEET_V3_NATIVE_ASSET, inventory=tuple(inventory))
            assets = (parakeet, *MACOS_NATIVE_STT_ASSETS[1:])
        self._assets = {asset.asset_id: asset for asset in assets}
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._active_generation: int | None = None
        self._active_request: ModelOperationRequest | None = None
        self._cancel_event: threading.Event | None = None

    @property
    def active_generation(self) -> int | None:
        with self._lock:
            return self._active_generation

    def register_destination(self, destination_home: Path | str) -> str:
        return self.storage.register_destination(Path(destination_home))

    def stt_asset_for_model(self, model_id: object) -> str | None:
        """Asset id that owns a logical STT ModelId on Mac, else None."""
        asset = native_stt_asset_for_model(model_id)
        return asset.asset_id if asset is not None and asset.asset_id in self._assets else None

    def asset_size_bytes(self, asset_id: str) -> int:
        asset = self._assets.get(asset_id)
        return asset.size_bytes if asset is not None else 0

    def _spec(self, asset: ModelAssetRef) -> MacosNativeSttAsset | None:
        if asset.family is not ModelFamily.STT:
            return None
        return self._assets.get(asset.asset_id)

    def _supported(self, asset: ModelAssetRef) -> bool:
        return self._spec(asset) is not None

    def _root(self, spec: MacosNativeSttAsset, home: Path | None = None) -> Path:
        return fluid_model_root(self.storage.active_home if home is None else home, spec.folder)

    @staticmethod
    def _verified(
        root: Path, inventory: Iterable[MacosModelArtifact]
    ) -> tuple[ModelState, bool]:
        if not root.exists():
            return ModelState.ABSENT, False
        saw_entry = False
        try:
            for item in inventory:
                path = root / item.path
                if not path.is_file():
                    return ModelState.PARTIAL, False
                saw_entry = True
                if path.stat().st_size != item.size:
                    return ModelState.CORRUPT, False
                digest = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != item.sha256:
                    return ModelState.CORRUPT, False
        except (OSError, PermissionError):
            return ModelState.CORRUPT, False
        return (ModelState.READY, True) if saw_entry else (ModelState.PARTIAL, False)

    def _state(self, spec: MacosNativeSttAsset) -> ModelState:
        return self._verified(self._root(spec), spec.inventory)[0]

    def snapshot(self, asset: ModelAssetRef) -> ModelSnapshot:
        spec = self._spec(asset)
        if spec is None:
            return ModelSnapshot(asset=asset, state=ModelState.UNAVAILABLE)
        with self._lock:
            active = self._active_generation
            active_request = self._active_request
        if active_request is not None and active_request.asset == asset:
            return ModelSnapshot(
                asset=asset,
                state=ModelState.BUSY,
                operation_generation=active,
            )
        state, verified = self._verified(self._root(spec), spec.inventory)
        return ModelSnapshot(
            asset=asset,
            state=state,
            location_token=(self.storage.active_token if state is ModelState.READY else None),
            verified=verified,
        )

    def execute(
        self,
        request: ModelOperationRequest,
        on_progress: ProgressCallback | None = None,
    ) -> ModelOperationResult:
        return self._execute(request, on_progress=on_progress)

    def execute_relocation(
        self,
        request: ModelOperationRequest,
        *,
        on_progress: ProgressCallback | None = None,
        activate: Callable[[], None],
    ) -> ModelOperationResult:
        """Relocate while retaining the verified source through live activation."""

        if request.operation is not ModelOperation.RELOCATE:
            return self._result(request, ModelState.UNAVAILABLE, ModelFailure.UNSUPPORTED)
        return self._execute(
            request,
            on_progress=on_progress,
            activation_callback=activate,
        )

    def _execute(
        self,
        request: ModelOperationRequest,
        *,
        on_progress: ProgressCallback | None = None,
        activation_callback: Callable[[], None] | None = None,
    ) -> ModelOperationResult:
        spec = self._spec(request.asset)
        if spec is None:
            return self._result(request, ModelState.UNAVAILABLE, ModelFailure.UNSUPPORTED)
        if request.operation is ModelOperation.VERIFY:
            snapshot = self.snapshot(request.asset)
            failure = (
                ModelFailure.INTEGRITY
                if snapshot.state in {ModelState.CORRUPT, ModelState.PARTIAL}
                else ModelFailure.NONE
            )
            return self._result(request, snapshot.state, failure)
        if request.operation not in {
            ModelOperation.ACQUIRE,
            ModelOperation.RELOCATE,
            ModelOperation.DELETE,
        }:
            return self._result(request, ModelState.UNAVAILABLE, ModelFailure.UNSUPPORTED)

        event = threading.Event()
        with self._lock:
            if self._active_generation is not None:
                if request.operation is ModelOperation.RELOCATE:
                    assert request.destination_token is not None
                    self.storage.release_destination(request.destination_token)
                return self._result(request, ModelState.BUSY, ModelFailure.BUSY)
            self._active_generation = request.generation
            self._active_request = request
            self._cancel_event = event

        def reporter(total: int) -> Callable[[int], None]:
            def report(completed: int) -> None:
                if on_progress is not None:
                    on_progress(
                        ModelProgress(
                            request.generation,
                            request.asset,
                            min(completed, total),
                            total,
                        )
                    )
            return report

        try:
            if request.operation is ModelOperation.ACQUIRE:
                state, changed = self._acquire(
                    spec, request.generation, event, reporter(spec.size_bytes)
                )
            elif request.operation is ModelOperation.RELOCATE:
                assert request.destination_token is not None
                state, changed = self._relocate(
                    spec,
                    request.generation,
                    request.destination_token,
                    event,
                    reporter,
                    activation_callback,
                )
            else:
                state, changed = self._delete(spec)
            return self._result(request, state, changed=changed)
        except DownloadCancelled:
            return self._result(request, self._state(spec), ModelFailure.CANCELLED)
        except _CleanupFailure:
            failure = ModelFailure.CLEANUP
        except _ClientFactoryFailure:
            failure = ModelFailure.SOURCE_UNAVAILABLE
        except _ActivationFailure:
            failure = ModelFailure.IO
        except PermissionError:
            failure = ModelFailure.PERMISSION
        except httpx.TransportError:
            failure = ModelFailure.NETWORK
        except httpx.HTTPStatusError:
            failure = ModelFailure.SOURCE_UNAVAILABLE
        except ValueError:
            failure = ModelFailure.DESTINATION_UNAVAILABLE
        except FileExistsError:
            failure = ModelFailure.DESTINATION_UNAVAILABLE
        except OSError as exc:
            failure = ModelFailure.NO_SPACE if exc.errno == errno.ENOSPC else ModelFailure.IO
        except RuntimeError:
            failure = ModelFailure.INTEGRITY
        except Exception:
            failure = ModelFailure.SOURCE_UNAVAILABLE
        finally:
            if request.operation is ModelOperation.RELOCATE:
                assert request.destination_token is not None
                self.storage.release_destination(request.destination_token)
            with self._lock:
                self._active_generation = None
                self._active_request = None
                self._cancel_event = None
        return self._result(request, self._state(spec), failure)

    def _acquire(
        self,
        spec: MacosNativeSttAsset,
        generation: int,
        cancel_event: threading.Event,
        report: Callable[[int], None],
    ) -> tuple[ModelState, bool]:
        root = self._root(spec)
        if self._verified(root, spec.inventory) == (ModelState.READY, True):
            return ModelState.READY, False
        staging = root.parent / f".{root.name}.staging-{generation}"
        backup = root.parent / f".{root.name}.replaced-{generation}"
        _remove_tree(staging)
        _remove_tree(backup)
        staging.mkdir(parents=True, exist_ok=False)
        completed = 0
        client = None
        try:
            try:
                client = self._client_factory()
            except Exception as exc:  # noqa: BLE001 - content-free typed boundary
                raise _ClientFactoryFailure("model source client unavailable") from exc
            for item in spec.inventory:
                if cancel_event.is_set():
                    raise DownloadCancelled("macOS model acquisition cancelled")
                destination = staging / item.path
                destination.parent.mkdir(parents=True, exist_ok=True)

                def on_chunk(size: int) -> None:
                    nonlocal completed
                    completed += size
                    report(completed)

                download_file_with_sha256(
                    client,
                    spec.url(item),
                    destination,
                    item.sha256,
                    on_chunk,
                    cancel_event,
                )
                if destination.stat().st_size != item.size:
                    raise RuntimeError("model artifact size mismatch")
            if self._verified(staging, spec.inventory) != (ModelState.READY, True):
                raise RuntimeError("model staging inventory failed")
            if root.exists():
                os.replace(root, backup)
            try:
                os.replace(staging, root)
            except BaseException:
                if backup.exists() and not root.exists():
                    os.replace(backup, root)
                raise
            _remove_tree(backup)
            report(spec.size_bytes)
            return ModelState.READY, True
        finally:
            close_failure: Exception | None = None
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:  # noqa: BLE001 - cleanup still must continue
                    close_failure = exc

            cleanup_failure: _CleanupFailure | None = None
            try:
                _remove_tree(staging)
            except _CleanupFailure as exc:
                cleanup_failure = exc
            try:
                if backup.exists() and not root.exists():
                    try:
                        os.replace(backup, root)
                    except OSError as exc:
                        raise _CleanupFailure("model backup restore failed") from exc
                else:
                    _remove_tree(backup)
            except _CleanupFailure as exc:
                cleanup_failure = cleanup_failure or exc
            if cleanup_failure is not None:
                raise cleanup_failure
            if close_failure is not None:
                raise _CleanupFailure("model source client cleanup failed") from close_failure

    def _relocate(
        self,
        spec: MacosNativeSttAsset,
        generation: int,
        token: str,
        cancel_event: threading.Event,
        reporter: Callable[[int], Callable[[int], None]],
        activation_callback: Callable[[], None] | None,
    ) -> tuple[ModelState, bool]:
        destination_home = self.storage.resolve_destination(token)
        if destination_home is None:
            raise ValueError("unknown destination token")
        source_home = self.storage.active_home
        source_token = self.storage.active_token
        if destination_home == source_home:
            return self._state(spec), False
        if self._verified(self._root(spec), spec.inventory) != (ModelState.READY, True):
            raise RuntimeError("source model is not verified")
        # Every verified asset moves with the home; unverified leftovers stay.
        moving = [
            asset for asset in self._assets.values()
            if self._verified(self._root(asset), asset.inventory) == (ModelState.READY, True)
        ]
        total = sum(asset.size_bytes for asset in moving)
        report = reporter(total)
        completed = 0

        def on_bytes(size: int) -> None:
            nonlocal completed
            completed += size
            report(completed)

        stagings = {
            asset.asset_id: self._root(asset, destination_home).parent
            / f".{asset.folder}.staging-{generation}"
            for asset in moving
        }
        reserved: list[Path] = []
        try:
            for asset in moving:
                staging = stagings[asset.asset_id]
                _remove_tree(staging)
                copy_tree_with_progress(
                    self._root(asset),
                    staging,
                    on_bytes=on_bytes,
                    cancel_event=cancel_event,
                    cancel_message="macOS model relocation cancelled",
                )
                if self._verified(staging, asset.inventory) != (ModelState.READY, True):
                    raise RuntimeError("relocation staging inventory failed")
            fluid_models_dir(destination_home).mkdir(parents=True, exist_ok=True)
            # Atomically reserve each exact target. Never replace an occupied
            # tree, including one created after picker validation.
            try:
                for asset in moving:
                    final = self._root(asset, destination_home)
                    final.mkdir(exist_ok=False)
                    reserved.append(final)
                    staging = stagings[asset.asset_id]
                    for child in staging.iterdir():
                        os.replace(child, final / child.name)
                    staging.rmdir()
                self.storage.commit(token)
            except BaseException:
                # Remove only the exact trees this generation reserved. A
                # FileExistsError means another owner won the race, so its
                # tree must remain byte-for-byte untouched.
                for final in reserved:
                    _remove_tree(final)
                raise
            if activation_callback is not None:
                try:
                    activation_callback()
                except Exception as exc:  # noqa: BLE001 - mapped without detail
                    for final in reserved:
                        _remove_tree(final)
                    self.storage.restore(source_token, source_home)
                    try:
                        activation_callback()
                    except Exception as restore_exc:  # noqa: BLE001 - exact source remains
                        raise _ActivationFailure(
                            "model activation and source restore failed"
                        ) from restore_exc
                    raise _ActivationFailure("model activation failed") from exc
            for asset in moving:
                _remove_tree(self._root(asset, source_home))
            report(total)
            return ModelState.READY, True
        finally:
            for staging in stagings.values():
                _remove_tree(staging)

    def _delete(self, spec: MacosNativeSttAsset) -> tuple[ModelState, bool]:
        root = self._root(spec)
        changed = root.exists()
        if changed:
            shutil.rmtree(root, ignore_errors=False)
        return ModelState.ABSENT, changed

    def cancel(self, generation: int) -> ModelOperationResult:
        with self._lock:
            active = self._active_generation
            request = self._active_request
            event = self._cancel_event
            if active != generation or request is None or event is None:
                return ModelOperationResult(
                    generation,
                    ModelOperation.CANCEL,
                    ModelAssetRef(MACOS_FLUIDAUDIO_ASSET_ID, ModelFamily.STT),
                    ModelState.UNAVAILABLE,
                    ModelFailure.UNSUPPORTED,
                )
            event.set()
            asset = request.asset
        return ModelOperationResult(
            generation,
            ModelOperation.CANCEL,
            asset,
            ModelState.BUSY,
            ModelFailure.CANCELLED,
        )

    @staticmethod
    def _result(
        request: ModelOperationRequest,
        state: ModelState,
        failure: ModelFailure = ModelFailure.NONE,
        *,
        changed: bool = False,
    ) -> ModelOperationResult:
        return ModelOperationResult(
            request.generation,
            request.operation,
            request.asset,
            state,
            failure,
            changed,
        )


__all__ = [
    "COHERE2_COREML_INVENTORY",
    "COHERE2_NANO_COREML_INVENTORY",
    "FLUIDAUDIO_MODEL_INVENTORY",
    "FLUIDAUDIO_MODEL_REPOSITORY",
    "FLUIDAUDIO_MODEL_REVISION",
    "MACOS_FLUIDAUDIO_ASSET_ID",
    "MACOS_NATIVE_STT_ASSETS",
    "MacosModelArtifact",
    "MacosModelLifecycleAdapter",
    "MacosModelStorage",
    "MacosNativeSttAsset",
    "create_macos_model_storage",
    "fluid_model_root",
    "fluid_models_dir",
    "native_stt_asset_for_model",
]
