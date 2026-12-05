"""Child-only live Nemotron 3 diarization through NeMo-Speech.cpp's C API.

One worker serves one stream (one meeting channel). ``load`` opens
``nemo_speech_asr_c.dll`` from the bundled runtime folder by absolute path,
creates the model (Vulkan device 0, or the CPU when that fails or is asked for)
and opens the stream. ``feed`` carries little-endian PCM16 at 16 kHz in the
binary payload and replies with the turns that have settled since the last
feed. ``finish`` flushes the stream and replies with the rest.

A turn is settled once it ends ``SETTLE_MARGIN_S`` before the labelled frontier
(``frame_count * seconds_per_frame``). Settled turns are reported in start order
as a growing prefix of the stream's segments; every later read must still begin
with that prefix, or the stream reports ``stream_unstable`` and the parent falls
back to the after-meeting pass.

``load`` may name the backend's PID. The child then exits as soon as that
process ends, even during a long native call, so it never outlives the backend.

DO NOT LOG audio, paths, turn timings or speaker counts.
"""
from __future__ import annotations

import ctypes as C
import gc
import os
import sys
import threading
from pathlib import Path
from typing import Any

import numpy as np

from .stt_worker_protocol import (
    PROTOCOL_VERSION,
    SttWorkerProtocolMismatch,
    SttWorkerValidationError,
)

BACKEND = "diarize_stream"
C_API_DLL = "nemo_speech_asr_c.dll"
SAMPLE_RATE = 16000
SETTLE_MARGIN_S = 3.0
# Feeds larger than this are rejected; the parent splits longer audio.
MAX_FEED_SAMPLES = 120 * SAMPLE_RATE
_GPU_DEVICE = 0
_CPU_DEVICE = -1
_EQUAL_TOLERANCE_S = 1e-6


class StreamModelUnavailable(SttWorkerValidationError):
    code = "model_missing"


class StreamAudioInvalid(SttWorkerValidationError):
    code = "audio_invalid"


class StreamNativeError(SttWorkerValidationError):
    code = "native_error"


class StreamUnstable(SttWorkerValidationError):
    code = "stream_unstable"


class _ModelConfig(C.Structure):
    _fields_ = [
        ("size", C.c_size_t),
        ("model_path", C.c_char_p),
        ("gpu", C.c_int32),
        ("preset", C.c_char_p),
        ("chunk_frames", C.c_int32),
        ("right_context_frames", C.c_int32),
        ("left_context_frames", C.c_int32),
        ("fifo_frames", C.c_int32),
        ("spkcache_frames", C.c_int32),
        ("update_period_frames", C.c_int32),
    ]


class _Segment(C.Structure):
    _fields_ = [("start_time", C.c_double), ("end_time", C.c_double), ("speaker", C.c_int32)]


def _bind(lib: Any) -> Any:
    p = C.c_void_p
    lib.nemo_speech_diar_create.argtypes = [C.POINTER(_ModelConfig), C.POINTER(p)]
    lib.nemo_speech_diar_create.restype = C.c_int
    lib.nemo_speech_diar_destroy.argtypes = [p]
    lib.nemo_speech_diar_destroy.restype = None
    lib.nemo_speech_diar_seconds_per_frame.argtypes = [p]
    lib.nemo_speech_diar_seconds_per_frame.restype = C.c_double
    lib.nemo_speech_diar_stream_open.argtypes = [p, C.POINTER(p)]
    lib.nemo_speech_diar_stream_open.restype = C.c_int
    lib.nemo_speech_diar_stream_push_f32.argtypes = [p, C.POINTER(C.c_float), C.c_size_t, C.c_int32]
    lib.nemo_speech_diar_stream_push_f32.restype = C.c_int
    lib.nemo_speech_diar_stream_finish.argtypes = [p]
    lib.nemo_speech_diar_stream_finish.restype = C.c_int
    lib.nemo_speech_diar_stream_close.argtypes = [p]
    lib.nemo_speech_diar_stream_close.restype = None
    lib.nemo_speech_diar_frame_count.argtypes = [p]
    lib.nemo_speech_diar_frame_count.restype = C.c_int64
    lib.nemo_speech_diar_segments.argtypes = [p, C.c_void_p, C.POINTER(_Segment), C.c_size_t,
                                              C.POINTER(C.c_size_t)]
    lib.nemo_speech_diar_segments.restype = C.c_int
    return lib


