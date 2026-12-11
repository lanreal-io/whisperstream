"""Nemotron 3 Diarization on Windows, through the bundled NeMo-Speech.cpp runtime.

Registers the ``nemotron3`` engine when the runtime is present (packaged:
``<install>/binaries/nemo-speech/``; development: ``src-tauri/binaries/nemo-speech/``,
staged by ``scripts/fetch_nemo_speech.py``). The model downloads on demand through
the shared registry downloader.

Each pass runs ``nemo-speech diarize`` once per channel in a hidden child inside a
kill-on-close job, writing RTTM to a temporary file. ``--device auto`` picks the
best GPU through Vulkan, or the CPU; if that run fails, the pass is retried once
on the CPU; if that fails too, the meeting finishes without speaker labels.

Live labels (``NemotronStream``, the engine's ``stream`` factory) use the same
runtime's C API, ``nemo_speech_asr_c.dll``, in a supervised worker child (the
``diarize_stream`` backend of the existing worker executable): one child per
channel, started without ``PATH``, exiting with the backend. Streamed turns
match the CLI pass on the same device and preset; any child failure raises so
``LiveDiarization`` falls back to this after-meeting pass.

Nemotron tells apart at most eight speakers; its result is kept even then.

DO NOT LOG paths, turn timings or speaker counts per meeting; failures are
reported by exception class only.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .diarization import (
    DiarizationAudioError,
    DiarizationFailed,
    DiarizationModelMissing,
    DiarizationTimeout,
    DiarizationWorkerCrashed,
    SpeakerTurn,
    wav_duration_seconds,
)
from .diarizer_registry import NEMOTRON_ENGINE_ID, DiarizerEngine, register_engine

_logger = logging.getLogger(__name__)

RUNTIME_DIR_NAME = "nemo-speech"
RUNTIME_EXE = "nemo-speech.exe"
MODEL_FILE = "Nemotron-3-Diarization.q8_0.gguf"
AUTO_DEVICE = "auto"
# ~30 s chunks (the model card's offline-quality streaming config, and what the
# live stream uses): 13x cheaper on CPU than the CLI default with the same
# speakers on owner recordings (23 min: 37 s on a 6-core CPU, about 1 s on GPU).
PRESET = "v3-offline"
CPU_DEVICE = "cpu"


@dataclass(frozen=True, slots=True)
class NemotronOptions:
    runtime: Path
    model: Path


def find_runtime() -> Path | None:
    """The bundled ``nemo-speech.exe``, or ``None`` when it is not installed."""
    from ..llama_server import _onefile_install_dir

    candidates: list[Path] = []
    install_dir = _onefile_install_dir()
    if install_dir is not None:
        candidates.append(install_dir / "binaries" / RUNTIME_DIR_NAME)
    candidates.append(Path(sys.executable).parent / "binaries" / RUNTIME_DIR_NAME)
    try:
        candidates.append(Path(__file__).resolve().parents[3] / "src-tauri" / "binaries" / RUNTIME_DIR_NAME)
    except IndexError:
        pass
    for directory in candidates:
        exe = directory / RUNTIME_EXE
        if exe.is_file():
            return exe
    return None


def parse_rttm(text: str) -> list[SpeakerTurn]:
    """RTTM ``SPEAKER`` lines to turns, speakers numbered by first appearance."""
    # MEETING DATA - DO NOT LOG (timings, labels).
    rows: list[tuple[float, float, str]] = []
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0] != "SPEAKER":
            continue
        if len(fields) < 8:
            raise DiarizationFailed("diarization output is malformed")
        try:
            start, duration = float(fields[3]), float(fields[4])
        except ValueError as exc:
            raise DiarizationFailed("diarization output is malformed") from exc
        if start < 0 or duration <= 0:
            continue
        rows.append((start, start + duration, fields[7]))
    rows.sort()
    labels: dict[str, int] = {}
    turns = []
    for start, end, label in rows:
        speaker = labels.setdefault(label, len(labels))
        turns.append(SpeakerTurn(start, end, speaker))
    return turns


class _Spawned:
    """The part of a child process the runner needs (a seam for tests)."""

    returncode: int | None

    def terminate(self) -> None: ...

    def close(self) -> None: ...


_CHILD_ENV_KEYS = frozenset({"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "NUMBER_OF_PROCESSORS",
                             "PROCESSOR_ARCHITECTURE"})


def child_env() -> dict[str, str]:
    """A minimal environment for the runtime.

    The runtime downloads a model it cannot find through ``curl`` on ``PATH``.
    The app always passes an explicit model path and ships no model index, and
    ``PATH`` is left out as well, so the runtime has no way to reach the network
    on its own (redistribution review, November 12, 2026). DLLs still load from
    the runtime's folder and the system directory.
    """
    return {key: value for key, value in os.environ.items() if key.upper() in _CHILD_ENV_KEYS}


def _spawn(args: list[str], cwd: Path) -> _Spawned:
    from ..windows_child_process import spawn_windows_job_process

    return spawn_windows_job_process(args, cwd=str(cwd), env=child_env())


class NemotronDiarizer:
    """One ``nemo-speech diarize`` run per call, retried on the CPU after a failure."""

    def __init__(self, *, spawn: Callable[[list[str], Path], _Spawned] = _spawn,
                 base_timeout: float = 120.0, timeout_per_audio_second: float = 0.5,
                 poll_s: float = 0.1, logger: logging.Logger | None = None,
                 cancel_event: threading.Event | None = None) -> None:
        self._spawn = spawn
        self._base_timeout = base_timeout
        self._per_second = timeout_per_audio_second
        self._poll_s = poll_s
        self._logger = logger or _logger
        self._cancel = cancel_event

    def diarize(self, wav_path: Path, options: NemotronOptions) -> list[SpeakerTurn]:
        if not Path(options.runtime).is_file():
            raise DiarizationModelMissing("the diarization runtime is not installed")
        if not Path(options.model).is_file():
            raise DiarizationModelMissing("the diarization model is not installed")
        duration = wav_duration_seconds(Path(wav_path))
        timeout = self._base_timeout + duration * self._per_second
        try:
            return self._run(wav_path, options, AUTO_DEVICE, timeout)
        except DiarizationAudioError:
            raise
        except DiarizationModelMissing:
            raise
        except Exception as exc:  # noqa: BLE001 - GPU problems are common; the CPU path still works
            self._logger.warning("nemotron diarization retrying on cpu error_type=%s", type(exc).__name__)
        started = time.perf_counter()
        turns = self._run(wav_path, options, CPU_DEVICE, timeout * 4)
        self._logger.info("nemotron diarization cpu duration_ms=%d",
                          int((time.perf_counter() - started) * 1000))
        return turns

    def _run(self, wav_path: Path, options: NemotronOptions, device: str, timeout: float) -> list[SpeakerTurn]:
        runtime = Path(options.runtime)
        with tempfile.TemporaryDirectory(prefix="whisperstream-nemotron-") as scratch:
            output = Path(scratch) / "turns.rttm"
            args = [
                str(runtime), "diarize", str(wav_path),
                "--model", str(options.model),
                "--device", device,
                "--preset", PRESET,
                "--format", "rttm",
                "--quiet",
                "--force",
                "--output", str(output),
            ]
            child = self._spawn(args, runtime.parent)
            try:
                deadline = time.monotonic() + timeout
                while child.returncode is None:
                    if self._cancel is not None and self._cancel.is_set():
                        child.terminate()
                        raise DiarizationFailed("diarization was cancelled")
                    if time.monotonic() > deadline:
                        child.terminate()
                        raise DiarizationTimeout("diarization did not finish in time")
                    time.sleep(self._poll_s)
                if child.returncode != 0:
                    raise DiarizationWorkerCrashed("the diarization runtime failed")
                try:
                    text = output.read_text(encoding="utf-8")
                except OSError as exc:
                    raise DiarizationFailed("diarization result is unreadable") from exc
                return parse_rttm(text)
            finally:
                child.close()


# --------------------------------------------------------------------------- #
# Live stream
# --------------------------------------------------------------------------- #

STREAM_BACKEND = "diarize_stream"
C_API_DLL = "nemo_speech_asr_c.dll"
STREAM_SAMPLE_RATE = 16000
# Pieces sent per request; the child rejects anything over 120 s.
MAX_FEED_SECONDS = 60.0
# The onefile engine extracts under LOCALAPPDATA; nothing here names PATH.
_STREAM_ENV_KEYS = _CHILD_ENV_KEYS | {"LOCALAPPDATA", "USERPROFILE"}


def stream_child_env() -> dict[str, str]:
    """The stream worker's whole environment: like ``child_env``, no ``PATH``."""
    return {key: value for key, value in os.environ.items() if key.upper() in _STREAM_ENV_KEYS}


