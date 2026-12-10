"""Meeting detection state machine, driven by a fake probe and clock."""

from __future__ import annotations

import pytest

from whisperstream.meetings.detection import MeetingDetector, meeting_site_name
from whisperstream.meetings.mic_activity import MicCapture


class FakeProbe:
    def __init__(self):
        self.captures: list[MicCapture] | None = []
        self.hosts: dict[str, list[str]] = {}
        self.excluded: set[int] = set()

    def available(self):
        return True

    def capturing(self, exclude_pids):
        self.excluded = set(exclude_pids)
        if self.captures is None:
            return None
        return [c for c in self.captures if c.pid not in self.excluded]

    def browser_hosts(self, app_key):
        return list(self.hosts.get(app_key, []))

    def icon(self, capture, host):
        return f"icon:{host or capture.app_key}"


class Harness:
    def __init__(self, mode="ask"):
        self.probe = FakeProbe()
        self.mode = mode
        self.available = True
        self.phase = "idle"
        self.now = 0.0
        self.events: list[dict] = []
        self.starts = 0
        self.denial: str | None = None
        self.detector = MeetingDetector(
            probe=self.probe,
            mode=lambda: self.mode,
            meetings_available=lambda: self.available,
            meeting_phase=lambda: self.phase,
            start_meeting=self._start,
            broadcast=self.events.append,
            exclude_pids=lambda: {1},
            clock=lambda: self.now,
        )

    def _start(self):
        self.starts += 1
        if self.denial is None:
            self.phase = "recording"
        return self.denial

    def tick(self, advance=2.0):
        self.now += advance
        self.detector.tick()
        return self.detector.state()["state"]


ZOOM = MicCapture(10, "zoom.exe")
CHROME = MicCapture(20, "chrome.exe")
OWN = MicCapture(1, "zoom.exe")


def test_site_names():
    assert meeting_site_name("meet.google.com") == "Google Meet"
    assert meeting_site_name("us02web.zoom.us") == "Zoom"
    assert meeting_site_name("google.com") is None
    assert meeting_site_name("evilzoom.us") is None
    assert meeting_site_name(None) is None


def test_ask_detects_meeting_app_with_name_and_icon():
    h = Harness()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"
    assert h.events[-1] == {"type": "meeting.detection", "state": "detected", "app": "Zoom", "icon": "icon:zoom.exe"}


def test_own_processes_are_excluded():
    h = Harness()
    h.probe.captures = [OWN]
    assert h.tick() == "idle"
    assert h.probe.excluded == {1}


def test_unknown_apps_and_non_meeting_sites_are_ignored():
    h = Harness()
    h.probe.captures = [MicCapture(30, "obs64.exe"), CHROME]
    h.probe.hosts = {"chrome.exe": ["youtube.com"]}
    assert h.tick() == "idle"


def test_browser_meeting_site_is_detected():
    h = Harness()
    h.probe.captures = [CHROME]
    h.probe.hosts = {"chrome.exe": ["mail.google.com", "meet.google.com"]}
    assert h.tick() == "detected"
    assert h.detector.state()["app"] == "Google Meet"
    assert h.detector.state()["icon"] == "icon:meet.google.com"


def test_not_now_quiets_until_release_then_rearms():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    assert h.detector.dismiss()["state"] == "idle"
    assert h.tick() == "idle"
    h.probe.captures = []
    for _ in range(6):
        h.tick()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"


def test_short_release_does_not_rearm():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.detector.dismiss()
    h.probe.captures = []
    h.tick()
    h.probe.captures = [ZOOM]
    assert h.tick() == "idle"


def test_ignored_prompt_hides_after_30_seconds():
    h = Harness()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"
    assert h.tick(28) == "detected"
    assert h.tick(2) == "idle"
    assert h.tick() == "idle"


def test_prompt_clears_when_the_call_releases_the_mic():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.probe.captures = []
    assert h.tick() == "idle"


def test_prompt_clears_when_a_meeting_starts_elsewhere():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.phase = "recording"
    assert h.tick() == "idle"


def test_auto_starts_once_and_settles():
    h = Harness(mode="auto")
    h.probe.captures = [ZOOM]
    assert h.tick() == "auto_started"
    assert h.starts == 1
    assert h.tick() == "idle"
    assert h.starts == 1


def test_auto_refused_start_does_not_retry_for_that_call():
    h = Harness(mode="auto")
    h.denial = "http_423"
    h.probe.captures = [ZOOM]
    assert h.tick() == "idle"
    assert h.tick() == "idle"
    assert h.starts == 1


def test_call_ended_suggestion_after_grace_and_keep():
    h = Harness(mode="auto")
    h.probe.captures = [ZOOM]
    h.tick()
    h.probe.captures = []
    assert h.tick() == "idle"
    for _ in range(4):
        h.tick()
    assert h.tick() == "ended"
    assert h.events[-1]["app"] == "Zoom"
    assert h.detector.keep()["state"] == "idle"
    assert h.tick() == "idle"
    # The app captures again, then releases: suggest again.
    h.probe.captures = [ZOOM]
    h.tick()
    h.probe.captures = []
    for _ in range(5):
        h.tick()
    assert h.detector.state()["state"] == "ended"


def test_manual_recording_also_gets_the_ended_suggestion():
    h = Harness()
    h.phase = "recording"
    h.probe.captures = [ZOOM]
    assert h.tick() == "idle"
    h.probe.captures = []
    for _ in range(5):
        h.tick()
    assert h.detector.state()["state"] == "ended"


def test_ending_the_meeting_mid_call_does_not_prompt_again():
    h = Harness()
    h.phase = "recording"
    h.probe.captures = [ZOOM]
    h.tick()
    h.phase = "processing"
    assert h.tick() == "idle"
    h.phase = "idle"
    assert h.tick() == "idle"


def test_ended_clears_when_meeting_ends():
    h = Harness(mode="auto")
    h.probe.captures = [ZOOM]
    h.tick()
    h.probe.captures = []
    for _ in range(6):
        h.tick()
    assert h.detector.state()["state"] == "ended"
    h.phase = "processing"
    assert h.tick() == "idle"


def test_failed_read_keeps_state():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.probe.captures = None
    assert h.tick() == "detected"


@pytest.mark.parametrize("mode,available", [("off", True), ("ask", False)])
def test_off_or_unavailable_is_idle(mode, available):
    h = Harness(mode=mode)
    h.available = available
    h.probe.captures = [ZOOM]
    assert h.tick() == "idle"
    assert h.starts == 0


def test_logs_never_carry_app_names(caplog):
    h = Harness()
    h.probe.captures = [CHROME]
    h.probe.hosts = {"chrome.exe": ["meet.google.com"]}
    with caplog.at_level("DEBUG"):
        h.tick()
    text = caplog.text.lower()
    assert "meet" not in text.replace("meeting", "") and "chrome" not in text
