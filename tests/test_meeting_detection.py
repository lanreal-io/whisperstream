"""Meeting detection state machine, driven by a fake probe and clock."""

from __future__ import annotations

import pytest

from whisperstream.meetings.detection import MeetingDetector, meeting_site_name
from whisperstream.browser_domain import PageIdentity
from whisperstream.meetings.mic_activity import MicCapture


class FakeProbe:
    def __init__(self):
        self.captures: list[MicCapture] | None = []
        self.hosts: dict[str, list[str]] = {}
        self.windows: dict[str, list[str] | None] = {}
        self.excluded: set[int] = set()

    def available(self):
        return True

    def capturing(self, exclude_pids):
        self.excluded = set(exclude_pids)
        if self.captures is None:
            return None
        return [c for c in self.captures if c.pid not in self.excluded]

    def browser_pages(self, app_key):
        # A plain host string is one page on that site; a tuple names the page.
        pages = []
        for entry in self.hosts.get(app_key, []):
            host, page = entry if isinstance(entry, tuple) else (entry, "/")
            pages.append(PageIdentity(host, page))
        return pages

    def meeting_windows(self, app_key):
        return self.windows.get(app_key)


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


def test_ask_detects_meeting_app_with_name():
    h = Harness()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"
    assert h.events[-1] == {"type": "meeting.detection", "state": "detected", "app": "Zoom"}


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
    h.tick(advance=1.0)
    h.probe.captures = [ZOOM]
    assert h.tick(advance=0.5) == "idle"


def test_one_poll_without_the_mic_rearms():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.detector.dismiss()
    h.probe.captures = []
    h.tick()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"


def test_leaving_and_joining_after_a_short_release_prompts_again():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.tick()
    h.detector.dismiss()
    h.probe.captures = []
    h.tick()
    h.tick()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"


def test_back_to_back_browser_meetings_prompt_without_a_release():
    h = Harness()
    h.probe.captures = [CHROME]
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-a")]}
    assert h.tick() == "detected"
    h.detector.dismiss()
    assert h.tick() == "idle"
    # The meeting tab goes to the back: still the same call, still quiet.
    h.probe.hosts = {"chrome.exe": [("mail.google.com", "inbox")]}
    assert h.tick() == "idle"
    # Straight into the next meeting; Chrome never releases the mic.
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-b")]}
    assert h.tick() == "detected"


def test_joining_the_next_meeting_while_recording_suggests_ending():
    h = Harness()
    h.phase = "recording"
    h.probe.captures = [CHROME]
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-a")]}
    assert h.tick() == "idle"
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-b")]}
    assert h.tick() == "ended"
    # Keep recording: the recording now covers room B and stays quiet.
    assert h.detector.keep()["state"] == "idle"
    assert h.tick() == "idle"
    # Ending it while room B goes on doesn't ask about room B again.
    h.phase = "idle"
    assert h.tick() == "idle"


def test_ending_the_old_recording_prompts_for_the_new_meeting():
    h = Harness()
    h.phase = "recording"
    h.probe.captures = [CHROME]
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-a")]}
    h.tick()
    h.probe.hosts = {"chrome.exe": [("meet.google.com", "room-b")]}
    assert h.tick() == "ended"
    h.phase = "idle"
    assert h.tick() == "detected"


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


def test_zoom_leave_and_join_is_a_new_call_by_window():
    # Zoom gave the mic back within 2.6 s but opened a new meeting window.
    h = Harness()
    h.probe.captures = [ZOOM]
    h.probe.windows = {"zoom.exe": ["w1"]}
    assert h.tick() == "detected"
    h.detector.dismiss()
    assert h.tick() == "idle"
    h.probe.captures = []
    h.probe.windows = {"zoom.exe": []}
    h.tick(advance=1.3)
    h.probe.captures = [ZOOM]
    h.probe.windows = {"zoom.exe": ["w2"]}
    assert h.tick(advance=1.3) == "detected"


def test_unreadable_zoom_window_keeps_the_call():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.probe.windows = {"zoom.exe": ["w1"]}
    h.tick()
    h.detector.dismiss()
    h.probe.windows = {"zoom.exe": None}
    assert h.tick() == "idle"
    h.probe.windows = {"zoom.exe": []}
    assert h.tick() == "idle"
    h.probe.windows = {"zoom.exe": ["w1"]}
    assert h.tick() == "idle"


def test_zoom_window_read_late_is_the_same_call():
    h = Harness()
    h.probe.captures = [ZOOM]
    h.probe.windows = {"zoom.exe": None}
    assert h.tick() == "detected"
    h.detector.dismiss()
    h.probe.windows = {"zoom.exe": ["w1"]}
    assert h.tick() == "idle"


def test_not_now_never_waits_behind_a_slow_poll():
    import threading
    import time as _time

    h = Harness()
    h.probe.captures = [ZOOM]
    assert h.tick() == "detected"
    release = threading.Event()
    original = h.probe.capturing

    def slow(exclude_pids):
        release.wait(5)  # an app stalling Accessibility mid-poll
        return original(exclude_pids)

    h.probe.capturing = slow
    poll = threading.Thread(target=h.tick)
    poll.start()
    _time.sleep(0.05)
    started = _time.monotonic()
    assert h.detector.dismiss()["state"] == "idle"
    assert _time.monotonic() - started < 0.5
    release.set()
    poll.join(5)
    # The poll that finishes afterwards keeps the dismissal.
    assert h.detector.state()["state"] == "idle"