def _load_library(runtime_dir: Path) -> Any:
    """Load the C API by absolute path; the DLL search ignores ``PATH``."""
    dll = runtime_dir / C_API_DLL
    if not dll.is_file():
        raise StreamModelUnavailable("the diarization runtime is not installed")
    try:
        if sys.platform == "win32":
            os.add_dll_directory(str(runtime_dir))
        return _bind(C.CDLL(str(dll)))
    except OSError as exc:
        raise StreamModelUnavailable("the diarization runtime could not be loaded") from exc


def _exit_with_backend(pid: int) -> None:
    """Exit this worker as soon as the backend process ends (Windows)."""
    if sys.platform != "win32" or pid <= 0:
        return
    kernel32 = C.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = C.c_void_p
    kernel32.OpenProcess.argtypes = [C.c_uint32, C.c_int, C.c_uint32]
    kernel32.WaitForSingleObject.restype = C.c_uint32
    kernel32.WaitForSingleObject.argtypes = [C.c_void_p, C.c_uint32]
    # Opened while the backend is talking to us, so the handle names that process.
    handle = kernel32.OpenProcess(0x00100000, 0, pid)  # SYNCHRONIZE
    if not handle:
        raise SttWorkerValidationError("backend process is not observable")

    def watch() -> None:
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)  # INFINITE
        os._exit(0)

    threading.Thread(target=watch, name="diarize-stream-backend-watch", daemon=True).start()


