"""Nemotron 3 Diarization on Mac, through FluidAudio's CoreML port.

The native Mac helper (``whisperstream-macos-stt-worker``) has a one-shot
``--diarize-nemotron <model_root> <preset> <wav>`` mode
(``native/macos-stt-worker/src/diarize.rs`` and
``swift/WhisperstreamDiarizeBridge.swift``). It loads the pinned CoreML bundle
from the exact downloaded files, diarizes the whole WAV and prints
``{"turns": [[start, end, speaker], ...]}``. Each speaker pass runs it as a
short-lived child, so the model never stays resident.

Live labels (``DiarizerEngine.stream``): ``--diarize-nemotron-stream`` keeps one
helper per channel for the meeting, reading PCM16 on stdin and printing turns as
they finish. FluidAudio's streaming path is frame-exact with the whole-file run
and the helper cuts turns the same way, so streamed turns equal the
after-meeting pass's turns (verified on owner recordings). Peak memory stays
around 0.1 GB per channel regardless of meeting length.

Registers as ``nemotron3`` on Apple Silicon Macs only, so it never replaces the
Windows adapter's registration. Nemotron tells apart at most eight speakers;
its result is kept even then. When this engine fails, the meeting finishes
without speaker labels.

DO NOT LOG paths, turn timings or speaker counts per meeting.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import numpy as np

from .. import model_downloader as md
from .diarization import (
    DiarizationFailed,
    DiarizationModelMissing,
    DiarizationTimeout,
    DiarizationWorkerCrashed,
    SpeakerTurn,
    _parse_turns,
    wav_duration_seconds,
)
from .diarizer_registry import NEMOTRON_ENGINE_ID, DiarizerEngine, register_engine

MODEL = md.ModelId.NEMOTRON3_DIARIZATION_COREML
PRESET = "offline"
DIARIZE_FLAG = "--diarize-nemotron"
STREAM_FLAG = "--diarize-nemotron-stream"
STREAM_FINISH_TIMEOUT_S = 60.0
# Measured on an M-series Mac at about 7 s per audio hour once CoreML has
# cached the model; the first load can take several times longer.
BASE_TIMEOUT_S = 180.0
TIMEOUT_PER_AUDIO_SECOND = 0.25


@dataclass(frozen=True, slots=True)
class NemotronMacOptions:
    model_root: Path
    preset: str = PRESET


def helper_path() -> Path:
    from ..macos_stt_manager import default_macos_stt_worker_path

    return default_macos_stt_worker_path()


def available() -> bool:
    """Apple Silicon macOS with the native helper present (no model check)."""

    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    helper = helper_path()
    return helper.is_file() and os.access(helper, os.X_OK)


def models_present() -> bool:
    return md.is_present(MODEL)


def pending_download_bytes() -> int:
    files = md.MODEL_SOURCES[MODEL.value]["files"]
    pending = md._compute_pending(md.model_dir(MODEL), md.DOWNLOAD_REGISTRY[MODEL].files)
    return sum(files[name]["size"] for name in pending)


def ensure(
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> NemotronMacOptions:
    """Download the pinned CoreML bundle if missing, then return options."""

    total = pending_download_bytes()
    if total:
        def progress(downloaded: int, _total: int | None) -> None:
            if progress_callback is not None:
                progress_callback(min(downloaded, total), total)

        md.download(MODEL, md.model_dir(MODEL), progress_callback=progress, cancel_event=cancel_event)
    return NemotronMacOptions(model_root=md.model_dir(MODEL))


class NemotronMacDiarizer:
    """Run one diarization in a short-lived native helper child."""

    def __init__(self, *, helper: Path | None = None,
                 base_timeout: float = BASE_TIMEOUT_S,
                 timeout_per_audio_second: float = TIMEOUT_PER_AUDIO_SECOND):
        self._helper = helper
        self._base_timeout = base_timeout
        self._per_second = timeout_per_audio_second

    def diarize(self, wav_path: Path, options: Any) -> list[SpeakerTurn]:
        root = _require_models(options)
        duration = wav_duration_seconds(Path(wav_path))
        helper = self._helper if self._helper is not None else helper_path()
        command = [str(helper), DIARIZE_FLAG, str(root), options.preset, str(wav_path)]
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise DiarizationWorkerCrashed("diarization helper did not start") from exc
        try:
            stdout, _ = process.communicate(timeout=self._base_timeout + self._per_second * duration)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise DiarizationTimeout("diarization helper timed out") from exc
        except BaseException:
            process.kill()
            process.communicate()
            raise
        if process.returncode != 0:
            raise DiarizationFailed("diarization helper failed")
        try:
            payload = json.loads(stdout)
        except ValueError as exc:
            raise DiarizationFailed("diarization result is not JSON") from exc
        return _parse_turns(payload)


def _require_models(options: Any) -> Path:
    if not isinstance(options, NemotronMacOptions):
        raise DiarizationFailed("unexpected diarization options")
    root = Path(options.model_root)
    if not all((root / name).is_file() for name in md.DOWNLOAD_REGISTRY[MODEL].files):
        raise DiarizationModelMissing("a diarization model is not installed")
    return root


def _pcm16(samples: Any) -> bytes:
    audio = np.asarray(samples)
    if audio.dtype != np.int16:
        audio = np.clip(np.round(audio.astype(np.float64) * 32768.0), -32768, 32767).astype(np.int16)
    return audio.astype("<i2", copy=False).tobytes()


class NemotronMacStream:
    """One channel's live labels from a long-lived ``--diarize-nemotron-stream`` helper.

    Implements ``diarization.DiarizerStream``. Any helper failure raises, so the
    caller falls back to the after-meeting pass. MEETING DATA - DO NOT LOG.
    """

    def __init__(self, options: Any, *, helper: Path | None = None,
                 finish_timeout: float = STREAM_FINISH_TIMEOUT_S):
        root = _require_models(options)
        command = [str(helper if helper is not None else helper_path()), STREAM_FLAG,
                   str(root), options.preset]
        self._finish_timeout = finish_timeout
        self._lock = threading.Lock()
        self._pending: list[SpeakerTurn] = []
        self._error: str | None = None
        self._done = threading.Event()
        self._closed = False
        try:
            self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise DiarizationWorkerCrashed("diarization helper did not start") from exc
        self._reader = threading.Thread(target=self._read, args=(self._process.stdout,),
                                        name="meeting-nemotron-stream", daemon=True)
        self._reader.start()

    def _read(self, stdout: IO[bytes]) -> None:
        try:
            for line in stdout:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("message")
                if message.get("done") is True:
                    self._done.set()
                elif "turns" in message:
                    turns = _parse_turns(message)
                    with self._lock:
                        self._pending.extend(turns)
                elif message.get("ready") is not True:
                    raise ValueError("message")
        except Exception as exc:  # noqa: BLE001 - surfaced on the next call
            with self._lock:
                self._error = type(exc).__name__
        finally:
            with self._lock:
                if not self._done.is_set() and self._error is None and not self._closed:
                    self._error = "exited"

    def _raise_if_failed(self) -> None:
        with self._lock:
            error = self._error
        if error is not None:
            raise DiarizationFailed("diarization helper stream failed")

    def _take(self) -> list[SpeakerTurn]:
        with self._lock:
            turns, self._pending = self._pending, []
        return turns

    def feed(self, samples: Any) -> None:
        self._raise_if_failed()
        stdin = self._process.stdin
        if stdin is None or self._closed:
            raise DiarizationFailed("diarization stream is closed")
        try:
            stdin.write(_pcm16(samples))
            stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise DiarizationWorkerCrashed("diarization helper exited") from exc

    def poll(self) -> list[SpeakerTurn]:
        self._raise_if_failed()
        return self._take()

    def finish(self) -> list[SpeakerTurn]:
        self._raise_if_failed()
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError as exc:
            raise DiarizationWorkerCrashed("diarization helper exited") from exc
        if not self._done.wait(self._finish_timeout):
            self.close()
            raise DiarizationTimeout("diarization helper did not finish")
        try:
            code = self._process.wait(self._finish_timeout)
        except subprocess.TimeoutExpired as exc:
            self.close()
            raise DiarizationTimeout("diarization helper did not exit") from exc
        self._reader.join(self._finish_timeout)
        self._raise_if_failed()
        if code != 0:
            raise DiarizationFailed("diarization helper failed")
        return self._take()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        process = self._process
        for stream in (process.stdin,):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        if process.poll() is None:
            process.kill()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            pass


def engine() -> DiarizerEngine:
    return DiarizerEngine(
        id=NEMOTRON_ENGINE_ID, available=available, ensure=ensure,
        make=NemotronMacDiarizer, stream=NemotronMacStream, models_present=models_present,
    )


if sys.platform == "darwin":
    register_engine(engine())
