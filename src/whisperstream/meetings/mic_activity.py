"""Which other processes are capturing the microphone right now.

Meeting detection polls this. It answers with process identities only, never
audio, and never logs names, paths or hosts.

- Windows: active WASAPI sessions on active capture endpoints, through pycaw.
  Each read initializes COM (MTA) on the calling thread, like the loopback
  route reader. The owning process name comes from psutil.
- macOS: CoreAudio process objects with ``kAudioProcessPropertyIsRunningInput``
  (macOS 14.4+). The owning app is the outermost ``.app`` bundle of the
  process path, so a browser's audio helper maps to the browser.

Browser hosts come from the existing Power Mode readers: the address bar of
each browser window's active tab.
"""

from __future__ import annotations

import ctypes
import logging
import os
import plistlib
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

try:
    if sys.platform != "win32":
        raise ImportError("WASAPI sessions are Windows-only")
    import comtypes
    from pycaw.api.audiopolicy import IAudioSessionControl2, IAudioSessionManager2
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator

    _WINDOWS_SESSIONS_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on non-Windows hosts
    comtypes = None  # type: ignore[assignment]
    _WINDOWS_SESSIONS_AVAILABLE = False

_E_CAPTURE = 1
_DEVICE_STATE_ACTIVE = 0x1
_CLSCTX_ALL = 0x17
_AUDIO_SESSION_STATE_ACTIVE = 1
_COINIT_MULTITHREADED = 0x0
# FaceTime's audio runs in this system daemon rather than in FaceTime itself.
_MAC_FACETIME_DAEMONS = {"avconferenced"}


@dataclass(frozen=True, slots=True)
class MicCapture:
    """One process capturing the microphone.

    ``app_key`` is the lowercase executable name on Windows (``zoom.exe``) or
    the owning bundle identifier on macOS (``us.zoom.xos``).
    """

    pid: int
    app_key: str


class MicActivityProbe(Protocol):
    def available(self) -> bool: ...

    def capturing(self, exclude_pids: Iterable[int]) -> list[MicCapture] | None:
        """Current captures, or None when the read failed."""
        ...

    def browser_hosts(self, app_key: str) -> list[str]:
        """Hosts open in the active tab of each window of the browser ``app_key``."""
        ...

    def icon(self, capture: MicCapture, host: str | None) -> str | None:
        """A data URI for the site's favicon or the app's icon, best effort."""
        ...


class UnavailableMicActivityProbe:
    def available(self) -> bool:
        return False

    def capturing(self, exclude_pids: Iterable[int]) -> list[MicCapture] | None:
        return None

    def browser_hosts(self, app_key: str) -> list[str]:
        return []

    def icon(self, capture: MicCapture, host: str | None) -> str | None:
        return None


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------


def _process_name(pid: int) -> str | None:
    try:
        import psutil

        return psutil.Process(pid).name().lower()
    except Exception:  # noqa: BLE001 - the process may have exited
        return None


def _windows_capture_pids() -> list[int]:
    initialized = False
    try:
        comtypes.CoInitializeEx(_COINIT_MULTITHREADED)
        initialized = True
    except OSError:
        pass  # already initialized in another mode on this thread
    try:
        enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
        )
        collection = enumerator.EnumAudioEndpoints(_E_CAPTURE, _DEVICE_STATE_ACTIVE)
        pids: list[int] = []
        for index in range(collection.GetCount()):
            try:
                device = collection.Item(index)
                unknown = device.Activate(IAudioSessionManager2._iid_, _CLSCTX_ALL, None)
                manager = unknown.QueryInterface(IAudioSessionManager2)
                sessions = manager.GetSessionEnumerator()
                for position in range(sessions.GetCount()):
                    control = sessions.GetSession(position)
                    if control is None or control.GetState() != _AUDIO_SESSION_STATE_ACTIVE:
                        continue
                    pid = control.QueryInterface(IAudioSessionControl2).GetProcessId()
                    if pid:
                        pids.append(int(pid))
            except Exception as exc:  # noqa: BLE001 - skip an endpoint we cannot read
                logger.debug("mic activity endpoint read failed error_type=%s", type(exc).__name__)
        return pids
    finally:
        if initialized:
            comtypes.CoUninitialize()


