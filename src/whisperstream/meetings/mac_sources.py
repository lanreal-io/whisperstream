"""macOS meeting capture sources (``AudioSource`` protocol).

* ``MacMicSource`` opens its own PortAudio/CoreAudio microphone stream at
  16 kHz mono, separate from dictation's ``MacosCaptureAdapter`` (which owns a
  single session), so dictation keeps working during a meeting. CoreAudio
  allows several input streams on one device. It resolves the configured
  device the way dictation does (opaque ``macos-input-`` id, then legacy name)
  and falls back to the system default, like ``WindowsMicSource``. It never
  requests microphone access: it opens only when the passive status already
  says granted.
  Blocks are placed by PortAudio's ADC capture time, not by counting samples:
  a Python stall that overflows the input buffer would otherwise pull the rest
  of the microphone timeline earlier (measured on a MacBook Air: 0.16 s early
  at the start, 0.40 s after ten minutes), so the microphone's echo appeared
  before its computer-audio reference and both echo cancellation and the bleed
  dedupe missed it. Lost samples become a short zero-filled gap instead.
* ``MacSystemAudioSource`` runs the platform-neutral ``LoopbackReader`` over a
  ``MacProcessTapClient`` (Core Audio process tap in the native helper) and a
  ``MacDefaultOutputWatch``, so its timeline, gap filling, reopen and events
  match Windows loopback exactly.
* ``SilentTapDetector`` backs a warning only. A denied System Audio Recording
  permission makes the tap deliver digital zeros instead of failing, and the
  permission status cannot always be read. When it reads ``unknown`` (or
  ``not-determined``, since the prompt can be answered "Don't Allow" during the
  meeting) and the computer channel has been exact zeros for about 12 s while
  another process is running audio output, the source reports
  ``SILENT_SUSPECT``; the first non-zero sample reports ``AUDIBLE``. Capture is
  never stopped or downgraded: a quiet call looks the same.

Audio and device identities are never logged.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from ..permission_contract import PermissionState
from .capture_session import (
    _NS,
    SAMPLE_RATE,
    AudioCallback,
    AudioSource,
    EventCallback,
    MeetingCaptureUnavailableError,
    MicArrivalTimeline,
    SourceEvent,
    SourceEventKind,
    meeting_capture_capability,
)

logger = logging.getLogger(__name__)

_MIC_REFUSED = frozenset({
    PermissionState.NOT_DETERMINED,
    PermissionState.DENIED,
    PermissionState.RESTRICTED,
})
_SYSTEM_AUDIO_REFUSED = frozenset({
    PermissionState.DENIED,
    PermissionState.RESTRICTED,
    PermissionState.UNSUPPORTED,
})
# Statuses that do not confirm the tap can hear anything.
_SYSTEM_AUDIO_UNCONFIRMED = frozenset({PermissionState.UNKNOWN, PermissionState.NOT_DETERMINED})

SILENT_SUSPECT_SECONDS = 12.0
_SILENT_RECHECK_SECONDS = 1.0


class SilentTapDetector:
    """Digital zeros for too long while something plays: a likely denied tap.

    ``feed`` takes each timeline block (16 kHz) and returns ``True`` when the
    suspicion starts, ``False`` when non-zero audio clears it, else ``None``.
    ``output_running`` is asked at most once per second of zeros past the
    threshold; any failure counts as "not running".
    """

    def __init__(
        self,
        output_running: Callable[[], bool],
        *,
        threshold_s: float = SILENT_SUSPECT_SECONDS,
        recheck_s: float = _SILENT_RECHECK_SECONDS,
    ) -> None:
        self._output_running = output_running
        self._threshold = int(threshold_s * SAMPLE_RATE)
        self._recheck = max(1, int(recheck_s * SAMPLE_RATE))
        self._zeros = 0
        self._next_check = self._threshold
        self.suspect = False

    def feed(self, block: np.ndarray) -> bool | None:
        if block.size == 0:
            return None
        if np.any(block):
            self._zeros = 0
            self._next_check = self._threshold
            if self.suspect:
                self.suspect = False
                return False
            return None
        self._zeros += int(block.size)
        if self.suspect or self._zeros < self._next_check:
            return None
        self._next_check = self._zeros + self._recheck
        try:
            running = bool(self._output_running())
        except Exception:  # noqa: BLE001 - unreadable means no warning
            running = False
        if running:
            self.suspect = True
            return True
        return None


def _output_running_elsewhere() -> bool:
    import os

    from ..macos_audio_route import mac_output_running_elsewhere
    from ..macos_system_audio import active_helper_pids

    return mac_output_running_elsewhere(exclude_pids={os.getpid(), *active_helper_pids()})


def _microphone_permission() -> PermissionState:
    from ..macos_capture import _query_microphone_permission_state

    return _query_microphone_permission_state()


def _refresh_portaudio() -> bool:
    from ..macos_capture import refresh_portaudio_devices

    return refresh_portaudio_devices()


def _resolve_mac_mic(selection: Any) -> tuple[int, ...]:
    """PortAudio candidate indices for the configured microphone; () = default."""
    from ..macos_capture import _NativeCoreAudioBridge, _query_native_input_devices

    # Also brings PortAudio's device list and default input up to date.
    records = _query_native_input_devices(_NativeCoreAudioBridge())
    if selection is None or selection.uses_system_default:
        return ()
    chosen = None
    if selection.preferred_id is not None:
        chosen = next((r for r in records if r.logical_id == selection.preferred_id), None)
    elif selection.legacy_name is not None:
        matches = [r for r in records if r.name.casefold() == selection.legacy_name.casefold()]
        chosen = matches[0] if len(matches) == 1 else next((r for r in matches if r.is_default), None)
    return tuple(chosen.candidate_indices) if chosen is not None else ()


# 20 ms blocks keep the callback at 50 Hz (CoreAudio otherwise delivers about
# 15 frames, roughly 1000 Python callbacks a second).
MIC_BLOCK_SAMPLES = 320


def _capture_ns(time_info: Any, now_ns: int) -> int | None:
    """A block's first-sample capture time on the session clock, if PortAudio says.

    Maps through the callback's own ``currentTime`` so the stream clock's base
    does not matter.
    """
    adc = getattr(time_info, "inputBufferAdcTime", 0.0) or 0.0
    current = getattr(time_info, "currentTime", 0.0) or 0.0
    if adc <= 0.0 or current <= 0.0 or not 0.0 <= current - adc < 1.0:
        return None
    return now_ns - int((current - adc) * _NS)


class MacMicSource:
    """A separate CoreAudio microphone stream for meetings (16 kHz mono float32)."""

    def __init__(
        self,
        selection: Any = None,
        *,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        permission: Callable[[], PermissionState] = _microphone_permission,
        resolve: Callable[[Any], tuple[int, ...]] = _resolve_mac_mic,
        refresh: Callable[[], bool] = _refresh_portaudio,
        sd_module: Any = None,
        fallback_to_default: bool = True,
    ) -> None:
        self._selection = selection
        self._fallback = fallback_to_default
        self._clock = clock_ns
        self._permission = permission
        self._resolve = resolve
        self._refresh = refresh
        self._sd = sd_module
        self._stream: Any = None
        self._stopping = False
        self._overflows = 0
        self._timeline: MicArrivalTimeline | None = None

    def start(self, *, origin_ns: int, on_audio: AudioCallback, on_event: EventCallback) -> None:
        state = self._permission()
        if state in _MIC_REFUSED:
            # Meetings never prompt; dictation onboarding owns the request.
            raise PermissionError("microphone access not granted")
        sd = self._sd
        if sd is None:
            import sounddevice as sd  # noqa: PLC0415 - native import only when recording

        # Placed like the Windows microphone, but from PortAudio's capture
        # time: that time is derived from the callback's arrival, so a
        # callback delayed by the GIL reads as captured late. The timeline
        # ignores lateness that does not last a second and re-anchors early
        # blocks at once, so only real drift or lost samples move the mic.
        timeline = self._timeline = MicArrivalTimeline()

        def callback(indata, frames, time_info, status) -> None:
            block = np.asarray(indata, dtype=np.float32).reshape(-1).copy()
            now_ns = self._clock()
            if status is not None and getattr(status, "input_overflow", False):
                self._overflows += 1
                timeline.reset_window()
            captured = _capture_ns(time_info, now_ns)
            if captured is None:  # no timing info: the block ended about now
                captured = now_ns - block.size * _NS // SAMPLE_RATE
            measured = max(0, int((captured - origin_ns) * SAMPLE_RATE // _NS))
            on_audio(block, timeline.place(block.size, measured + block.size))

        def finished() -> None:
            if not self._stopping:
                on_event(SourceEvent(SourceEventKind.FAILED))

        try:
            self._open_first(sd, callback, finished)
        except Exception as exc:
            # PortAudio may hold a stale CoreAudio ID for a mic that
            # re-enumerated (#107). Reload its device list once, unless another
            # stream is open, and resolve again.
            if not self._refresh():
                raise
            logger.info("meeting microphone retrying after device refresh reason=%s", type(exc).__name__)
            self._open_first(sd, callback, finished)

    def _open_first(self, sd: Any, callback: Any, finished: Any) -> None:
        candidates: list[int | None] = list(self._resolve(self._selection))
        # A mid-meeting switch to a chosen device fails rather than quietly
        # recording the default.
        if self._fallback:
            candidates.append(None)
        elif not candidates:
            raise RuntimeError("meeting microphone device not found")
        last: Exception | None = None
        for device in candidates:
            try:
                self._stream = self._open(sd, device, callback, finished)
                if device is None and len(candidates) > 1:
                    logger.warning("meeting microphone selected device failed fallback=system_default")
                return
            except Exception as exc:  # noqa: BLE001 - try the next candidate
                last = exc
        assert last is not None
        raise last

    @staticmethod
    def _open(sd: Any, device: int | None, callback: Any, finished: Any) -> Any:
        from ..macos_capture import portaudio_open_guard

        settings = sd.CoreAudioSettings(
            change_device_parameters=False, fail_if_conversion_required=False, conversion_quality="max"
        )
        with portaudio_open_guard():  # no PortAudio reload until the stream exists
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device,
                blocksize=MIC_BLOCK_SAMPLES,
                callback=callback, finished_callback=finished, extra_settings=settings,
            )
        try:
            stream.start()
        except Exception:
            stream.close(ignore_errors=True)
            raise
        if int(round(float(stream.samplerate))) != SAMPLE_RATE:
            stream.close(ignore_errors=True)
            raise RuntimeError("meeting microphone rejected the sample rate")
        return stream

    def stop(self) -> None:
        self._stopping = True
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close(ignore_errors=True)
                reanchors = self._timeline.reanchors if self._timeline is not None else 0
                if self._overflows or reanchors:
                    logger.info("meeting microphone timing overflows=%d reanchors=%d",
                                self._overflows, reanchors)


class MacSystemAudioSource:
    """Computer audio through a Core Audio process tap, via ``LoopbackReader``."""

    def __init__(
        self,
        *,
        reader_factory: Callable[..., Any] | None = None,
        permission: Callable[[], PermissionState] | None = None,
        route: Callable[[], Any] | None = None,
        output_running: Callable[[], bool] = _output_running_elsewhere,
        silence_threshold_s: float = SILENT_SUSPECT_SECONDS,
    ) -> None:
        self._reader_factory = reader_factory
        self._permission = permission
        self._route = route
        self._output_running = output_running
        self._silence_threshold_s = silence_threshold_s
        self._reader: Any = None

    def start(self, *, origin_ns: int, on_audio: AudioCallback, on_event: EventCallback) -> None:
        from ..windows_loopback_capture import LoopbackEventKind, LoopbackReader

        if self._permission is None:
            from ..macos_system_audio import system_audio_permission_state as permission
        else:
            permission = self._permission
        state = permission()
        if state in _SYSTEM_AUDIO_REFUSED:
            # A denied tap records silence; report it as unavailable instead.
            logger.info("meeting system audio skipped permission=%s", state.value)
            raise PermissionError("system audio recording not allowed")

        mapping = {
            LoopbackEventKind.DISCONTINUITY: SourceEventKind.DISCONTINUITY,
            LoopbackEventKind.UNAVAILABLE: SourceEventKind.INTERRUPTED,
            LoopbackEventKind.RECOVERED: SourceEventKind.RECOVERED,
            LoopbackEventKind.ROUTE: SourceEventKind.ROUTE,
        }
        if self._reader_factory is not None:
            factory = self._reader_factory
        else:
            from ..macos_audio_route import MacDefaultOutputWatch
            from ..macos_system_audio import TAP_STALL_TIMEOUT_S, MacProcessTapClient

            def factory(**kwargs: Any) -> Any:
                # The tap never goes quiet the way WASAPI loopback does, so
                # idle zero fill only has to cover a stall. With the default
                # 200 ms margin a late backlog (helper, pipe and reader
                # thread) was filled over and then appended late, moving the
                # reference behind the echo for the rest of the epoch.
                kwargs.setdefault("idle_margin_s", TAP_STALL_TIMEOUT_S + 0.5)
                return LoopbackReader(
                    client_factory=MacProcessTapClient,
                    device_watch_factory=MacDefaultOutputWatch,
                    **kwargs,
                )

        detector = (
            SilentTapDetector(self._output_running, threshold_s=self._silence_threshold_s)
            if state in _SYSTEM_AUDIO_UNCONFIRMED else None
        )

        def audio(block: Any, start: int) -> None:
            on_audio(block, start)
            if detector is None:
                return
            change = detector.feed(np.asarray(block))
            if change is not None:
                logger.info("meeting system audio silent_suspect=%s", "true" if change else "false")
                on_event(SourceEvent(SourceEventKind.SILENT if change else SourceEventKind.AUDIBLE, start))

        self._reader = factory(
            on_audio=audio,
            # Same mapping as WindowsLoopbackSource; the client's output_route
            # arrives as a ROUTE event on every open (device change included).
            on_event=lambda ev: (
                on_event(SourceEvent(mapping[ev.kind], ev.sample, getattr(ev, "route", None)))
                if ev.kind in mapping else None
            ),
            origin_ns=origin_ns,
        )
        self._reader.start()

    def output_route(self) -> str:
        """Where computer audio is playing, for the echo-cancellation skip.

        Returns the echo-cancellation route value ("speakers", "headphones" or
        "unknown"); only "headphones" skips the canceller.
        """
        from ..macos_audio_route import aec_route_value

        return aec_route_value(self._route_reader())

    def _route_reader(self) -> Any:
        if self._route is not None:
            return self._route()
        from ..macos_audio_route import mac_output_route

        return mac_output_route()

    def stop(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and not reader.stop():
            logger.warning("meeting system audio reader did not stop in time")


def mac_capture_sources(
    mic_selection: Any = None, *, computer_audio: bool = True
) -> tuple[AudioSource, AudioSource | None]:
    """Production sources for ``MeetingCaptureSession`` on macOS."""
    capability = meeting_capture_capability()
    if not capability.available:
        raise MeetingCaptureUnavailableError("meeting capture unavailable on this platform")
    computer = MacSystemAudioSource() if computer_audio and capability.computer_audio else None
    return MacMicSource(mic_selection), computer


def mac_meeting_mic(mic_selection: Any = None) -> AudioSource:
    """A mid-meeting replacement microphone: the chosen device or an error.

    With no device chosen it is the system default, as at start."""
    chosen = mic_selection is not None and bool(
        getattr(mic_selection, "preferred_id", None) or getattr(mic_selection, "legacy_name", None)
    )
    return MacMicSource(mic_selection, fallback_to_default=not chosen)


__all__ = ["MacMicSource", "MacSystemAudioSource", "SilentTapDetector", "mac_capture_sources", "mac_meeting_mic"]
