"""Windows Media Foundation decoder for file import (M4A and other OS formats).

Uses the Source Reader through ctypes, with no extra dependency: the reader
decodes, downmixes and resamples to 16 kHz mono float itself, so the stream
has one fixed format even when an AAC file changes type after its first
sample. Nothing is written to disk.

This module never receives, returns, or logs transcript text.
"""
from __future__ import annotations

import ctypes
import threading
import uuid
from ctypes import POINTER, byref, c_void_p, wintypes
from pathlib import Path
from typing import Iterator

import numpy as np

from .audio_stream import BLOCK_SECONDS, AudioDecodeError, AudioStream, DecoderUnavailable

SAMPLE_RATE = 16_000


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> "_GUID":
        guid = cls()
        ctypes.memmove(byref(guid), uuid.UUID(text).bytes_le, ctypes.sizeof(cls))
        return guid


_MFMediaType_Audio = _GUID.parse("73647561-0000-0010-8000-00AA00389B71")
_MFAudioFormat_Float = _GUID.parse("00000003-0000-0010-8000-00AA00389B71")
_MF_MT_MAJOR_TYPE = _GUID.parse("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
_MF_MT_SUBTYPE = _GUID.parse("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
_MF_MT_AUDIO_NUM_CHANNELS = _GUID.parse("37e48bf5-645e-4c5b-89de-ada9e29b696a")
_MF_MT_AUDIO_SAMPLES_PER_SECOND = _GUID.parse("5faeeae7-0290-4c31-9e8a-c534f68d9dba")

_MF_VERSION = 0x0002_0070
_MFSTARTUP_LITE = 1
_COINIT_MULTITHREADED = 0
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_FIRST_AUDIO_STREAM = 0xFFFF_FFFD
_ALL_STREAMS = 0xFFFF_FFFE
_READERF_ERROR = 0x1
_READERF_ENDOFSTREAM = 0x2

# Vtable slots. IMFAttributes: SetUINT32 21, SetGUID 24 (IMFMediaType extends
# it). IMFSourceReader: SetStreamSelection 4, SetCurrentMediaType 7,
# ReadSample 9. IMFSample: ConvertToContiguousBuffer 41. IMFMediaBuffer: Lock
# 3, Unlock 4. IUnknown: Release 2.
_HR = ctypes.HRESULT
_PROTOS = {
    "release": (2, ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)),
    "set_uint32": (21, ctypes.WINFUNCTYPE(_HR, c_void_p, POINTER(_GUID), ctypes.c_uint32)),
    "set_guid": (24, ctypes.WINFUNCTYPE(_HR, c_void_p, POINTER(_GUID), POINTER(_GUID))),
    "set_stream_selection": (4, ctypes.WINFUNCTYPE(_HR, c_void_p, wintypes.DWORD, wintypes.BOOL)),
    "set_current_media_type": (
        7,
        ctypes.WINFUNCTYPE(_HR, c_void_p, wintypes.DWORD, POINTER(wintypes.DWORD), c_void_p),
    ),
    "read_sample": (
        9,
        ctypes.WINFUNCTYPE(
            _HR, c_void_p, wintypes.DWORD, wintypes.DWORD, POINTER(wintypes.DWORD),
            POINTER(wintypes.DWORD), POINTER(ctypes.c_int64), POINTER(c_void_p),
        ),
    ),
    "to_contiguous": (41, ctypes.WINFUNCTYPE(_HR, c_void_p, POINTER(c_void_p))),
    "lock": (
        3,
        ctypes.WINFUNCTYPE(
            _HR, c_void_p, POINTER(POINTER(ctypes.c_ubyte)), POINTER(wintypes.DWORD),
            POINTER(wintypes.DWORD),
        ),
    ),
    "unlock": (4, ctypes.WINFUNCTYPE(_HR, c_void_p)),
}


def _call(obj: c_void_p, name: str, *args):
    index, proto = _PROTOS[name]
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return proto(vtable[index])(obj, *args)


def _release(obj: c_void_p) -> None:
    if obj:
        _call(obj, "release")


def _libraries():
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long  # inspected, not raised
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    mfplat = ctypes.WinDLL("mfplat")
    mfplat.MFStartup.argtypes = [ctypes.c_ulong, wintypes.DWORD]
    mfplat.MFStartup.restype = _HR
    mfplat.MFShutdown.argtypes = []
    mfplat.MFShutdown.restype = _HR
    mfplat.MFCreateMediaType.argtypes = [POINTER(c_void_p)]
    mfplat.MFCreateMediaType.restype = _HR
    mfreadwrite = ctypes.WinDLL("mfreadwrite")
    mfreadwrite.MFCreateSourceReaderFromURL.argtypes = [wintypes.LPCWSTR, c_void_p, POINTER(c_void_p)]
    mfreadwrite.MFCreateSourceReaderFromURL.restype = _HR
    return ole32, mfplat, mfreadwrite


class MediaFoundationStream(AudioStream):
    """Decode *path* with Media Foundation; raises DecoderUnavailable if it can't."""

    decoder = "media_foundation"
    sample_rate = SAMPLE_RATE

    def __init__(self, path: Path) -> None:
        self._reader = c_void_p()
        self._mf_started = False
        self._com_thread: "int | None" = None
        try:
            self._ole32, self._mfplat, mfreadwrite = _libraries()
            hr = self._ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
            if hr >= 0:  # S_OK or S_FALSE: balanced by CoUninitialize
                self._com_thread = threading.get_ident()
            elif hr != _RPC_E_CHANGED_MODE:  # an STA thread can still use MF
                raise OSError(hr, "CoInitializeEx")
            self._mfplat.MFStartup(_MF_VERSION, _MFSTARTUP_LITE)
            self._mf_started = True
            mfreadwrite.MFCreateSourceReaderFromURL(str(path), None, byref(self._reader))
            _call(self._reader, "set_stream_selection", _ALL_STREAMS, False)
            _call(self._reader, "set_stream_selection", _FIRST_AUDIO_STREAM, True)
            self._request_output_format()
        except OSError:
            self.close()
            raise DecoderUnavailable("media_foundation") from None

    def _request_output_format(self) -> None:
        media_type = c_void_p()
        self._mfplat.MFCreateMediaType(byref(media_type))
        try:
            _call(media_type, "set_guid", byref(_MF_MT_MAJOR_TYPE), byref(_MFMediaType_Audio))
            _call(media_type, "set_guid", byref(_MF_MT_SUBTYPE), byref(_MFAudioFormat_Float))
            _call(media_type, "set_uint32", byref(_MF_MT_AUDIO_SAMPLES_PER_SECOND), SAMPLE_RATE)
            _call(media_type, "set_uint32", byref(_MF_MT_AUDIO_NUM_CHANNELS), 1)
            _call(self._reader, "set_current_media_type", _FIRST_AUDIO_STREAM, None, media_type)
        finally:
            _release(media_type)

    def _read_sample(self) -> "tuple[int, np.ndarray | None]":
        stream_index = wintypes.DWORD()
        flags = wintypes.DWORD()
        timestamp = ctypes.c_int64()
        sample = c_void_p()
        _call(
            self._reader, "read_sample", _FIRST_AUDIO_STREAM, 0,
            byref(stream_index), byref(flags), byref(timestamp), byref(sample),
        )
        if not sample:
            return flags.value, None
        buffer = c_void_p()
        try:
            _call(sample, "to_contiguous", byref(buffer))
            data = POINTER(ctypes.c_ubyte)()
            length = wintypes.DWORD()
            _call(buffer, "lock", byref(data), None, byref(length))
            try:
                usable = length.value - length.value % 4
                pcm = np.frombuffer(ctypes.string_at(data, usable), dtype=np.float32)
            finally:
                _call(buffer, "unlock")
        finally:
            _release(buffer)
            _release(sample)
        return flags.value, pcm

    def blocks(self) -> Iterator[np.ndarray]:
        target = SAMPLE_RATE * BLOCK_SECONDS
        pending: list[np.ndarray] = []
        pending_frames = 0
        while True:
            try:
                flags, pcm = self._read_sample()
            except OSError as exc:
                raise AudioDecodeError("media_foundation_read_failed") from exc
            if flags & _READERF_ERROR:
                raise AudioDecodeError("media_foundation_read_failed")
            if pcm is not None and pcm.size:
                pending.append(pcm)
                pending_frames += pcm.size
                if pending_frames >= target:
                    yield np.concatenate(pending)
                    pending, pending_frames = [], 0
            if flags & _READERF_ENDOFSTREAM:
                break
        if pending:
            yield np.concatenate(pending)

    def close(self) -> None:
        reader, self._reader = self._reader, c_void_p()
        _release(reader)
        if self._mf_started:
            self._mf_started = False
            try:
                self._mfplat.MFShutdown()
            except OSError:
                pass
        if self._com_thread is not None and self._com_thread == threading.get_ident():
            self._com_thread = None
            self._ole32.CoUninitialize()
