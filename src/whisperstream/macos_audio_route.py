"""macOS default-output route: what the person is listening on.

Meetings use this for two things:

* **Echo-cancellation skip.** ``mac_output_is_headphones()`` is True only when
  every output device currently playing audio (the default output plus any
  other device running somewhere, since a call app can play on a device that
  is not the default) is clearly headphones: a headset terminal, or a
  Bluetooth device whose output stream reports a headphone terminal. Then the
  microphone cannot hear the call and echo cancellation is skipped. A wired
  jack or a USB-C to 3.5 mm adapter reports headphones whatever is plugged in,
  speakers included (as on Windows), so those stay unknown. Everything else,
  including other Bluetooth and unknown devices, keeps echo cancellation on:
  running it without echo costs little, while skipping it on speakers lets the
  call bleed into the microphone channel.
* **Other playback.** ``mac_output_running_elsewhere()`` says whether another
  process is running audio output (``kAudioProcessPropertyIsRunningOutput``),
  for the silent-tap warning. The device-level ``DeviceIsRunningSomewhere``
  cannot answer that: the tap's own aggregate device keeps the default output
  running.
* **Device-change watch.** ``MacDefaultOutputWatch`` reports when the default
  output device changes, so the computer-audio tap reopens on the new device
  (the same ``DeviceWatch`` contract as the Windows loopback reader).

Classification is pure and platform-neutral; only ``_NativeOutputRouteBridge``
loads CoreAudio. Reads are passive (no device parameter is changed, no prompt).
Device names and UIDs are never logged or returned.

Apple references (CoreAudio ``AudioHardware.h`` / ``AudioHardwareBase.h``):
``kAudioHardwarePropertyDefaultOutputDevice``, ``kAudioDevicePropertyTransportType``,
``kAudioDevicePropertyDataSource``, ``kAudioDevicePropertyStreams``,
``kAudioStreamPropertyTerminalType``, ``kAudioHardwarePropertyDevices``,
``kAudioDevicePropertyDeviceIsRunningSomewhere``,
``kAudioHardwarePropertyProcessObjectList``, ``kAudioProcessPropertyPID`` and
``kAudioProcessPropertyIsRunningOutput`` (macOS 14.2+), plus
``kAudioProcessPropertyIsRunningInput`` (macOS 14.4+) for meeting detection.
"""

from __future__ import annotations

import ctypes
import logging
import platform
import threading
import time
from collections.abc import Callable, Iterable
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