class DiarizeStreamWorkerRuntime:
    engine_id = BACKEND

    def __init__(self, *, library_loader=_load_library, watch_backend=_exit_with_backend) -> None:
        self._load_library = library_loader
        self._watch_backend = watch_backend
        self._watching = False
        self._lib: Any = None
        self._model = C.c_void_p()
        self._stream = C.c_void_p()
        self._seconds_per_frame = 0.0
        self._emitted: list[tuple[float, float, int]] = []
        self._finished = False
        self.device = ""

    # -- native helpers ----------------------------------------------------- #

    def _check(self, status: int, stage: str) -> None:
        if status != 0:
            # The library's message can name the model path; report the stage only.
            raise StreamNativeError(f"diarization {stage} failed status={int(status)}")

    def _create(self, model: Path, preset: str, gpu: int) -> None:
        config = _ModelConfig(size=C.sizeof(_ModelConfig), model_path=str(model).encode("utf-8"),
                              gpu=gpu, preset=preset.encode("ascii"), chunk_frames=0,
                              right_context_frames=0, left_context_frames=-1, fifo_frames=0,
                              spkcache_frames=0, update_period_frames=0)
        handle = C.c_void_p()
        self._check(self._lib.nemo_speech_diar_create(C.byref(config), C.byref(handle)), "load")
        self._model = handle

    def _segments(self) -> list[tuple[float, float, int]]:
        # MEETING DATA - DO NOT LOG (timings, labels).
        count = C.c_size_t(0)
        self._check(self._lib.nemo_speech_diar_segments(self._stream, None, None, 0, C.byref(count)),
                    "segments")
        if count.value == 0:
            return []
        buffer = (_Segment * count.value)()
        self._check(self._lib.nemo_speech_diar_segments(self._stream, None, buffer, count.value,
                                                        C.byref(count)), "segments")
        out = []
        for item in buffer[: count.value]:
            if item.speaker < 1 or not 0 <= item.start_time < item.end_time:
                continue
            out.append((float(item.start_time), float(item.end_time), int(item.speaker) - 1))
        return out

    def _check_prefix(self, segments: list[tuple[float, float, int]]) -> None:
        if len(segments) < len(self._emitted):
            raise StreamUnstable("settled turns changed")
        for old, new in zip(self._emitted, segments):
            if (old[2] != new[2] or abs(old[0] - new[0]) > _EQUAL_TOLERANCE_S
                    or abs(old[1] - new[1]) > _EQUAL_TOLERANCE_S):
                raise StreamUnstable("settled turns changed")

    def _settled(self) -> list[list[float | int]]:
        segments = self._segments()
        self._check_prefix(segments)
        frontier = self._lib.nemo_speech_diar_frame_count(self._stream) * self._seconds_per_frame
        cutoff = frontier - SETTLE_MARGIN_S
        new = []
        for segment in segments[len(self._emitted):]:
            if segment[1] > cutoff:
                break
            new.append(segment)
        self._emitted.extend(new)
        return [[round(s, 3), round(e, 3), k] for s, e, k in new]

    # -- operations --------------------------------------------------------- #

    def _load(self, body: dict[str, Any]) -> dict[str, Any]:
        if self._lib is not None:
            raise SttWorkerValidationError("stream is already loaded")
        try:
            runtime_dir = Path(body["runtime_dir"])
            model = Path(body["model"])
            preset = str(body["preset"])
            device = str(body.get("device", "auto"))
            backend_pid = int(body.get("backend_pid", 0))
        except (KeyError, TypeError, ValueError) as exc:
            raise SttWorkerValidationError("invalid stream settings") from exc
        if device not in {"auto", "cpu"} or not preset.isascii():
            raise SttWorkerValidationError("invalid stream settings")
        if backend_pid and not self._watching:
            self._watch_backend(backend_pid)
            self._watching = True
        if not model.is_file():
            raise StreamModelUnavailable("the diarization model is not installed")
        self._lib = self._load_library(runtime_dir)
        try:
            if device == "auto":
                try:
                    self._create(model, preset, _GPU_DEVICE)
                    self.device = "gpu"
                except StreamNativeError:
                    self._create(model, preset, _CPU_DEVICE)
                    self.device = "cpu"
            else:
                self._create(model, preset, _CPU_DEVICE)
                self.device = "cpu"
            self._seconds_per_frame = float(self._lib.nemo_speech_diar_seconds_per_frame(self._model))
            if not self._seconds_per_frame > 0:
                raise StreamNativeError("diarization model reports no frame rate")
            stream = C.c_void_p()
            self._check(self._lib.nemo_speech_diar_stream_open(self._model, C.byref(stream)), "open")
            self._stream = stream
        except BaseException:
            self._release()
            raise
        return {"state": "ready", "loaded": True, "device": self.device}

    def _feed(self, payload: bytes) -> dict[str, Any]:
        # MEETING AUDIO - DO NOT LOG.
        if not self._stream:
            raise SttWorkerValidationError("stream is not loaded")
        if self._finished:
            raise SttWorkerValidationError("stream is finished")
        if len(payload) % 2 or len(payload) // 2 > MAX_FEED_SAMPLES:
            raise StreamAudioInvalid("feed needs PCM16 audio within the size limit")
        samples = np.frombuffer(payload, dtype="<i2").astype(np.float32) / 32768.0
        if samples.size:
            samples = np.ascontiguousarray(samples)
            self._check(self._lib.nemo_speech_diar_stream_push_f32(
                self._stream, samples.ctypes.data_as(C.POINTER(C.c_float)), samples.size, SAMPLE_RATE),
                "push")
        return {"turns": self._settled()}

    def _finish(self) -> dict[str, Any]:
        # MEETING DATA - DO NOT LOG (timings, labels).
        if not self._stream:
            raise SttWorkerValidationError("stream is not loaded")
        if self._finished:
            raise SttWorkerValidationError("stream is finished")
        self._check(self._lib.nemo_speech_diar_stream_finish(self._stream), "finish")
        self._finished = True
        segments = self._segments()
        self._check_prefix(segments)
        rest = segments[len(self._emitted):]
        self._emitted.extend(rest)
        return {"turns": [[round(s, 3), round(e, 3), k] for s, e, k in rest]}

    def _release(self) -> None:
        if self._lib is not None:
            if self._stream:
                self._lib.nemo_speech_diar_stream_close(self._stream)
            if self._model:
                self._lib.nemo_speech_diar_destroy(self._model)
        self._stream = C.c_void_p()
        self._model = C.c_void_p()
        self._lib = None
        self._emitted = []
        self._finished = False

    def dispatch(self, request, payload):
        if request.backend != self.engine_id:
            raise SttWorkerValidationError("worker backend is unavailable")
        operation = request.operation
        if operation == "hello":
            if PROTOCOL_VERSION not in request.body.get("supported_versions", []):
                raise SttWorkerProtocolMismatch("no mutually supported protocol version")
            return {"selected_version": PROTOCOL_VERSION, "worker_pid": os.getpid(),
                    "engine_id": self.engine_id, "capabilities": {}, "limits": {}}, False
        if operation == "load":
            return self._load(request.body), False
        if operation == "feed":
            return self._feed(payload), False
        if operation == "finish":
            return self._finish(), False
        if operation == "health":
            return {"state": "ready" if self._stream else "idle", "loaded": bool(self._stream)}, False
        if operation in {"unload", "shutdown"}:
            self._release()
            gc.collect()
            return {"state": "idle", "loaded": False}, operation == "shutdown"
        raise SttWorkerValidationError("unsupported worker operation")


__all__ = ["BACKEND", "C_API_DLL", "DiarizeStreamWorkerRuntime", "MAX_FEED_SAMPLES", "SETTLE_MARGIN_S"]
