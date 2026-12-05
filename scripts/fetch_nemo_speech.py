"""Fetch, verify, and stage the NeMo-Speech.cpp runtime for meeting speaker labels.

Usage (standalone):
    uv run python scripts/fetch_nemo_speech.py

Called from scripts/build.py alongside the llama-server staging. Windows only:
the Mac app runs Nemotron 3 Diarization through FluidAudio instead.

The runtime runs the Nemotron 3 Diarization model (downloaded on demand by the
app, see ``model_sources.py``) for the meeting speaker pass. It is staged into
its own folder, ``src-tauri/binaries/nemo-speech/``, because it ships its own
``ggml*.dll`` and ``llama.dll`` under the same names as llama-server's but from
a different build; sharing a folder would load the wrong libraries. The Vulkan
build also contains the CPU backend, so one runtime covers GPU and CPU-only PCs.

Pinning: update the tag, artifact, and SHA-256 together. Verify the new archive
against the release's SHA256SUMS before changing them.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

NEMO_SPEECH_VERSION = "0.3.0"
NEMO_SPEECH_ARTIFACT = f"nemo-speech-{NEMO_SPEECH_VERSION}-windows-x86_64-vulkan.zip"
NEMO_SPEECH_URL = (
    f"https://github.com/NVIDIA/NeMo-Speech.cpp/releases/download/v{NEMO_SPEECH_VERSION}/"
    f"{NEMO_SPEECH_ARTIFACT}"
)
# SHA-256 of the release archive, matching the release SHA256SUMS (2026-11-09).
NEMO_SPEECH_SHA256 = "72b3b8b41bfe2be0320eff4e9d310594e4f99deefcde4a157799a039656963ce"
_ROOT_PREFIX = f"nemo-speech-{NEMO_SPEECH_VERSION}-windows-x86_64-vulkan/"

# Files from bin/ the diarize command needs (it links every model family's
# library), plus nemo_speech_asr_c.dll, the C API the live speaker-label stream
# loads (it imports only nemo_speech_asr.dll, nemo_speech_speechlm.dll and the
# system C++ runtime). Left out: the other C-API wrapper (nemo_speech_nmt_c.dll),
# which nothing loads, and the archive's nine Microsoft C++ runtime DLLs, whose
# redistribution Microsoft restricts; like llama-server, the runtime uses the
# system's copies (as reviewed for redistribution).
REQUIRED_BIN_FILES = (
    "nemo-speech.exe",
    "ggml.dll",
    "ggml-base.dll",
    "ggml-cpu.dll",
    "ggml-vulkan.dll",
    "llama.dll",
    "llama-common.dll",
    "nemo_speech_asr.dll",
    "nemo_speech_asr_c.dll",
    "nemo_speech_nmt.dll",
    "nemo_speech_speechlm.dll",
    "nemo_speech_tts.dll",
)
LICENSES_PREFIX = "share/licenses/nemo-speech/"
REQUIRED_LICENSE_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md")

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def staged_dir(repo_root: Path | None = None) -> Path:
    return (repo_root or _REPO_ROOT) / "src-tauri" / "binaries" / "nemo-speech"


def stage_nemo_speech(repo_root: Path | None = None) -> Path:
    """Fetch (or reuse the cached archive), verify, and stage the runtime.

    Cache: dist/cache/nemo-speech/<version>/<artifact>
    Staged: src-tauri/binaries/nemo-speech/ (exe, DLLs, licenses/)

    Raises SystemExit on any integrity or payload failure, before touching the
    staged folder.
    """
    root = repo_root or _REPO_ROOT
    cache = root / "dist" / "cache" / "nemo-speech" / NEMO_SPEECH_VERSION
    archive = cache / NEMO_SPEECH_ARTIFACT
    target = staged_dir(root)

    print(f"[nemo-speech] version={NEMO_SPEECH_VERSION} artifact={NEMO_SPEECH_ARTIFACT}")
    if archive.is_file():
        print("[nemo-speech] Cache hit; skipping download.")
    else:
        cache.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".part")
        print(f"[nemo-speech] Downloading {NEMO_SPEECH_URL} ...")
        urllib.request.urlretrieve(NEMO_SPEECH_URL, partial)
        partial.replace(archive)

    actual = _sha256_file(archive)
    if actual != NEMO_SPEECH_SHA256:
        sys.exit(
            f"ERROR: SHA-256 mismatch for {NEMO_SPEECH_ARTIFACT}\n"
            f"  expected: {NEMO_SPEECH_SHA256}\n  actual:   {actual}\n"
            f"  Delete {archive} and re-run."
        )
    print("[nemo-speech] SHA-256 OK")

    payload: dict[PurePosixPath, bytes] = {}
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
        for name in REQUIRED_BIN_FILES:
            member = f"{_ROOT_PREFIX}bin/{name}"
            if member not in names or zf.getinfo(member).file_size == 0:
                sys.exit(f"ERROR: Missing or empty runtime file: {name}")
            payload[PurePosixPath(name)] = zf.read(member)
        license_root = f"{_ROOT_PREFIX}{LICENSES_PREFIX}"
        for member in sorted(names):
            if member.startswith(license_root) and not member.endswith("/"):
                relative = PurePosixPath(member[len(license_root):])
                if ".." in relative.parts:
                    sys.exit("ERROR: Unexpected path in runtime licenses")
                payload[PurePosixPath("licenses") / relative] = zf.read(member)
        for name in REQUIRED_LICENSE_FILES:
            if PurePosixPath("licenses") / name not in payload:
                sys.exit(f"ERROR: Missing runtime notice: {name}")

    # Replace the folder wholesale so no file from an older pin survives.
    if target.exists():
        shutil.rmtree(target)
    for relative, data in payload.items():
        path = target.joinpath(*relative.parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f"[nemo-speech] Staged {len(payload)} files in {target}")
    return target


def main() -> int:
    stage_nemo_speech()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
