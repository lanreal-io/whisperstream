"""Stand-in for the streaming import seam in import-operation tests.

``ImportOperation`` decodes and transcribes each file through
``audio_stream.transcribe_audio_file``. Tests that only care about admission,
persistence, enhancement or failure reporting replace it with a loader that
returns ``(waveform, sample_rate)`` (or raises), followed by one call to the
recognizer's ``transcribe``. Engines that are mocks should return themselves
from ``for_language`` so their ``transcribe`` stub is the one called.
"""
from __future__ import annotations

from typing import Callable

import numpy as np

from whisperstream import audio_stream
from whisperstream.chunking import StreamCancelled


def stub_import_audio(monkeypatch, loader: Callable) -> None:
    def fake(path, recognizer, *, keep_audio, should_continue=None):
        waveform, sample_rate = loader(path, None)
        if should_continue is not None and not should_continue():
            raise StreamCancelled()
        text = recognizer.transcribe(waveform, sample_rate=sample_rate)
        samples = None
        if keep_audio and isinstance(waveform, np.ndarray):
            samples = audio_stream._to_int16(waveform.reshape(-1))
        return audio_stream.ImportedAudio(text, sample_rate, samples)

    monkeypatch.setattr(audio_stream, "transcribe_audio_file", fake)
