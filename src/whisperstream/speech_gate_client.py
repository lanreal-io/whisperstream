"""Native-free admission client; detector failures never become ASR failures."""
from __future__ import annotations
from dataclasses import asdict
from pathlib import Path
import logging
import time
import numpy as np
from .speech_gate_settings import SpeechGateSettings
from .stt_supervisor import default_worker_command
from .stt_worker_process import SttWorkerProcess

# A cold start spawns a Python child and loads the detector model. On a busy
# machine (the recognizer loading at the same time, antivirus scanning the
# spawn) that can take far longer than one admission request, so the two get
# separate budgets (issue 115: a 5 s shared budget timed out the cold start).
START_TIMEOUT_S = 20.0
LOAD_TIMEOUT_S = 20.0
REQUEST_TIMEOUT_S = 5.0
# After a failure the gate is bypassed (admission) or the session ends
# (stream), then a later call tries a fresh child. Backoff keeps a detector
# that cannot start from adding its cold-start wait to every decode.
RETRY_BACKOFF_S = (60.0, 300.0, 900.0)


class SpeechStreamUnavailable(RuntimeError):
    """The streaming detector failed; the always-on session must end."""


class SpeechGateClient:
    def __init__(self, settings: SpeechGateSettings, *, diagnostic_dir: Path,
                 logger: logging.Logger, timeout: float = REQUEST_TIMEOUT_S,
                 start_timeout: float = START_TIMEOUT_S,
                 load_timeout: float = LOAD_TIMEOUT_S,
                 process_factory=None, clock=time.monotonic):
        self.settings = settings
        self._process = None
        self._timeout = timeout
        self._start_timeout = start_timeout
        self._load_timeout = load_timeout
        self._logger = logger
        self._clock = clock
        self._consecutive_failures = 0
        self._retry_at: float | None = None
        self._factory = process_factory or (lambda: SttWorkerProcess(
            default_worker_command(), backend='speech_gate', diagnostic_dir=diagnostic_dir,
            cwd=Path(__file__).resolve().parents[2]))

    @property
    def failed(self) -> bool:
        """True while a recent failure keeps the detector out of use."""
        return self._retry_at is not None and self._clock() < self._retry_at

    def _record_failure(self) -> float:
        backoff = RETRY_BACKOFF_S[min(self._consecutive_failures, len(RETRY_BACKOFF_S) - 1)]
        self._consecutive_failures += 1
        self._retry_at = self._clock() + backoff
        return backoff

    def _record_success(self) -> None:
        if self._retry_at is not None:
            self._logger.info('speech_gate recovered attempts=%d', self._consecutive_failures)
        self._consecutive_failures = 0
        self._retry_at = None

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.is_running

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            try:
                process.shutdown(timeout=1.0)
            except Exception as exc:
                retry_in = self._record_failure()
                self._logger.warning(
                    "speech_gate unavailable action=bypass error_type=%s retry_in_s=%d",
                    type(exc).__name__, retry_in)
                process.terminate_owned_worker(expected=False)

    def _ensure_started(self) -> None:
        if self._process is None:
            self._process = self._factory()
            self._process.start(timeout=self._start_timeout)
            self._process.request('load', body=asdict(self.settings), timeout=self._load_timeout)

    def _fail(self, exc: Exception) -> float:
        retry_in = self._record_failure()
        state = (self._consecutive_failures, self._retry_at)
        try:
            self.close()
        except Exception:
            pass
        # A failing close() belongs to the same incident; count it once.
        self._consecutive_failures, self._retry_at = state
        return retry_in

    def _fail_stream(self, exc: Exception) -> SpeechStreamUnavailable:
        self._fail(exc)
        self._logger.warning('speech_stream unavailable action=end_session error_type=%s',
                             type(exc).__name__)
        return SpeechStreamUnavailable(type(exc).__name__)

    def stream_probabilities(self, audio: np.ndarray) -> list[float]:
        """Per-frame probabilities from a stateful stream in the child.

        Unlike admission, failure is not bypassed: there is no safe guess for
        where a pause is, so the caller ends always-on with a notice.
        """
        if self.failed:
            raise SpeechStreamUnavailable('detector previously failed')
        try:
            self._ensure_started()
            body = self._process.request_audio('stream', np.asarray(audio, dtype=np.float32),
                                               sample_rate=16000, timeout=self._timeout)
            values = body.get('probabilities')
            if not isinstance(values, list) or not all(
                    isinstance(v, (int, float)) and 0 <= v <= 1 for v in values):
                raise ValueError('Invalid speech stream reply')
            self._record_success()
            return [float(v) for v in values]
        except Exception as exc:
            raise self._fail_stream(exc) from None

    def stream_reset(self) -> None:
        if self.failed:
            raise SpeechStreamUnavailable('detector previously failed')
        try:
            self._ensure_started()
            self._process.request('stream_reset', timeout=self._timeout)
        except Exception as exc:
            raise self._fail_stream(exc) from None

    def has_speech(self, audio: np.ndarray, *, sample_rate=16000) -> bool:
        if not self.settings.enabled or self.failed or sample_rate != 16000:
            return True
        if not audio.size or not np.any(audio):
            return False
        try:
            self._ensure_started()
            body = self._process.request_audio('admit', audio, sample_rate=sample_rate,
                                               timeout=self._timeout)
            admitted = body.get('admitted')
            failed = body.get('detector_failed')
            if type(admitted) is not bool or type(failed) is not bool:
                raise ValueError('Invalid speech admission reply')
            if failed:
                raise RuntimeError('Speech detector unavailable')
            self._record_success()
            return admitted
        except Exception as exc:
            retry_in = self._fail(exc)
            self._logger.warning('speech_gate unavailable action=bypass error_type=%s retry_in_s=%d',
                                 type(exc).__name__, retry_in)
            return True