def _stream_process() -> Any:
    from ..config_manager import get_log_dir
    from ..stt_supervisor import default_worker_command
    from ..stt_worker_process import SttWorkerProcess

    return SttWorkerProcess(default_worker_command(), backend=STREAM_BACKEND,
                            diagnostic_dir=get_log_dir() / "diarize-workers",
                            cwd=Path(__file__).resolve().parents[3],
                            environment=stream_child_env(), inherit_environment=False)


def _as_pcm16(samples: Any) -> np.ndarray:
    # MEETING AUDIO - DO NOT LOG.
    array = np.asarray(samples).reshape(-1)
    if array.dtype == np.int16:
        return np.ascontiguousarray(array, dtype="<i2")
    if np.issubdtype(array.dtype, np.floating):
        scaled = np.clip(np.nan_to_num(array.astype(np.float32)), -1.0, 1.0) * 32767.0
        return np.ascontiguousarray(np.round(scaled), dtype="<i2")
    if np.issubdtype(array.dtype, np.integer):
        return np.ascontiguousarray(np.clip(array, -32768, 32767), dtype="<i2")
    raise DiarizationAudioError("live diarization needs PCM samples")


class NemotronStream:
    """One channel's live Nemotron diarization in its own worker child.

    ``feed`` sends contiguous 16 kHz samples (split into pieces of at most
    ``MAX_FEED_SECONDS``) and collects the turns the child reports as settled;
    ``poll`` hands them over. ``finish`` flushes and returns everything not yet
    polled, then shuts the child down. Every request has a timeout. A timeout,
    crash, error reply or malformed reply closes the child and raises, so the
    caller falls back to the after-meeting pass.
    """

    def __init__(self, options: NemotronOptions, *, device: str = AUTO_DEVICE,
                 process_factory: Callable[[], Any] = _stream_process,
                 start_timeout: float = 60.0, load_timeout: float = 60.0,
                 feed_base_timeout: float = 30.0, feed_timeout_per_second: float = 2.0,
                 finish_timeout: float = 120.0, logger: logging.Logger | None = None) -> None:
        self._logger = logger or _logger
        self._feed_base = feed_base_timeout
        self._feed_per_second = feed_timeout_per_second
        self._finish_timeout = finish_timeout
        self._pending: list[SpeakerTurn] = []
        self._closed = False
        self._finished = False
        self._process: Any = None
        self.device = ""
        runtime = Path(options.runtime)
        if not (runtime.parent / C_API_DLL).is_file():
            raise DiarizationModelMissing("the live diarization runtime is not installed")
        if not Path(options.model).is_file():
            raise DiarizationModelMissing("the diarization model is not installed")
        started = time.perf_counter()
        self._process = process_factory()
        self._call(lambda: self._process.start(timeout=start_timeout))
        reply = self._call(lambda: self._process.request("load", body={
            "runtime_dir": str(runtime.parent), "model": str(options.model), "preset": PRESET,
            "device": CPU_DEVICE if device == CPU_DEVICE else AUTO_DEVICE, "backend_pid": os.getpid(),
        }, timeout=load_timeout))
        device_used = reply.get("device") if isinstance(reply, dict) else None
        self.device = device_used if device_used in {"gpu", "cpu"} else "unknown"
        self._logger.info("nemotron live stream ready device=%s duration_ms=%d",
                          self.device, int((time.perf_counter() - started) * 1000))

    def _call(self, operation: Callable[[], Any]) -> Any:
        from ..stt_worker_process import (
            SttWorkerExited,
            SttWorkerProcessError,
            SttWorkerRemoteError,
            SttWorkerRequestTimeout,
        )

        try:
            return operation()
        except SttWorkerRequestTimeout as exc:
            self._fail(exc)
            raise DiarizationTimeout("live diarization did not answer in time") from exc
        except SttWorkerExited as exc:
            self._fail(exc)
            raise DiarizationWorkerCrashed("live diarization worker stopped unexpectedly") from exc
        except SttWorkerRemoteError as exc:
            self._fail(exc)
            code = exc.error.get("code")
            if code == "model_missing":
                raise DiarizationModelMissing("the live diarization runtime could not be loaded") from exc
            if code == "audio_invalid":
                raise DiarizationAudioError("live diarization audio was rejected") from exc
            raise DiarizationFailed("live diarization worker reported an error") from exc
        except BaseException as exc:  # protocol errors, OSError, interrupts: never leave a child
            self._fail(exc)
            if isinstance(exc, Exception):
                raise DiarizationWorkerCrashed("live diarization worker failed") from exc
            raise

    def _fail(self, exc: BaseException) -> None:
        self._logger.warning("nemotron live stream failed error_type=%s", type(exc).__name__)
        self.close()

    def _require_open(self) -> None:
        if self._closed or self._finished:
            raise DiarizationFailed("live diarization stream is closed")

    def _parsed(self, reply: Any) -> list[SpeakerTurn]:
        from .diarization import _parse_turns

        try:
            return _parse_turns(reply)
        except DiarizationFailed as exc:
            self._fail(exc)
            raise

    def feed(self, samples: Any) -> None:
        # MEETING AUDIO - DO NOT LOG.
        self._require_open()
        pcm = _as_pcm16(samples)
        step = int(MAX_FEED_SECONDS * STREAM_SAMPLE_RATE)
        for offset in range(0, pcm.size, step):
            piece = pcm[offset:offset + step]
            timeout = self._feed_base + self._feed_per_second * piece.size / STREAM_SAMPLE_RATE
            reply = self._call(lambda: self._process.request(
                "feed", payload=piece.tobytes(), timeout=timeout))
            self._pending.extend(self._parsed(reply))

    def poll(self) -> list[SpeakerTurn]:
        # MEETING DATA - DO NOT LOG (timings, labels).
        self._require_open()
        turns, self._pending = self._pending, []
        return turns

    def finish(self) -> list[SpeakerTurn]:
        # MEETING DATA - DO NOT LOG (timings, labels).
        self._require_open()
        reply = self._call(lambda: self._process.request("finish", timeout=self._finish_timeout))
        turns = self._pending + self._parsed(reply)
        self._pending = []
        self._finished = True
        try:
            self._process.shutdown(timeout=5.0)
        except Exception as exc:  # noqa: BLE001 - the result is complete; close reaps the child
            self._logger.warning("nemotron live stream shutdown failed error_type=%s", type(exc).__name__)
        self.close()
        return turns

    def close(self) -> None:
        """Kill the child if it is still running; safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        if self._process is None:
            return
        try:
            self._process.terminate_owned_worker(expected=self._finished)
        except Exception as exc:  # noqa: BLE001 - always finish closing
            self._logger.warning("nemotron live stream close failed error_type=%s", type(exc).__name__)


def open_nemotron_stream(options: NemotronOptions) -> NemotronStream:
    return NemotronStream(options)


def model_path() -> Path:
    from .. import model_downloader as md

    return md.model_dir(md.ModelId.DIARIZATION_NEMOTRON3) / MODEL_FILE


def ensure_nemotron_model(
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> NemotronOptions:
    """Download the model if missing, then return runtime options."""
    from .. import model_downloader as md

    runtime = find_runtime()
    if runtime is None:
        raise DiarizationModelMissing("the diarization runtime is not installed")
    model = md.ModelId.DIARIZATION_NEMOTRON3
    if not md.is_present(model):
        def progress(downloaded: int, total: int | None) -> None:
            if progress_callback is not None:
                progress_callback(downloaded, total or 0)

        md.download(model, md.model_dir(model), progress_callback=progress, cancel_event=cancel_event)
    return NemotronOptions(runtime=runtime, model=model_path())


def models_present() -> bool:
    from .. import model_downloader as md

    return md.is_present(md.ModelId.DIARIZATION_NEMOTRON3)


def nemotron_engine() -> DiarizerEngine:
    return DiarizerEngine(
        id=NEMOTRON_ENGINE_ID,
        available=lambda: find_runtime() is not None,
        ensure=ensure_nemotron_model,
        make=NemotronDiarizer,
        stream=open_nemotron_stream,
        models_present=models_present,
    )


if sys.platform == "win32":
    register_engine(nemotron_engine())


__all__ = [
    "NemotronDiarizer", "NemotronOptions", "NemotronStream", "ensure_nemotron_model", "find_runtime",
    "nemotron_engine", "open_nemotron_stream", "parse_rttm", "stream_child_env",
]
