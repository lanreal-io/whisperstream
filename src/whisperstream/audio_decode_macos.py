"""macOS ExtAudioFile decoder for file import (M4A and other OS formats).

Uses AudioToolbox's ExtAudioFile through ctypes, with no extra dependency:
setting a 16 kHz mono float client format makes ExtAudioFile decode, downmix
and resample itself. This is the same OS decoder AVFoundation uses. Nothing is
written to disk.

This module never receives, returns, or logs transcript text.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import POINTER, byref, c_void_p
from pathlib import Path
from typing import Iterator

import numpy as np

from .audio_stream import BLOCK_SECONDS, AudioDecodeError, AudioStream, DecoderUnavailable

SAMPLE_RATE = 16_000


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


_kExtAudioFileProperty_ClientDataFormat = _fourcc("cfmt")
_kAudioFormatLinearPCM = _fourcc("lpcm")
_kAudioFormatFlagIsFloat = 1 << 0
_kAudioFormatFlagIsPacked = 1 << 3


class AudioStreamBasicDescription(ctypes.Structure):
    _fields_ = [
        ("mSampleRate", ctypes.c_double),
        ("mFormatID", ctypes.c_uint32),
        ("mFormatFlags", ctypes.c_uint32),
        ("mBytesPerPacket", ctypes.c_uint32),
        ("mFramesPerPacket", ctypes.c_uint32),
        ("mBytesPerFrame", ctypes.c_uint32),
        ("mChannelsPerFrame", ctypes.c_uint32),
        ("mBitsPerChannel", ctypes.c_uint32),
        ("mReserved", ctypes.c_uint32),
    ]


class AudioBuffer(ctypes.Structure):
    _fields_ = [
        ("mNumberChannels", ctypes.c_uint32),
        ("mDataByteSize", ctypes.c_uint32),
        ("mData", c_void_p),
    ]


class AudioBufferList(ctypes.Structure):
    _fields_ = [("mNumberBuffers", ctypes.c_uint32), ("mBuffers", AudioBuffer * 1)]


def client_format() -> AudioStreamBasicDescription:
    """16 kHz mono packed float32, the format every block is delivered in."""
    return AudioStreamBasicDescription(
        mSampleRate=float(SAMPLE_RATE),
        mFormatID=_kAudioFormatLinearPCM,
        mFormatFlags=_kAudioFormatFlagIsFloat | _kAudioFormatFlagIsPacked,
        mBytesPerPacket=4,
        mFramesPerPacket=1,
        mBytesPerFrame=4,
        mChannelsPerFrame=1,
        mBitsPerChannel=32,
        mReserved=0,
    )


def _libraries():
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core.CFURLCreateFromFileSystemRepresentation.argtypes = [
        c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool,
    ]
    core.CFURLCreateFromFileSystemRepresentation.restype = c_void_p
    core.CFRelease.argtypes = [c_void_p]
    core.CFRelease.restype = None
    toolbox = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
    toolbox.ExtAudioFileOpenURL.argtypes = [c_void_p, POINTER(c_void_p)]
    toolbox.ExtAudioFileOpenURL.restype = ctypes.c_int32
    toolbox.ExtAudioFileSetProperty.argtypes = [c_void_p, ctypes.c_uint32, ctypes.c_uint32, c_void_p]
    toolbox.ExtAudioFileSetProperty.restype = ctypes.c_int32
    toolbox.ExtAudioFileRead.argtypes = [c_void_p, POINTER(ctypes.c_uint32), POINTER(AudioBufferList)]
    toolbox.ExtAudioFileRead.restype = ctypes.c_int32
    toolbox.ExtAudioFileDispose.argtypes = [c_void_p]
    toolbox.ExtAudioFileDispose.restype = ctypes.c_int32
    return core, toolbox


class ExtAudioFileStream(AudioStream):
    """Decode *path* with ExtAudioFile; raises DecoderUnavailable if it can't."""

    decoder = "ext_audio_file"
    sample_rate = SAMPLE_RATE

    def __init__(self, path: Path) -> None:
        self._file = c_void_p()
        try:
            core, self._toolbox = _libraries()
        except OSError:
            raise DecoderUnavailable("ext_audio_file") from None
        encoded = os.fsencode(str(path))
        url = core.CFURLCreateFromFileSystemRepresentation(None, encoded, len(encoded), False)
        if not url:
            raise DecoderUnavailable("ext_audio_file")
        try:
            status = self._toolbox.ExtAudioFileOpenURL(url, byref(self._file))
        finally:
            core.CFRelease(url)
        if status != 0 or not self._file:
            self._file = c_void_p()
            raise DecoderUnavailable("ext_audio_file")
        fmt = client_format()
        status = self._toolbox.ExtAudioFileSetProperty(
            self._file, _kExtAudioFileProperty_ClientDataFormat, ctypes.sizeof(fmt), byref(fmt)
        )
        if status != 0:
            self.close()
            raise DecoderUnavailable("ext_audio_file")

    def blocks(self) -> Iterator[np.ndarray]:
        capacity = SAMPLE_RATE * BLOCK_SECONDS
        buffer = (ctypes.c_float * capacity)()
        while True:
            frames = ctypes.c_uint32(capacity)
            buffers = AudioBufferList(1)
            buffers.mBuffers[0] = AudioBuffer(1, capacity * 4, ctypes.cast(buffer, c_void_p))
            status = self._toolbox.ExtAudioFileRead(self._file, byref(frames), byref(buffers))
            if status != 0:
                raise AudioDecodeError("ext_audio_file_read_failed")
            if frames.value == 0:
                return
            count = min(frames.value, capacity)
            yield np.ctypeslib.as_array(buffer)[:count].copy()

    def close(self) -> None:
        handle, self._file = self._file, c_void_p()
        if handle:
            self._toolbox.ExtAudioFileDispose(handle)