def _windows_top_level_windows(pids: set[int]) -> list[int]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found: list[int] = []
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def visit(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            found.append(int(hwnd))
        return len(found) < 12

    user32.EnumWindows(proc_type(visit), 0)
    return found


class WindowsMicActivityProbe:
    def available(self) -> bool:
        return sys.platform == "win32" and _WINDOWS_SESSIONS_AVAILABLE

    def capturing(self, exclude_pids: Iterable[int]) -> list[MicCapture] | None:
        if not self.available():
            return None
        excluded = set(exclude_pids)
        try:
            pids = _windows_capture_pids()
        except Exception as exc:  # noqa: BLE001 - an unreadable poll is skipped
            logger.debug("mic activity read failed error_type=%s", type(exc).__name__)
            return None
        captures: dict[int, MicCapture] = {}
        for pid in pids:
            if pid in excluded or pid in captures:
                continue
            name = _process_name(pid)
            if name:
                captures[pid] = MicCapture(pid, name)
        return list(captures.values())

    def browser_hosts(self, app_key: str) -> list[str]:
        from ..browser_domain import is_known_browser, read_active_browser_domain

        if not is_known_browser(app_key):
            return []
        try:
            import psutil

            pids = {
                proc.info["pid"]
                for proc in psutil.process_iter(["pid", "name"])
                if (proc.info.get("name") or "").lower() == app_key
            }
            hosts = []
            for hwnd in _windows_top_level_windows(pids):
                host = read_active_browser_domain(hwnd, app_key)
                if host and host not in hosts:
                    hosts.append(host)
            return hosts
        except Exception as exc:  # noqa: BLE001 - browser identity is best effort
            logger.debug("browser host read failed error_type=%s", type(exc).__name__)
            return []

    def icon(self, capture: MicCapture, host: str | None) -> str | None:
        try:
            if host:
                from ..browser_favicons import favicon_data_uri_for_domain

                return favicon_data_uri_for_domain(host)
            import psutil

            from ..app_icons import icon_data_uri_for_exe

            return icon_data_uri_for_exe(psutil.Process(capture.pid).exe())
        except Exception:  # noqa: BLE001 - icons are cosmetic
            return None


# ---------------------------------------------------------------------------
# macOS
# ---------------------------------------------------------------------------


def mac_app_key_for_path(path: str, read_bundle_id=None) -> str | None:
    """The owning app's bundle identifier for an executable path.

    Uses the outermost ``.app`` bundle, so helpers inside a browser map to the
    browser. FaceTime's audio daemon maps to FaceTime.
    """
    if not path:
        return None
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if name in _MAC_FACETIME_DAEMONS:
        return "com.apple.facetime"
    parts = path.split("/")
    for index, part in enumerate(parts):
        if part.endswith(".app"):
            bundle = "/".join(parts[: index + 1])
            reader = read_bundle_id or _read_bundle_id
            identifier = reader(bundle)
            return identifier.lower() if identifier else None
    return None


_BUNDLE_ID_CACHE: dict[str, str | None] = {}


def _read_bundle_id(bundle: str) -> str | None:
    if bundle in _BUNDLE_ID_CACHE:
        return _BUNDLE_ID_CACHE[bundle]
    identifier = None
    try:
        with (Path(bundle) / "Contents" / "Info.plist").open("rb") as handle:
            value = plistlib.load(handle).get("CFBundleIdentifier")
            identifier = value if isinstance(value, str) else None
    except Exception:  # noqa: BLE001 - unreadable bundles have no identity
        identifier = None
    if len(_BUNDLE_ID_CACHE) > 256:
        _BUNDLE_ID_CACHE.clear()
    _BUNDLE_ID_CACHE[bundle] = identifier
    return identifier


def _mac_process_path(pid: int) -> str | None:
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        buffer = ctypes.create_string_buffer(4096)
        size = libproc.proc_pidpath(ctypes.c_int(pid), buffer, ctypes.c_uint32(4096))
        return buffer.value.decode("utf-8", "replace") if size > 0 else None
    except Exception:  # noqa: BLE001 - the process may have exited
        return None


class MacMicActivityProbe:
    def __init__(self, bridge: Any = None) -> None:
        self._bridge = bridge
        self._workspace: Any = None

    def _reader(self) -> Any:
        if self._bridge is None:
            from ..macos_audio_route import _native_bridge

            self._bridge = _native_bridge()
        return self._bridge

    def available(self) -> bool:
        if sys.platform != "darwin":
            return False
        try:
            reader = self._reader()
            processes = reader.process_objects()
            # Pre-14.4 systems cannot answer the input property at all.
            return not processes or reader.process_running_input(processes[0]) is not None
        except Exception:  # noqa: BLE001
            return False

    def capturing(self, exclude_pids: Iterable[int]) -> list[MicCapture] | None:
        excluded = set(exclude_pids)
        try:
            reader = self._reader()
            captures: dict[int, MicCapture] = {}
            for process in reader.process_objects():
                if reader.process_running_input(process) is not True:
                    continue
                pid = reader.process_pid(process)
                if pid is None or pid in excluded or pid in captures:
                    continue
                key = mac_app_key_for_path(_mac_process_path(pid) or "")
                if key:
                    captures[pid] = MicCapture(pid, key)
            return list(captures.values())
        except Exception as exc:  # noqa: BLE001 - an unreadable poll is skipped
            logger.debug("mic activity read failed error_type=%s", type(exc).__name__)
            return None

    def browser_hosts(self, app_key: str) -> list[str]:
        try:
            from ..macos_app_context import (
                _BROWSER_BUNDLE_IDS,
                _NativeMacosWorkspace,
                _host_from_location,
                _native_browser_location,
            )

            if app_key not in _BROWSER_BUNDLE_IDS:
                return []
            if self._workspace is None:
                self._workspace = _NativeMacosWorkspace()
            hosts = []
            for app in self._workspace.running_applications():
                if app.bundle_identifier.lower() != app_key:
                    continue
                host = _host_from_location(_native_browser_location(app))
                if host and host not in hosts:
                    hosts.append(host)
            return hosts
        except Exception as exc:  # noqa: BLE001 - browser identity is best effort
            logger.debug("browser host read failed error_type=%s", type(exc).__name__)
            return []

    def icon(self, capture: MicCapture, host: str | None) -> str | None:
        try:
            if host:
                from ..macos_app_context import _local_favicon

                home = os.environ.get("HOME", "").strip()
                return _local_favicon(Path(home), host) if home else None
            if self._workspace is None:
                from ..macos_app_context import _NativeMacosWorkspace

                self._workspace = _NativeMacosWorkspace()
            for app in self._workspace.running_applications():
                if app.bundle_identifier.lower() == capture.app_key:
                    return app.icon_data_uri
            return None
        except Exception:  # noqa: BLE001 - icons are cosmetic
            return None


def create_mic_activity_probe() -> MicActivityProbe:
    if sys.platform == "win32":
        return WindowsMicActivityProbe()
    if sys.platform == "darwin":
        return MacMicActivityProbe()
    return UnavailableMicActivityProbe()


def own_process_ids() -> set[int]:
    """This backend, its parent shell and the Mac audio helpers."""
    pids = {os.getpid()}
    try:
        pids.add(os.getppid())
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "darwin":
        try:
            from ..macos_system_audio import active_helper_pids

            pids.update(active_helper_pids())
        except Exception:  # noqa: BLE001
            pass
    return pids


__all__ = [
    "MacMicActivityProbe",
    "MicActivityProbe",
    "MicCapture",
    "UnavailableMicActivityProbe",
    "WindowsMicActivityProbe",
    "create_mic_activity_probe",
    "mac_app_key_for_path",
    "own_process_ids",
]
