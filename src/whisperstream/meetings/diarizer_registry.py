"""Which diarizer runs a meeting's speaker pass.

Every engine implements the same contract: given a prepared 16 kHz mono PCM16
WAV, return timed ``SpeakerTurn`` values with non-negative integer speaker
labels (``diarization.Diarizer``). An engine also says how to make its models
available and whether it can run on this machine.

Nemotron 3 Diarization is the only engine (on Windows through NeMo-Speech.cpp,
on Mac through FluidAudio). Platform adapters register it by calling
``register_engine`` from their own module; ``_load_platform_engines`` imports
those modules when they exist. A platform without an adapter, or one whose
runtime is missing, has no engine: the meeting then finishes without speaker
labels (``diarization_models_unavailable``). There is deliberately no fallback
engine; the sherpa-onnx baseline was removed because it over-split real
meetings.

Selection (``meeting_diarizer`` config): ``auto`` tries registered engines in
``PREFERENCE`` order; an explicit id tries only that engine. The controller
moves on to the next engine when one fails.

DO NOT LOG paths, turn timings or speaker counts per meeting.
"""
from __future__ import annotations

import importlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .diarization import Diarizer, DiarizerStream

NEMOTRON_ENGINE_ID = "nemotron3"
AUTO = "auto"
ENGINE_IDS: tuple[str, ...] = (NEMOTRON_ENGINE_ID,)
SELECTIONS: tuple[str, ...] = (AUTO, *ENGINE_IDS)
# Tried in this order in ``auto``.
PREFERENCE: tuple[str, ...] = (NEMOTRON_ENGINE_ID,)

# Modules that register platform engines, one per platform (each registers only
# where its runtime exists). Missing modules are skipped.
_PLATFORM_ENGINE_MODULES: tuple[str, ...] = (
    "whisperstream.meetings.diarizer_nemotron_windows",  # NeMo-Speech.cpp (Vulkan/CPU)
    "whisperstream.meetings.diarizer_nemotron_mac",      # FluidAudio CoreML
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DiarizerEngine:
    """One diarizer the speaker pass can use.

    ``ensure`` downloads anything missing (raw-byte progress, cancellable) and
    returns the options ``make().diarize`` expects. ``available`` is a cheap,
    content-free check that the runtime exists on this platform; it must not
    download or load models. ``stream``, when set, opens one channel's live
    session (``diarization.DiarizerStream``) from the same options, so speakers
    are labelled during the meeting; ``None`` means after-meeting only.
    ``models_present``, when set, is a cheap check that ``ensure`` would not
    download; ``None`` means the engine cannot tell (it is never prefetched).
    """

    id: str
    available: Callable[[], bool]
    ensure: Callable[..., Any]
    make: Callable[[], Diarizer]
    stream: Callable[[Any], DiarizerStream] | None = None
    models_present: Callable[[], bool] | None = None


_engines: dict[str, DiarizerEngine] = {}
_registry_lock = threading.Lock()
_platform_loaded = False


def register_engine(engine: DiarizerEngine) -> None:
    if engine.id not in ENGINE_IDS:
        raise ValueError("unknown diarizer engine id")
    with _registry_lock:
        _engines[engine.id] = engine


def unregister_engine(engine_id: str) -> None:
    """Test helper: remove a registered engine."""
    with _registry_lock:
        _engines.pop(engine_id, None)


def _load_platform_engines() -> None:
    global _platform_loaded
    if _platform_loaded:
        return
    _platform_loaded = True
    for name in _PLATFORM_ENGINE_MODULES:
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                _logger.warning("diarizer adapter import failed error_type=%s", type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - an adapter must never break meetings
            _logger.warning("diarizer adapter import failed error_type=%s", type(exc).__name__)


def _is_available(engine: DiarizerEngine) -> bool:
    try:
        return bool(engine.available())
    except Exception as exc:  # noqa: BLE001 - treat a failing probe as unavailable
        _logger.warning("diarizer availability probe failed engine=%s error_type=%s",
                        engine.id, type(exc).__name__)
        return False


def normalized_selection(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in SELECTIONS else AUTO


def resolve_engines(selection: Any) -> list[DiarizerEngine]:
    """Available engines to try in order for ``selection`` (possibly none)."""

    _load_platform_engines()
    choice = normalized_selection(selection)
    with _registry_lock:
        engines = dict(_engines)
    order = PREFERENCE if choice == AUTO else (choice,)
    ordered: list[DiarizerEngine] = []
    for engine_id in order:
        engine = engines.get(engine_id)
        if engine is not None and _is_available(engine):
            ordered.append(engine)
    return ordered


__all__ = [
    "AUTO", "DiarizerEngine", "ENGINE_IDS", "NEMOTRON_ENGINE_ID", "PREFERENCE", "SELECTIONS",
    "normalized_selection", "register_engine", "resolve_engines", "unregister_engine",
]
