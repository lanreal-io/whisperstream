"""Meeting detection: notice a call starting in another app and offer to record.

A poll thread asks the mic-activity probe which other processes capture the
microphone every two seconds, recognizes meeting apps and meeting sites, and
publishes one content-free state for the meeting indicator:

- ``idle``: nothing to show.
- ``detected``: Ask first mode, a call started and no meeting is recording.
  Not now, or 30 seconds without an answer, quiets that app until it releases
  the microphone.
- ``auto_started``: Record automatically started the meeting (shown briefly).
- ``ended``: a meeting is recording and the call app has held no microphone
  capture for 10 seconds. It never stops the recording; Keep recording clears
  it until that app captures again.

Logs carry states only, never app names or hosts.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .mic_activity import MicActivityProbe, MicCapture

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 2.0
PROMPT_TIMEOUT_S = 30.0
# How long the mic must be released before the call counts as over for the
# "Call ended" suggestion: long enough to ride out a device switch.
RELEASE_GRACE_S = 10.0
# How long the mic must be released before a quieted call re-arms: one poll
# without it. Leaving one call and joining the next can give the mic back
# within about 2.6 s (Zoom, measured 2026-12-10), so a longer wait misses
# back-to-back meetings; a brief mic drop mid-call (switching devices) may
# re-prompt after Not now, which costs less than a missed meeting (owner).
REARM_GRACE_S = 2.0

# Desktop meeting apps: Windows executable names and macOS bundle identifiers.
MEETING_APPS: dict[str, str] = {
    "zoom.exe": "Zoom",
    "ms-teams.exe": "Teams",
    "teams.exe": "Teams",
    "slack.exe": "Slack",
    "webex.exe": "Webex",
    "ciscocollabhost.exe": "Webex",
    "webexmta.exe": "Webex",
    "us.zoom.xos": "Zoom",
    "com.microsoft.teams2": "Teams",
    "com.microsoft.teams": "Teams",
    "com.tinyspeck.slackmacgap": "Slack",
    "com.cisco.webexmeetingsapp": "Webex",
    "com.webex.meetingmanager": "Webex",
    "com.apple.facetime": "FaceTime",
}

BROWSER_APPS = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "com.apple.safari",
        "com.google.chrome",
        "com.microsoft.edgemac",
        "com.brave.browser",
        "org.chromium.chromium",
        "org.mozilla.firefox",
    }
)

# Meeting sites by host; a leading dot matches any subdomain.
MEETING_HOSTS: tuple[tuple[str, str], ...] = (
    ("meet.google.com", "Google Meet"),
    ("teams.microsoft.com", "Teams"),
    ("teams.live.com", "Teams"),
    ("teams.cloud.microsoft", "Teams"),
    ("zoom.us", "Zoom"),
    (".zoom.us", "Zoom"),
    ("app.slack.com", "Slack"),
    (".webex.com", "Webex"),
    ("whereby.com", "Whereby"),
    ("meet.jit.si", "Jitsi Meet"),
)

DETECTION_MODES = ("auto", "ask", "off")


def meeting_site_name(host: str | None) -> str | None:
    if not host:
        return None
    host = host.lower().strip(".")
    for pattern, name in MEETING_HOSTS:
        if pattern.startswith("."):
            if host.endswith(pattern):
                return name
        elif host == pattern:
            return name
    return None


@dataclass(frozen=True, slots=True)
class _Call:
    key: str  # app key; browsers add the host and page so two rooms stay distinct
    app_key: str
    name: str
    capture: MicCapture
    host: str | None = None


class MeetingDetector:
    """Owns the poll thread and the published detection state."""

    def __init__(
        self,
        *,
        probe: MicActivityProbe,
        mode: Callable[[], str],
        meetings_available: Callable[[], bool],
        meeting_phase: Callable[[], str],
        start_meeting: Callable[[], str | None],
        broadcast: Callable[[dict[str, Any]], None],
        exclude_pids: Callable[[], set[int]],
        clock: Callable[[], float] = time.monotonic,
        interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._probe = probe
        self._mode = mode
        self._meetings_available = meetings_available
        self._meeting_phase = meeting_phase
        self._start_meeting = start_meeting
        self._broadcast = broadcast
        self._exclude_pids = exclude_pids
        self._clock = clock
        self._interval = interval_s
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._reset_tracking()
        self._published: dict[str, Any] = {"state": "idle", "app": None}

    # ------------------------------------------------------------------ state

    def _reset_tracking(self) -> None:
        self._tracked: _Call | None = None
        self._last_seen: float | None = None
        self._detected_at: float | None = None
        self._suppressed: set[str] = set()
        self._attempted: set[str] = set()
        self._kept = False
        self._recorded_key: str | None = None
        self._state = "idle"
        self._last_phase = "idle"

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._published)

    def _publish(self, state: str) -> None:
        call = self._tracked
        payload = {
            "state": state,
            "app": call.name if call is not None and state != "idle" else None,
        }
        self._state = state
        if payload == self._published:
            return
        self._published = payload
        logger.info("meeting detection state=%s", state)
        try:
            self._broadcast({"type": "meeting.detection", **payload})
        except Exception as exc:  # noqa: BLE001 - publication is best effort
            logger.debug("meeting detection broadcast failed error_type=%s", type(exc).__name__)

    # ------------------------------------------------------------------ actions

    def dismiss(self) -> dict[str, Any]:
        """Not now: quiet this call until its app releases the microphone."""
        with self._lock:
            if self._state in ("detected", "auto_started") and self._tracked is not None:
                self._suppressed.add(self._tracked.key)
                self._publish("idle")
            return dict(self._published)

    def keep(self) -> dict[str, Any]:
        """Keep recording: clear the call-ended suggestion."""
        with self._lock:
            if self._state == "ended":
                self._kept = True
                # After a switch, the recording now covers the current call.
                if self._tracked is not None:
                    self._recorded_key = self._tracked.key
                self._publish("idle")
            return dict(self._published)

    # ------------------------------------------------------------------ poll

    def _identify(self, captures: list[MicCapture], tracked: _Call | None) -> _Call | None:
        """The call on the microphone, preferring the one already tracked.

        Browser calls are told apart by page and Zoom calls by meeting window,
        so leaving one meeting and joining the next is a new call even when the
        microphone comes straight back. When that evidence isn't visible (a
        meeting tab in the back, an unreadable window) the tracked call goes on.
        """
        calls: list[_Call] = []
        for capture in captures:
            name = MEETING_APPS.get(capture.app_key)
            if name:
                windows = self._probe.meeting_windows(capture.app_key)
                if windows:
                    for window in sorted(windows):
                        key = f"{capture.app_key}|win:{window}"
                        calls.append(_Call(key, capture.app_key, name, capture))
                elif tracked is not None and tracked.app_key == capture.app_key:
                    calls.append(_Call(tracked.key, tracked.app_key, tracked.name, capture))
                else:
                    calls.append(_Call(capture.app_key, capture.app_key, name, capture))
                continue
            if capture.app_key not in BROWSER_APPS:
                continue
            found = False
            for page in self._probe.browser_pages(capture.app_key):
                site = meeting_site_name(page.host)
                if site:
                    found = True
                    key = f"{capture.app_key}|{page.host}|{page.page}"
                    calls.append(_Call(key, capture.app_key, site, capture, page.host))
            if not found and tracked is not None and tracked.app_key == capture.app_key:
                calls.append(_Call(tracked.key, tracked.app_key, tracked.name, capture, tracked.host))
        if tracked is not None:
            for call in calls:
                if call.key == tracked.key:
                    return call
        return calls[0] if calls else None

    def tick(self) -> None:
        """One poll. Public for tests; the thread calls it every interval.

        The probe reads (Core Audio, Accessibility) run outside the
        lock: an app busy setting up a call can stall Accessibility for
        seconds, and Not now must never wait behind that.
        """
        with self._lock:
            mode = self._mode()
            if mode not in ("auto", "ask") or not self._meetings_available():
                self._reset_tracking()
                self._publish("idle")
                return
            tracked = self._tracked
        started = time.perf_counter()
        captures = self._probe.capturing(self._exclude_pids())
        if captures is None:
            return
        call = self._identify(captures, tracked)
        duration_ms = int((time.perf_counter() - started) * 1000)
        if duration_ms >= 1000:
            logger.info("meeting detection poll=slow duration_ms=%d", duration_ms)
        with self._lock:
            if self._tracked is not tracked:
                return  # Detection was reset meanwhile; the next poll starts over.
            now = self._clock()
            phase = self._meeting_phase()
            previous_phase, self._last_phase = self._last_phase, phase

            if call is not None:
                previous = self._tracked
                if (
                    previous is not None
                    and previous.key == previous.app_key
                    and call.app_key == previous.app_key
                    and call.key != previous.key
                ):
                    # The window became readable mid-call: same call, sharper key.
                    if previous.key in self._suppressed:
                        self._suppressed.add(call.key)
                    if previous.key in self._attempted:
                        self._attempted.add(call.key)
                    if self._recorded_key == previous.key:
                        self._recorded_key = call.key
                    self._suppressed.discard(previous.key)
                    self._attempted.discard(previous.key)
                    self._tracked = previous = call
                if self._tracked is None or call.key != self._tracked.key:
                    if self._tracked is not None:
                        # A different call took over: the old one is over.
                        self._suppressed.discard(self._tracked.key)
                        self._attempted.discard(self._tracked.key)
                    self._detected_at = None
                self._tracked = call
                self._last_seen = now
                self._kept = False
            elif self._tracked is not None and self._last_seen is not None:
                if now - self._last_seen >= REARM_GRACE_S and phase != "recording":
                    # The call is over and nothing records it: re-arm that app.
                    self._suppressed.discard(self._tracked.key)
                    self._attempted.discard(self._tracked.key)
                    self._tracked = None
                    self._last_seen = None

            if previous_phase == "recording" and phase != "recording":
                if call is not None and call.key == self._recorded_key:
                    # The meeting was ended while its call goes on: don't ask
                    # again. A newer call (joined back to back) still asks.
                    self._suppressed.add(call.key)
                self._recorded_key = None

            if phase == "recording":
                if self._recorded_key is None and call is not None:
                    self._recorded_key = call.key
                released = (
                    self._tracked is not None
                    and call is None
                    and self._last_seen is not None
                    and now - self._last_seen >= RELEASE_GRACE_S
                )
                # Joined another call while recording this one: this one is over.
                switched = (
                    call is not None
                    and self._recorded_key is not None
                    and call.key != self._recorded_key
                )
                if (released or switched) and not self._kept:
                    self._publish("ended")
                else:
                    self._publish("idle")
                return

            if phase != "idle" or call is None or call.key in self._suppressed:
                self._publish("idle")
                return

            if mode == "auto":
                if call.key in self._attempted:
                    self._publish("idle")
                    return
                self._attempted.add(call.key)
                denial = self._start_meeting()
                if denial is None:
                    self._last_phase = "recording"
                    self._recorded_key = call.key
                    self._publish("auto_started")
                else:
                    logger.info("meeting detection auto_start=refused code=%s", denial)
                    self._publish("idle")
                return

            if self._detected_at is None:
                self._detected_at = now
            if now - self._detected_at >= PROMPT_TIMEOUT_S:
                self._suppressed.add(call.key)
                self._publish("idle")
                return
            self._publish("detected")

    # ------------------------------------------------------------------ thread

    def sync(self) -> None:
        """Run the poll thread exactly while detection is on and possible."""
        wanted = self._mode() in ("auto", "ask") and self._probe.available()
        if wanted:
            self.start()
        else:
            self.stop()
            with self._lock:
                self._reset_tracking()
                self._publish("idle")

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._thread = threading.Thread(
                target=self._run, args=(stop_event,), name="meeting-detection", daemon=True
            )
            self._thread.start()
            logger.info("meeting detection monitor=started")

    def stop(self) -> None:
        with self._lock:
            if self._stop_event is not None:
                self._stop_event.set()
                logger.info("meeting detection monitor=stopped")
            self._stop_event = None
            self._thread = None

    def close(self) -> None:
        self.stop()

    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - one bad poll never ends detection
                logger.warning("meeting detection poll=failed error_type=%s", type(exc).__name__)
            stop_event.wait(self._interval)


__all__ = [
    "BROWSER_APPS",
    "DETECTION_MODES",
    "MEETING_APPS",
    "MEETING_HOSTS",
    "MeetingDetector",
    "meeting_site_name",
]