_CORE_AUDIO_FRAMEWORK = Path("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
_AUDIO_OBJECT_SYSTEM = 1
_AUDIO_OBJECT_UNKNOWN = 0


def _fourcc(value: str) -> int:
    return int.from_bytes(value.encode("ascii"), "big")


_SCOPE_GLOBAL = _fourcc("glob")
_SCOPE_OUTPUT = _fourcc("outp")
_ELEMENT_MAIN = 0
_SELECTOR_DEFAULT_OUTPUT = _fourcc("dOut")
_SELECTOR_TRANSPORT = _fourcc("tran")
_SELECTOR_DATA_SOURCE = _fourcc("ssrc")
_SELECTOR_STREAMS = _fourcc("stm#")
_SELECTOR_TERMINAL = _fourcc("term")
_SELECTOR_DEVICES = _fourcc("dev#")
_SELECTOR_RUNNING_SOMEWHERE = _fourcc("gone")
_SELECTOR_PROCESSES = _fourcc("prs#")
_SELECTOR_PROCESS_PID = _fourcc("ppid")
_SELECTOR_PROCESS_RUNNING_OUTPUT = _fourcc("piro")
_SELECTOR_PROCESS_RUNNING_INPUT = _fourcc("piri")

# kAudioDeviceTransportType* values.
TRANSPORT_BUILT_IN = _fourcc("bltn")
TRANSPORT_BLUETOOTH = _fourcc("blue")
TRANSPORT_BLUETOOTH_LE = _fourcc("blea")
TRANSPORT_USB = _fourcc("usb ")
TRANSPORT_HDMI = _fourcc("hdmi")
TRANSPORT_DISPLAYPORT = _fourcc("dprt")
TRANSPORT_AIRPLAY = _fourcc("airp")
TRANSPORT_THUNDERBOLT = _fourcc("thun")
TRANSPORT_FIREWIRE = _fourcc("1394")
TRANSPORT_PCI = _fourcc("pci ")
TRANSPORT_AVB = _fourcc("eavb")
_EXTERNAL_TRANSPORTS = frozenset({
    TRANSPORT_USB, TRANSPORT_HDMI, TRANSPORT_DISPLAYPORT, TRANSPORT_AIRPLAY,
    TRANSPORT_THUNDERBOLT, TRANSPORT_FIREWIRE, TRANSPORT_PCI, TRANSPORT_AVB,
})

# Built-in output data sources.
DATA_SOURCE_HEADPHONES = _fourcc("hdpn")
DATA_SOURCE_INTERNAL_SPEAKER = _fourcc("ispk")

# kAudioStreamTerminalType* values (USB Audio terminal types).
TERMINAL_SPEAKER = 0x0301
TERMINAL_HEADPHONES = 0x0302
TERMINAL_HEADSET = 0x0402


class OutputRoute(str, Enum):
    HEADPHONES = "headphones"
    SPEAKERS = "speakers"      # built-in speakers
    BLUETOOTH = "bluetooth"    # headphones or a speaker; macOS does not say which
    EXTERNAL = "external"      # USB, HDMI, DisplayPort, AirPlay and similar
    UNKNOWN = "unknown"        # virtual or aggregate devices, or a failed read


def classify_output_route(
    *,
    transport: int | None,
    data_source: int | None,
    terminals: tuple[int, ...] = (),
) -> OutputRoute:
    """Classify the default output from passive CoreAudio properties."""
    bluetooth = transport in (TRANSPORT_BLUETOOTH, TRANSPORT_BLUETOOTH_LE)
    if TERMINAL_HEADSET in terminals or (bluetooth and TERMINAL_HEADPHONES in terminals):
        return OutputRoute.HEADPHONES
    if data_source == DATA_SOURCE_HEADPHONES or TERMINAL_HEADPHONES in terminals:
        # A jack or adapter: headphones or speakers, it cannot tell.
        return OutputRoute.UNKNOWN
    if bluetooth:
        return OutputRoute.BLUETOOTH
    if data_source == DATA_SOURCE_INTERNAL_SPEAKER or TERMINAL_SPEAKER in terminals:
        return OutputRoute.SPEAKERS if transport in (None, TRANSPORT_BUILT_IN) else OutputRoute.EXTERNAL
    if transport == TRANSPORT_BUILT_IN:
        return OutputRoute.SPEAKERS
    if transport in _EXTERNAL_TRANSPORTS:
        return OutputRoute.EXTERNAL
    return OutputRoute.UNKNOWN


def combine_routes(routes: Iterable[OutputRoute]) -> OutputRoute:
    """One route for several playing outputs: headphones only if all are.

    Otherwise the most echo-prone kind wins: speakers, then external, then
    Bluetooth, then unknown.
    """
    seen = list(routes)
    if seen and all(route is OutputRoute.HEADPHONES for route in seen):
        return OutputRoute.HEADPHONES
    for route in (OutputRoute.SPEAKERS, OutputRoute.EXTERNAL, OutputRoute.BLUETOOTH):
        if route in seen:
            return route
    return OutputRoute.UNKNOWN


def route_skips_echo_cancellation(route: OutputRoute) -> bool:
    """Only clear headphones skip echo cancellation (see module docstring)."""
    return route is OutputRoute.HEADPHONES


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = (
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    )


class OutputRouteBridge(Protocol):
    def default_output_device(self) -> int | None: ...

    def transport_type(self, device: int) -> int | None: ...

    def data_source(self, device: int) -> int | None: ...

    def output_terminal_types(self, device: int) -> tuple[int, ...]: ...

    # Optional; a bridge without them reports the default output only:
    #   running_output_devices() -> tuple[int, ...]
    #   process_objects() -> tuple[int, ...]
    #   process_pid(process) -> int | None
    #   process_running_output(process) -> bool


class _NativeOutputRouteBridge:
    """Passive CoreAudio property reads for the default output device."""

    def __init__(self) -> None:
        if platform.system() != "Darwin":
            raise RuntimeError("CoreAudio output route requires macOS")
        audio = ctypes.CDLL(str(_CORE_AUDIO_FRAMEWORK))
        audio.AudioObjectGetPropertyDataSize.argtypes = [
            ctypes.c_uint32, ctypes.POINTER(_AudioObjectPropertyAddress),
            ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
        ]
        audio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
        audio.AudioObjectGetPropertyData.argtypes = [
            ctypes.c_uint32, ctypes.POINTER(_AudioObjectPropertyAddress),
            ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        audio.AudioObjectGetPropertyData.restype = ctypes.c_int32
        self._audio = audio

    def _u32(self, object_id: int, selector: int, scope: int = _SCOPE_GLOBAL) -> int | None:
        address = _AudioObjectPropertyAddress(selector, scope, _ELEMENT_MAIN)
        value = ctypes.c_uint32(0)
        size = ctypes.c_uint32(ctypes.sizeof(value))
        status = self._audio.AudioObjectGetPropertyData(
            object_id, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)
        )
        return int(value.value) if status == 0 else None

    def _ids(self, object_id: int, selector: int, scope: int = _SCOPE_GLOBAL) -> tuple[int, ...]:
        address = _AudioObjectPropertyAddress(selector, scope, _ELEMENT_MAIN)
        size = ctypes.c_uint32(0)
        if self._audio.AudioObjectGetPropertyDataSize(
            object_id, ctypes.byref(address), 0, None, ctypes.byref(size)
        ) != 0 or size.value == 0:
            return ()
        count = size.value // ctypes.sizeof(ctypes.c_uint32)
        ids = (ctypes.c_uint32 * count)()
        if self._audio.AudioObjectGetPropertyData(
            object_id, ctypes.byref(address), 0, None, ctypes.byref(size), ids
        ) != 0:
            return ()
        return tuple(int(i) for i in ids[: size.value // ctypes.sizeof(ctypes.c_uint32)])

    def running_output_devices(self) -> tuple[int, ...]:
        """Devices with output streams that are running in some process."""
        return tuple(
            device for device in self._ids(_AUDIO_OBJECT_SYSTEM, _SELECTOR_DEVICES)
            if self._ids(device, _SELECTOR_STREAMS, _SCOPE_OUTPUT)
            and self._u32(device, _SELECTOR_RUNNING_SOMEWHERE) == 1
        )

    def process_objects(self) -> tuple[int, ...]:
        return self._ids(_AUDIO_OBJECT_SYSTEM, _SELECTOR_PROCESSES)

    def process_pid(self, process: int) -> int | None:
        raw = self._u32(process, _SELECTOR_PROCESS_PID)
        return None if raw is None else ctypes.c_int32(raw).value  # pid_t

    def process_running_output(self, process: int) -> bool:
        return self._u32(process, _SELECTOR_PROCESS_RUNNING_OUTPUT) == 1

    def process_running_input(self, process: int) -> bool | None:
        """Whether the process is capturing audio; None when unreadable (pre-14.4)."""
        raw = self._u32(process, _SELECTOR_PROCESS_RUNNING_INPUT)
        return None if raw is None else raw == 1

    def default_output_device(self) -> int | None:
        device = self._u32(_AUDIO_OBJECT_SYSTEM, _SELECTOR_DEFAULT_OUTPUT)
        return device if device not in (None, _AUDIO_OBJECT_UNKNOWN) else None

    def transport_type(self, device: int) -> int | None:
        return self._u32(device, _SELECTOR_TRANSPORT)

    def data_source(self, device: int) -> int | None:
        return self._u32(device, _SELECTOR_DATA_SOURCE, _SCOPE_OUTPUT)

    def output_terminal_types(self, device: int) -> tuple[int, ...]:
        terminals: list[int] = []
        for stream in self._ids(device, _SELECTOR_STREAMS, _SCOPE_OUTPUT):
            terminal = self._u32(stream, _SELECTOR_TERMINAL)
            if terminal is not None:
                terminals.append(terminal)
        return tuple(terminals)


_bridge_lock = threading.Lock()
_bridge: OutputRouteBridge | None = None


def _native_bridge() -> OutputRouteBridge:
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = _NativeOutputRouteBridge()
        return _bridge


def _device_route(reader: OutputRouteBridge, device: int) -> OutputRoute:
    return classify_output_route(
        transport=reader.transport_type(device),
        data_source=reader.data_source(device),
        terminals=reader.output_terminal_types(device),
    )


def mac_output_route(bridge: OutputRouteBridge | None = None) -> OutputRoute:
    """Classify where audio plays: the default output plus every running output.

    ``UNKNOWN`` when the default output cannot be read. A failed read of the
    running devices falls back to the default output alone.
    """
    try:
        reader = bridge or _native_bridge()
        device = reader.default_output_device()
        if device is None:
            return OutputRoute.UNKNOWN
        devices = [device]
        running = getattr(reader, "running_output_devices", None)
        if callable(running):
            try:
                devices += [d for d in running() if d != device]
            except Exception as exc:  # noqa: BLE001 - the default output still counts
                logger.debug("mac running outputs read failed error_type=%s", type(exc).__name__)
        return combine_routes(_device_route(reader, d) for d in devices)
    except Exception as exc:  # noqa: BLE001 - a failed read means unknown
        logger.debug("mac output route read failed error_type=%s", type(exc).__name__)
        return OutputRoute.UNKNOWN


def mac_output_running_elsewhere(
    bridge: OutputRouteBridge | None = None, *, exclude_pids: Iterable[int] = ()
) -> bool:
    """Whether a process other than ``exclude_pids`` is running audio output.

    False when it cannot be read: the caller only warns on a positive answer.
    """
    try:
        reader: Any = bridge or _native_bridge()
        excluded = set(exclude_pids)
        for process in reader.process_objects():
            if reader.process_pid(process) in excluded:
                continue
            if reader.process_running_output(process):
                return True
        return False
    except Exception as exc:  # noqa: BLE001 - unreadable means no warning
        logger.debug("mac process output read failed error_type=%s", type(exc).__name__)
        return False


def aec_route_value(route: OutputRoute) -> str:
    """The meeting echo-cancellation route value: speakers, headphones or unknown.

    Built-in and external speakers are "speakers"; Bluetooth is "unknown"
    because macOS cannot tell AirPods from a Bluetooth speaker. Both keep echo
    cancellation on; only "headphones" skips it.
    """
    if route is OutputRoute.HEADPHONES:
        return "headphones"
    if route in (OutputRoute.SPEAKERS, OutputRoute.EXTERNAL):
        return "speakers"
    return "unknown"


def mac_output_is_headphones(bridge: OutputRouteBridge | None = None) -> bool:
    """True when echo cancellation can be skipped because output is headphones."""
    return route_skips_echo_cancellation(mac_output_route(bridge))


class MacDefaultOutputWatch:
    """``DeviceWatch`` for the loopback reader: did the default output change?

    Polls the default output device id, at most every ``interval_s``; the
    reader calls ``consume`` on every step.
    """

    def __init__(
        self,
        bridge: OutputRouteBridge | None = None,
        *,
        interval_s: float = 0.25,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bridge = bridge or _native_bridge()
        self._interval = interval_s
        self._clock = clock
        self._device = self._bridge.default_output_device()
        self._next = self._clock() + interval_s

    def consume(self) -> bool:
        now = self._clock()
        if now < self._next:
            return False
        self._next = now + self._interval
        device = self._bridge.default_output_device()
        if device is None or device == self._device:
            return False
        self._device = device
        return True

    def close(self) -> None:
        return None


__all__ = [
    "MacDefaultOutputWatch",
    "OutputRoute",
    "OutputRouteBridge",
    "aec_route_value",
    "classify_output_route",
    "combine_routes",
    "mac_output_is_headphones",
    "mac_output_route",
    "mac_output_running_elsewhere",
    "route_skips_echo_cancellation",
]
