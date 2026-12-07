"""Streaming speech probabilities for always-on segmentation."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import numpy as np
import pytest

from whisperstream.speech_gate import FRAME_SAMPLES, SpeechGate, SpeechGateSettings
from whisperstream.speech_gate_client import SpeechGateClient, SpeechStreamUnavailable
from whisperstream.stt_worker_speech_gate import SpeechGateWorkerRuntime


class ProbabilitySession:
    def __init__(self, probabilities):
        self.probabilities = iter(probabilities)
        self.inputs = []

    def run(self, outputs, inputs):
        self.inputs.append({key: value.copy() for key, value in inputs.items()})
        return np.array([[next(self.probabilities)]], dtype=np.float32), inputs["state"] + 1


def make_gate(monkeypatch, probabilities):
    session = ProbabilitySession(probabilities)
    gate = SpeechGate(SpeechGateSettings())
    monkeypatch.setattr(gate, "_load_session", lambda: session)
    return gate, session


def test_stream_returns_one_probability_per_complete_frame_and_carries_remainder(monkeypatch):
    gate, session = make_gate(monkeypatch, [0.1, 0.9, 0.8])
    first = gate.stream_probabilities(np.ones(FRAME_SAMPLES + 100, dtype=np.float32))
    assert first.tolist() == pytest.approx([0.1])
    second = gate.stream_probabilities(np.ones(FRAME_SAMPLES * 2 - 100, dtype=np.float32))
    assert second.tolist() == pytest.approx([0.9, 0.8])
    assert len(session.inputs) == 3


def test_stream_keeps_recurrent_state_across_calls(monkeypatch):
    gate, session = make_gate(monkeypatch, [0.1, 0.1])
    gate.stream_probabilities(np.ones(FRAME_SAMPLES, dtype=np.float32))
    gate.stream_probabilities(np.ones(FRAME_SAMPLES, dtype=np.float32))
    assert session.inputs[1]["state"].sum() > session.inputs[0]["state"].sum()


def test_stream_reset_clears_state_and_remainder(monkeypatch):
    gate, session = make_gate(monkeypatch, [0.1, 0.1])
    gate.stream_probabilities(np.ones(FRAME_SAMPLES + 10, dtype=np.float32))
    gate.stream_reset()
    out = gate.stream_probabilities(np.ones(FRAME_SAMPLES, dtype=np.float32))
    assert out.size == 1
    assert not session.inputs[1]["state"].any()


def test_stream_does_not_disturb_admission(monkeypatch):
    gate, _ = make_gate(monkeypatch, [0.5] + [0.9] * 4)
    gate.stream_probabilities(np.ones(FRAME_SAMPLES, dtype=np.float32))
    assert gate.has_speech(np.full(FRAME_SAMPLES * 4, 0.01, dtype=np.float32))


def test_stream_raises_on_detector_failure(monkeypatch):
    gate, _ = make_gate(monkeypatch, [float("nan")])
    with pytest.raises(ValueError):
        gate.stream_probabilities(np.ones(FRAME_SAMPLES, dtype=np.float32))


def _request(operation, body=None):
    request = MagicMock()
    request.backend = "speech_gate"
    request.operation = operation
    request.body = body or {}
    return request


def test_worker_stream_operations(monkeypatch):
    runtime = SpeechGateWorkerRuntime()
    runtime.dispatch(_request("load", {"enabled": True, "threshold": 0.2, "min_speech_ms": 96}), b"")
    calls = []
    monkeypatch.setattr(runtime._gate, "stream_probabilities",
                        lambda audio: calls.append(audio.size) or np.array([0.25, 0.5], dtype=np.float32))
    monkeypatch.setattr(runtime._gate, "stream_reset", lambda: calls.append("reset"))
    monkeypatch.setattr(
        "whisperstream.stt_worker_speech_gate.decode_audio_request",
        lambda request, payload: (np.ones(1024, dtype=np.float32), 16000),
    )
    body, _ = runtime.dispatch(_request("stream"), b"")
    assert body == {"probabilities": [0.25, 0.5]}
    body, _ = runtime.dispatch(_request("stream_reset"), b"")
    assert body == {"reset": True}
    assert calls == [1024, "reset"]


class FakeProcess:
    def __init__(self, reply=None, fail=False):
        self.reply = reply if reply is not None else {"probabilities": [0.1, 0.7]}
        self.fail = fail
        self.requests = []
        self.is_running = True

    def start(self, timeout):
        pass

    def request(self, operation, body=None, timeout=None):
        self.requests.append(operation)
        return {}

    def request_audio(self, operation, audio, sample_rate, timeout):
        self.requests.append(operation)
        if self.fail:
            raise RuntimeError("child died")
        return self.reply

    def shutdown(self, timeout):
        self.is_running = False

    def terminate_owned_worker(self, expected):
        pass


def _client(process):
    return SpeechGateClient(
        SpeechGateSettings(), diagnostic_dir=None, logger=logging.getLogger("t"),
        process_factory=lambda: process,
    )


def test_client_streams_probabilities():
    process = FakeProcess()
    client = _client(process)
    assert client.stream_probabilities(np.ones(1024, dtype=np.float32)) == [0.1, 0.7]
    client.stream_reset()
    assert process.requests == ["load", "stream", "stream_reset"]


@pytest.mark.parametrize("process", [FakeProcess(fail=True), FakeProcess(reply={"probabilities": "x"}),
                                     FakeProcess(reply={"probabilities": [2.0]})])
def test_client_stream_failure_raises_and_closes(process):
    client = _client(process)
    with pytest.raises(SpeechStreamUnavailable):
        client.stream_probabilities(np.ones(1024, dtype=np.float32))
    assert client.failed
    assert not client.is_running
