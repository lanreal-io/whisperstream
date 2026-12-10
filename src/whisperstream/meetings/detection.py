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
RELEASE_GRACE_S = 10.0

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
    key: str  # app key; browsers add the host so two sites stay distinct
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
        self._published: dict[str, Any] = {"state": "idle", "app": None, "icon": None}

    # ------------------------------------------------------------------ state

    def _reset_tracking(self) -> None:
        self._tracked: _Call | None = None
        self._last_seen: float | None = None
        self._detected_at: float | None = None
        self._suppressed: set[str] = set()
        self._attempted: set[str] = set()
        self._kept = False
        self._state = "idle"
        self._icon: str | None = None
        self._last_phase = "idle"

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._published)

    def _publish(self, state: str) -> None:
        call = self._tracked
        payload = {
            "state": state,
            "app": call.name if call is not None and state != "idle" else None,
            "icon": self._icon if state != "idle" else None,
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
                self._publish("idle")
            return dict(self._published)

    # ------------------------------------------------------------------ poll

    def _identify(self, captures: list[MicCapture]) -> _Call | None:
        tracked = self._tracked
        if tracked is not None:
            for capture in captures:
                if capture.app_key == tracked.app_key:
                    return _Call(tracked.key, tracked.app_key, tracked.name, capture, tracked.host)
        for capture in captures:
            name = MEETING_APPS.get(capture.app_key)
            if name:
                return _Call(capture.app_key, capture.app_key, name, capture)
        for capture in captures:
            if capture.app_key not in BROWSER_APPS:
                continue
            for host in self._probe.browser_hosts(capture.app_key):
                name = meeting_site_name(host)
                if name:
                    return _Call(f"{capture.app_key}|{host}", capture.app_key, name, capture, host)
        return None

    def tick(self) -> None:
        """One poll. Public for tests; the thread calls it every interval."""
        with self._lock:
            mode = self._mode()
            if mode not in ("auto", "ask") or not self._meetings_available():
                self._reset_tracking()
                self._publish("idle")
                return
            captures = self._probe.capturing(self._exclude_pids())
            if captures is None:
                return
            now = self._clock()
            phase = self._meeting_phase()
            call = self._identify(captures)
            previous_phase, self._last_phase = self._last_phase, phase

            if call is not None:
                if self._tracked is None or call.key != self._tracked.key:
                    self._icon = self._probe.icon(call.capture, call.host)
                    self._detected_at = None
                self._tracked = call
                self._last_seen = now
                self._kept = False
            elif self._tracked is not None and self._last_seen is not None:
                if now - self._last_seen >= RELEASE_GRACE_S and phase != "recording":
                    # The call is over and nothing records it: re-arm that app.
                    self._suppressed.discard(self._tracked.key)
                    self._attempted.discard(self._tracked.key)
                    self._tracked = None
                    self._last_seen = None

            if previous_phase == "recording" and phase != "recording" and call is not None:
                # The meeting was ended while the call goes on: don't ask again.
                self._suppressed.add(call.key)

            if phase == "recording":
                released = (
                    self._tracked is not None
                    and call is None
                    and self._last_seen is not None
                    and now - self._last_seen >= RELEASE_GRACE_S
                )
                if released and not self._kept:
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
