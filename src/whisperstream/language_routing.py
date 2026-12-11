"""Language and selection-mode STT routing (Python source of truth).

In Automatic mode, the selected language decides the exact local STT artifact
to download and run. In Manual mode, ``stt_backend`` plus ``parakeet_model``
pin the exact compatible artifact. The language becomes a per-call decode hint
only for Manual Qwen when ``qwen_force_language`` is enabled; otherwise both
Parakeet v3 and Qwen3-ASR auto-detect spoken language at inference time.

Two local backends with overlapping language coverage:

* **Parakeet TDT v3** -- 25 European languages. ``en`` ships as its own v2
  (English-only) model; every other Parakeet language uses v3 (multilingual).
* **Qwen3-ASR 0.6B** -- 30 languages (East/SE Asian + Hindi + Arabic + Persian +
  Macedonian + most of Europe).

Union = 39 languages. Classification: 16 dual-support, 9 Parakeet-only,
14 Qwen-only.

These sets MUST stay in sync with:
* ``SUPPORTED_LANGUAGES`` in ``config_manager.py`` (their union),
* ``PARAKEET_LANGUAGES`` / ``QWEN_LANGUAGES`` in
  ``frontend/src/lib/languages.ts``,
* ``DOWNLOAD_REGISTRY`` + ``model_id_for_parakeet`` in ``model_downloader.py``
  (the Parakeet v2/v3 variant mapping).

``stt_factory._resolve_backend`` remains the authority for the *active* backend
(config field + env override). This module answers the orthogonal question "which
backend *should* serve this language" so callers can validate or auto-select.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast

Backend = Literal["parakeet", "qwen", "cohere"]
SelectionMode = Literal["automatic", "manual"]

# 25 Parakeet TDT v3 languages.
PARAKEET_LANGUAGES: frozenset[str] = frozenset({
    "bg", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de",
    "el", "hu", "it", "lv", "lt", "mt", "pl", "pt", "ro", "sk",
    "sl", "es", "sv", "ru", "uk",
})

# 30 Qwen3-ASR 0.6B languages (research.md confirmed set).
QWEN_LANGUAGES: frozenset[str] = frozenset({
    "zh", "en", "yue", "ar", "de", "fr", "es", "pt", "id", "it",
    "ko", "ru", "th", "vi", "ja", "tr", "hi", "ms", "nl", "sv",
    "da", "fi", "pl", "cs", "fil", "fa", "el", "hu", "mk", "ro",
})

# Cohere Transcribe requires one explicit language per stream and supports 14.
COHERE_LANGUAGES: frozenset[str] = frozenset({
    "ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl",
    "pl", "pt", "vi", "zh",
})

# ISO code -> the value Qwen actually honors when forcing a language via
# OfflineStream.set_option("language", <value>). This is the **English language
# NAME**, NOT the ISO code: an empirical sweep on the official 0.6B model (CPU,
# greedy) confirmed English names bias output (e.g. "Japanese" flips a clip to
# Japanese; "Russian" to Cyrillic) while ISO codes ("ja"/"ru") are largely
# inert. The Qwen3-ASR model card corroborates it (`language="English"` /
# `language=["Chinese", "English"]`). Map covers all 30 QWEN_LANGUAGES.
QWEN_LANGUAGE_NAMES: dict[str, str] = {
    "zh": "Chinese", "en": "English", "yue": "Cantonese", "ar": "Arabic",
    "de": "German", "fr": "French", "es": "Spanish", "pt": "Portuguese",
    "id": "Indonesian", "it": "Italian", "ko": "Korean", "ru": "Russian",
    "th": "Thai", "vi": "Vietnamese", "ja": "Japanese", "tr": "Turkish",
    "hi": "Hindi", "ms": "Malay", "nl": "Dutch", "sv": "Swedish",
    "da": "Danish", "fi": "Finnish", "pl": "Polish", "cs": "Czech",
    "fil": "Filipino", "fa": "Persian", "el": "Greek", "hu": "Hungarian",
    "mk": "Macedonian", "ro": "Romanian",
}

# Parakeet model variants. en -> v2 (English-only); everything else -> v3
# (multilingual). Mirrors getParakeetModel() in languages.ts and
# model_id_for_parakeet() in model_downloader.py. The v2/v3 split is never
# user-visible -- the picker only ever exposes Parakeet vs Qwen.
PARAKEET_V2_MODEL = "nemo-parakeet-tdt-0.6b-v2"
PARAKEET_V3_MODEL = "nemo-parakeet-tdt-0.6b-v3"
QWEN_ARTIFACT = "qwen3-asr-0.6b-int8"
# Cohere Transcribe 1 (sherpa-onnx). Retained for installed users; its legacy
# name stays ``COHERE_ARTIFACT`` because persisted configs and APIs use it.
COHERE_ARTIFACT = "cohere-transcribe-03-2026-int8"
COHERE_T1_ARTIFACT = COHERE_ARTIFACT
# Cohere Transcribe 2 family (Lanreal ONNX export, onnxruntime worker).
COHERE2_NANO_ARTIFACT = "cohere-transcribe-2-nano-int8"
COHERE2_ARTIFACT = "cohere-transcribe-2-int8"
COHERE_ARTIFACTS: tuple[str, ...] = (
    COHERE2_NANO_ARTIFACT, COHERE2_ARTIFACT, COHERE_T1_ARTIFACT,
)
COHERE2_ARTIFACTS: frozenset[str] = frozenset({COHERE2_NANO_ARTIFACT, COHERE2_ARTIFACT})

# Automatic lineups. A config written before lineups existed is lineup 1 and
# keeps its exact recommendation (Parakeet/Qwen). New installs get lineup 2,
# which recommends Transcribe 2 Nano wherever it supports the language.
LINEUP_LEGACY = 1
LINEUP_COHERE2 = 2
LATEST_LINEUP = LINEUP_COHERE2

# Transcribe 2 and Nano can detect the spoken language: their decoder prompt
# takes <|unklang|> in place of the language token (the model's chat template).
# DETECT_LANGUAGE is that choice as a per-decode language value; no other model
# accepts it. New installs start with detection on only when this is True;
# existing installs keep the language they set; a saved config without the
# setting that never chose a language starts with it too.
DETECT_LANGUAGE = "auto"
NEW_INSTALLS_DETECT_LANGUAGE = True
# Platforms (sys.platform values) whose Transcribe 2 runtime can decode with
# detection. Elsewhere the setting is kept but decodes use the set language.
DETECT_LANGUAGE_PLATFORMS: frozenset[str] = frozenset({
    "win32",  # Windows ONNX worker prompts with <|unklang|>
    "darwin",  # FluidAudio: macos_stt_manager sends no language (<|unklang|>)
})


def decode_language(artifact: str, language: str | None, detect: bool) -> str | None:
    """The language one decode asks for: detection on Transcribe 2 and Nano, else ``language``."""
    return DETECT_LANGUAGE if detect and artifact in COHERE2_ARTIFACTS else language


@dataclass(frozen=True, slots=True)
class SttSelection:
    """A normalized persisted STT selection.

    ``artifact`` is exact even though the UI groups both Parakeet artifacts
    into one user-facing model. ``parakeet_model`` remains populated while
    Qwen is selected so switching back can retain the last known variant.
    """

    mode: SelectionMode
    backend: Backend
    artifact: str
    parakeet_model: str
    qwen_force_language: bool
    # Last Cohere artifact, retained like ``parakeet_model`` while another
    # backend is selected.
    cohere_model: str = COHERE_T1_ARTIFACT


def _normalize(code: str | None) -> str:
    return (code or "").strip().lower()


def language_to_backend(code: str | None) -> Backend:
    """Resolve ``code`` to its default backend.

    Parakeet when it supports the language, otherwise Qwen. Unknown/empty codes
    default to Parakeet (matching ``stt_factory``'s default-fallback posture).
    Mirrors ``getDefaultBackendForLanguage`` in ``languages.ts``.
    """
    lang = _normalize(code)
    if lang in QWEN_LANGUAGES and lang not in PARAKEET_LANGUAGES:
        return "qwen"
    return "parakeet"


def recommended_artifact(code: str | None, lineup: int = LINEUP_LEGACY) -> str:
    """Return Whisperstream's exact Automatic artifact for ``code``.

    Lineup 1 is frozen so upgraded Automatic users keep an identical
    recognizer. Lineup 2 prefers Transcribe 2 Nano for its 14 languages.
    """
    if lineup >= LINEUP_COHERE2 and _normalize(code) in COHERE_LANGUAGES:
        return COHERE2_NANO_ARTIFACT
    if language_to_backend(code) == "qwen":
        return QWEN_ARTIFACT
    return parakeet_variant(code)


def normalize_cohere_model(value: str | None) -> str:
    """Return a known Cohere artifact; unknown or missing values mean Transcribe 1.

    Transcribe 1 is the only Cohere model that existed before this field, so a
    missing value must keep it rather than move an installed user.
    """
    normalized = (value or "").strip().lower()
    return normalized if normalized in COHERE_ARTIFACTS else COHERE_T1_ARTIFACT


def backend_for_artifact(artifact: str) -> Backend:
    """Return the user-facing backend family for one exact artifact."""
    if artifact == QWEN_ARTIFACT:
        return "qwen"
    if artifact in COHERE_ARTIFACTS:
        return "cohere"
    return "parakeet"


def configured_artifact(
    backend: str | None,
    parakeet_model: str | None,
    cohere_model: str | None = None,
) -> str:
    """Return the exact artifact represented by legacy routing fields.

    Unknown backend values preserve the factory's historical fallback to
    Parakeet. Unknown Parakeet model values likewise retain the historical v3
    fallback rather than allowing an arbitrary path-like identifier through.
    """
    if (backend or "").strip().lower() == "qwen":
        return QWEN_ARTIFACT
    if (backend or "").strip().lower() == "cohere":
        return normalize_cohere_model(cohere_model)
    if (parakeet_model or "").strip().lower() == PARAKEET_V2_MODEL:
        return PARAKEET_V2_MODEL
    return PARAKEET_V3_MODEL


def artifact_supports_language(artifact: str, code: str | None) -> bool:
    """Return whether one exact STT artifact supports ``code``."""
    lang = _normalize(code)
    if artifact == PARAKEET_V2_MODEL:
        return lang == "en"
    if artifact == PARAKEET_V3_MODEL:
        return lang in PARAKEET_LANGUAGES
    if artifact == QWEN_ARTIFACT:
        return lang in QWEN_LANGUAGES
    if artifact in COHERE_ARTIFACTS:
        return lang in COHERE_LANGUAGES
    return False


def normalize_stt_selection(
    *,
    language: str | None,
    selection_mode: str | None,
    selection_mode_present: bool,
    stt_backend: str | None,
    parakeet_model: str | None,
    qwen_force_language: bool,
    cohere_model: str | None = None,
    lineup: int = LINEUP_LEGACY,
) -> SttSelection:
    """Normalize persisted routing state without changing a valid legacy route.

    A config written before selection mode existed is inferred as Manual only
    when its exact configured artifact is compatible but differs from the
    Automatic recommendation, or when it already has an effective Qwen force
    hint. This preserves working overrides on upgrade. Explicit invalid modes
    and incompatible Manual pins fall back to Automatic.
    """
    current_artifact = configured_artifact(stt_backend, parakeet_model, cohere_model)
    recommendation = recommended_artifact(language, lineup)
    current_is_compatible = artifact_supports_language(current_artifact, language)
    current_backend = backend_for_artifact(current_artifact)

    normalized_mode = (selection_mode or "").strip().lower()
    if not selection_mode_present:
        force_requires_manual = (
            bool(qwen_force_language)
            and current_backend == "qwen"
            and current_is_compatible
        )
        normalized_mode = (
            "manual"
            if current_is_compatible
            and (current_artifact != recommendation or force_requires_manual)
            else "automatic"
        )
    elif normalized_mode not in ("automatic", "manual"):
        normalized_mode = "automatic"

    if normalized_mode == "manual" and current_is_compatible:
        selected_artifact = current_artifact
        selected_backend = current_backend
        effective_force = bool(qwen_force_language) and selected_backend == "qwen"
    else:
        normalized_mode = "automatic"
        selected_artifact = recommendation
        selected_backend = backend_for_artifact(selected_artifact)
        effective_force = False

    normalized_parakeet = configured_artifact("parakeet", parakeet_model)
    if selected_backend == "parakeet":
        normalized_parakeet = selected_artifact
    normalized_cohere = normalize_cohere_model(cohere_model)
    if selected_backend == "cohere":
        normalized_cohere = selected_artifact

    return SttSelection(
        mode=cast(SelectionMode, normalized_mode),
        backend=selected_backend,
        artifact=selected_artifact,
        parakeet_model=normalized_parakeet,
        qwen_force_language=effective_force,
        cohere_model=normalized_cohere,
    )


def qwen_forced_language_value(code: str | None, force: bool) -> str | None:
    """Resolve the value to force on Qwen, or ``None`` for auto-detect.

    Returns the English language NAME (per :data:`QWEN_LANGUAGE_NAMES`) when
    ``force`` is True and ``code`` is a Qwen-supported language; otherwise
    ``None`` (auto-detect). ``None`` is also returned for an unknown/empty code
    or a code Qwen doesn't support, so a stray value never forces a wrong
    language. Callers pass the result to
    ``QwenManager`` / ``stream.set_option("language", value)``; ``None`` means
    "set no option" (the auto-detect default).

    Only meaningful for the Qwen backend — Parakeet auto-detects and ignores a
    per-call language, so this is never consulted for Parakeet.
    """
    if not force:
        return None
    return QWEN_LANGUAGE_NAMES.get(_normalize(code))


def parakeet_variant(code: str | None) -> str:
    """Return the Parakeet model name for ``code``.

    ``en`` -> v2 (English-only); every other code -> v3 (multilingual). Mirrors
    ``getParakeetModel`` in ``languages.ts`` and ``model_id_for_parakeet`` in
    ``model_downloader.py``.
    """
    return PARAKEET_V2_MODEL if _normalize(code) == "en" else PARAKEET_V3_MODEL
