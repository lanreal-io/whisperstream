"""Mic-activity probes for meeting detection, with native reads faked."""

from __future__ import annotations

from whisperstream.meetings import mic_activity
from whisperstream.meetings.mic_activity import (
    MacMicActivityProbe,
    MicCapture,
    WindowsMicActivityProbe,
    mac_app_key_for_path,
)


def test_mac_app_key_uses_outermost_bundle():
    seen = []

    def read(bundle):
        seen.append(bundle)
        return {"/Applications/Google Chrome.app": "com.google.Chrome"}.get(bundle)

    path = (
        "/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework"
        "/Helpers/Google Chrome Helper.app/Contents/MacOS/Google Chrome Helper"
    )
    assert mac_app_key_for_path(path, read) == "com.google.chrome"
    assert seen == ["/Applications/Google Chrome.app"]


def test_mac_app_key_special_cases():
    assert mac_app_key_for_path("/usr/libexec/avconferenced", lambda _b: None) == "com.apple.facetime"
    assert mac_app_key_for_path("/usr/bin/some-tool", lambda _b: "x") is None
    assert mac_app_key_for_path("", lambda _b: "x") is None
    assert mac_app_key_for_path("/Applications/Odd.app/Contents/MacOS/Odd", lambda _b: None) is None


class _FakeMacBridge:
    def __init__(self, rows):
        self._rows = rows  # object id -> (pid, running_input)

    def process_objects(self):
        return tuple(self._rows)

    def process_pid(self, process):
        return self._rows[process][0]

    def process_running_input(self, process):
        return self._rows[process][1]


def test_mac_probe_excludes_own_and_idle_processes(monkeypatch):
    bridge = _FakeMacBridge({1: (100, True), 2: (200, False), 3: (300, True), 4: (100, True)})
    paths = {100: "/Applications/zoom.us.app/Contents/MacOS/zoom.us", 300: "/opt/own"}
    monkeypatch.setattr(mic_activity, "_mac_process_path", lambda pid: paths.get(pid))
    monkeypatch.setattr(mic_activity, "_read_bundle_id", lambda bundle: "us.zoom.xos")
    probe = MacMicActivityProbe(bridge)
    assert probe.capturing(exclude_pids={300}) == [MicCapture(100, "us.zoom.xos")]


def test_mac_probe_read_failure_returns_none():
    class Broken:
        def process_objects(self):
            raise OSError("boom")

    assert MacMicActivityProbe(Broken()).capturing(()) is None


def test_mac_probe_unavailable_before_14_4(monkeypatch):
    monkeypatch.setattr(mic_activity.sys, "platform", "darwin")
    assert MacMicActivityProbe(_FakeMacBridge({1: (5, None)})).available() is False
    assert MacMicActivityProbe(_FakeMacBridge({1: (5, False)})).available() is True


def test_windows_probe_maps_pids_and_excludes_own(monkeypatch):
    monkeypatch.setattr(mic_activity.sys, "platform", "win32")
    monkeypatch.setattr(mic_activity, "_WINDOWS_SESSIONS_AVAILABLE", True)
    monkeypatch.setattr(mic_activity, "_windows_capture_pids", lambda: [10, 11, 10, 12])
    names = {10: "zoom.exe", 11: "python.exe", 12: None}
    monkeypatch.setattr(mic_activity, "_process_name", lambda pid: names[pid])
    probe = WindowsMicActivityProbe()
    assert probe.capturing(exclude_pids={11}) == [MicCapture(10, "zoom.exe")]


def test_windows_probe_read_failure_returns_none(monkeypatch):
    monkeypatch.setattr(mic_activity.sys, "platform", "win32")
    monkeypatch.setattr(mic_activity, "_WINDOWS_SESSIONS_AVAILABLE", True)

    def broken():
        raise OSError("com")

    monkeypatch.setattr(mic_activity, "_windows_capture_pids", broken)
    assert WindowsMicActivityProbe().capturing(()) is None


def test_windows_browser_pages_skip_non_browsers():
    assert WindowsMicActivityProbe().browser_pages("zoom.exe") == []


def test_meeting_window_titles_are_zoom_meeting_windows_only():
    from whisperstream.meetings.mic_activity import is_meeting_window_title

    assert is_meeting_window_title("us.zoom.xos", "Zoom Meeting")
    assert is_meeting_window_title("zoom.exe", "Zoom-Meeting")
    assert not is_meeting_window_title("us.zoom.xos", "Zoom Workplace")
    assert not is_meeting_window_title("us.zoom.xos", "")
    assert not is_meeting_window_title("com.microsoft.teams2", "Zoom Meeting")


def test_windows_meeting_windows_skip_apps_without_fixed_titles():
    assert WindowsMicActivityProbe().meeting_windows("ms-teams.exe") is None
