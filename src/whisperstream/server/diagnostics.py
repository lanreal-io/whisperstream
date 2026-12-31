"""Bounded frontend diagnostic retention and user-initiated ZIP assembly."""

from __future__ import annotations

import io
import json
import logging
import platform
import re
import zipfile
from collections.abc import Callable
from pathlib import Path

from ..config_manager import get_log_dir
from ..logger import sanitize_diagnostic_text
from ..safe_diagnostics import SafeDiagnosticSink

_FRONTEND_LOG_SOURCES = frozenset(
    {
        "main",
        "hud",
        "popup-eula",
        "popup-review",
        "popup-update",
        "recording-control",
        "snap-guide",
    }
)
_FRONTEND_LOG_UNKNOWN_SOURCE = "unknown"
_FRONTEND_LOG_MAX_ENTRIES = 500
_FRONTEND_LOG_MAX_LINE_BYTES = 2_048
_FRONTEND_LOG_MAX_TOTAL_BYTES = 128 * 1_024
_SENSITIVE_FRONTEND_FIELD_RE = re.compile(
    r"(?i)\b("
    r"(?:file|filename|path|url|endpoint|process|domain|title|device|hostname)"
    r"|(?:session|record|recording|prompt|interaction|request|source)_?id"
    r")\s*=\s*.*?(?=\s+[A-Za-z_][A-Za-z0-9_]*=|$)"
)
_RAW_FRONTEND_ERROR_FIELD_RE = re.compile(r"(?i)\b(?:error|message|reason)\s*=.*$")
_URL_RE = re.compile(r"(?i)\b(?:https?|file)://\S+")
_WINDOWS_PATH_RE = re.compile(r"(?i)(?:\b[A-Z]:[\\/]|\\\\)[^\s]+")
_UNIX_USER_PATH_RE = re.compile(r"/(?:Users|home|tmp|var/tmp)/[^\s]+")


def _normalize_frontend_log_source(source: object) -> str:
    """Collapse client-controlled source labels onto a finite allowlist."""
    return source if isinstance(source, str) and source in _FRONTEND_LOG_SOURCES else _FRONTEND_LOG_UNKNOWN_SOURCE


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _sanitize_frontend_log_line(line: object) -> str | None:
    """Bound and redact one untrusted WebView diagnostic line."""
    if not isinstance(line, str):
        return None
    sanitized = "".join(
        character if character >= " " and character != "\x7f" else " "
        for character in line
    )
    sanitized = sanitize_diagnostic_text(sanitized)
    sanitized = _URL_RE.sub("<redacted-url>", sanitized)
    sanitized = _WINDOWS_PATH_RE.sub("<redacted-path>", sanitized)
    sanitized = _UNIX_USER_PATH_RE.sub("<redacted-path>", sanitized)
    sanitized = _SENSITIVE_FRONTEND_FIELD_RE.sub(
        lambda match: f"{match.group(1).lower()}=<redacted>", sanitized
    )
    sanitized = _RAW_FRONTEND_ERROR_FIELD_RE.sub(
        lambda match: f"{match.group(0).split('=', 1)[0].strip().lower()}=<redacted>",
        sanitized,
    )
    # Frontend diagnostic text is code-authored ASCII. Dropping non-ASCII
    # prevents hook/transcript content and content-derived Unicode fingerprints
    # from surviving a compromised or stale WebView caller.
    sanitized = sanitized.encode("ascii", errors="ignore").decode("ascii")
    sanitized = " ".join(sanitized.split())
    if not sanitized:
        return None
    return _truncate_utf8(sanitized, _FRONTEND_LOG_MAX_LINE_BYTES)


def _sanitize_frontend_logs(lines: object) -> list[str]:
    """Keep the newest bounded, sanitized lines within one byte budget."""
    if not isinstance(lines, list):
        return []
    kept_reversed: list[str] = []
    total_bytes = 0
    for raw_line in reversed(lines[-_FRONTEND_LOG_MAX_ENTRIES:]):
        line = _sanitize_frontend_log_line(raw_line)
        if line is None:
            continue
        line_bytes = len(line.encode("utf-8"))
        if total_bytes + line_bytes > _FRONTEND_LOG_MAX_TOTAL_BYTES:
            break
        kept_reversed.append(line)
        total_bytes += line_bytes
    return list(reversed(kept_reversed))


def _bound_frontend_log_buffers(buffers: dict[str, list[str]]) -> None:
    """Evict oldest lines until all WebView buffers share one byte cap."""
    def total_bytes() -> int:
        return sum(
            len(line.encode("utf-8"))
            for lines in buffers.values()
            for line in lines
        )

    timestamp_re = re.compile(r"^\[([^\]]+)\]")
    while total_bytes() > _FRONTEND_LOG_MAX_TOTAL_BYTES:
        oldest_source: str | None = None
        oldest_key: tuple[str, str] | None = None
        for source, lines in buffers.items():
            if not lines:
                continue
            match = timestamp_re.match(lines[0])
            key = (match.group(1) if match else "", source)
            if oldest_key is None or key < oldest_key:
                oldest_key = key
                oldest_source = source
        if oldest_source is None:
            break
        buffers[oldest_source].pop(0)


# RotatingFileHandler (see logger.py) names backups ``whisperstream.log.1``
# (newest) through ``.3`` (oldest); read oldest first so lines stay in order.
_BACKEND_LOG_NAME = "whisperstream.log"
_BACKEND_LOG_BACKUPS = 3
# Rotation already bounds the files to about 8 MiB; this is a second ceiling
# in case the shell's unrotated appends or a manual copy grow the set.
_BACKEND_LOG_MAX_EXPORT_BYTES = 12 * 1_024 * 1_024
# Supervised child processes keep their own bounded diagnostics (stderr
# traceback log plus a content-free last-operation marker) under the log dir.
_WORKER_DIAGNOSTIC_DIRS = ("stt-workers", "speech-gate-workers", "diarize-workers")
_WORKER_DIAGNOSTIC_SUFFIXES = (".diagnostic.log", ".last-operation.json")
_WORKER_DIAGNOSTIC_FILE_MAX_BYTES = 64 * 1_024
_WORKER_DIAGNOSTIC_DIR_MAX_BYTES = 256 * 1_024
_WORKER_FILE_NAME_RE = re.compile(r"^worker-\d+\.(?:diagnostic\.log|last-operation\.json)$")


def _backend_log_files(log_dir) -> list:
    names = [f"{_BACKEND_LOG_NAME}.{n}" for n in range(_BACKEND_LOG_BACKUPS, 0, -1)]
    return [log_dir / name for name in [*names, _BACKEND_LOG_NAME]]


def _read_backend_log_lines(log_dir) -> list[str]:
    """Sanitized lines from the active file and its backups, oldest first."""
    lines: list[str] = []
    for log_file in _backend_log_files(log_dir):
        try:
            if log_file.is_file():
                lines.extend(
                    log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                )
        except OSError:
            continue
    kept_reversed: list[str] = []
    total = 0
    for line in reversed(lines):
        total += len(line.encode("utf-8", errors="replace")) + 1
        if total > _BACKEND_LOG_MAX_EXPORT_BYTES:
            break
        kept_reversed.append(sanitize_diagnostic_text(line))
    return list(reversed(kept_reversed))


_QUOTED_PATH_RE = re.compile(
    r"""(["'])(?:[A-Za-z]:[\\/]|\\\\|/(?:Users|home|tmp|var/tmp)/)[^"'\r\n]*\1"""
)


def _sanitize_worker_diagnostic(text: str) -> str:
    """Worker stderr is uncontrolled text; redact identities, paths and URLs."""
    sanitized = text
    home = str(Path.home())
    if len(home) > 3:
        sanitized = re.sub(re.escape(home), "<home>", sanitized, flags=re.IGNORECASE)
    # Traceback frames quote their paths, which may contain spaces.
    sanitized = _QUOTED_PATH_RE.sub(lambda m: f"{m.group(1)}<redacted-path>{m.group(1)}", sanitized)
    sanitized = sanitize_diagnostic_text(sanitized)
    sanitized = _URL_RE.sub("<redacted-url>", sanitized)
    sanitized = _WINDOWS_PATH_RE.sub("<redacted-path>", sanitized)
    return _UNIX_USER_PATH_RE.sub("<redacted-path>", sanitized)


# Worker stderr carries Python tracebacks and faulthandler dumps. Exception
# messages are not code-reviewed: a native library or a failure while handling
# a result could format transcript or token text into one, and the worker only
# redacts the request values it knows (language hints), not text it produced.
# The export therefore keeps traceback structure only: frame locations,
# function names, faulthandler headers and exception class names.
_TRACEBACK_HEADER_LINES = frozenset({
    "Traceback (most recent call last):",
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
})
_FRAME_LINE_RE = re.compile(
    r'^(\s*File ".*", line \d+)(?:,? in ([A-Za-z_<][\w<>.]{0,120}))?\s*$'
)
_FAULT_THREAD_RE = re.compile(r"^(?:Current thread|Thread) 0x[0-9a-fA-F]+ \(most recent call first\):$")
_FAULT_HEADER_RE = re.compile(
    r"^(?:Fatal Python error|Windows fatal exception): [A-Za-z0-9 _:.()-]{1,80}$"
)
_EXCEPTION_NAME_RE = re.compile(r"^([A-Za-z_][\w.]{0,120})(?::|$)")


def _traceback_structure(text: str) -> str:
    """Keep only content-free traceback structure from worker stderr."""
    kept: list[str] = []
    dropped = 0
    in_frames = False
    for raw in text.splitlines():
        line = raw.rstrip()
        frame = _FRAME_LINE_RE.match(line)
        if frame:
            kept.append(frame.group(1) + (f", in {frame.group(2)}" if frame.group(2) else ""))
            in_frames = True
            continue
        if line in _TRACEBACK_HEADER_LINES or _FAULT_THREAD_RE.match(line) or _FAULT_HEADER_RE.match(line):
            kept.append(line)
            in_frames = False
            continue
        if in_frames and raw[:1] not in (" ", "\t"):
            # The first unindented line after the frames is the exception.
            name = _EXCEPTION_NAME_RE.match(line)
            if name:
                suffix = ": [message dropped]" if ":" in line else ""
                kept.append(name.group(1) + suffix)
                in_frames = False
                continue
        if not line.strip():
            continue
        # Source lines, carets, exception messages and any other output.
        if line.strip() and not raw.startswith("    "):
            in_frames = False
        dropped += 1
    if dropped:
        kept.append(f"[{dropped} other lines dropped]")
    return "\n".join(kept) + ("\n" if kept else "")


def _marker_fields(text: str) -> str:
    """Re-emit a last-operation marker with only its code-authored fields."""
    try:
        marker = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(marker, dict):
        return ""
    safe: dict[str, object] = {}
    for key in ("protocol_version", "pid", "monotonic_ns"):
        value = marker.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            safe[key] = value
    for key in ("backend", "operation", "phase"):
        value = marker.get(key)
        if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", value):
            safe[key] = value
    return json.dumps(safe, sort_keys=True) + "\n" if safe else ""


def _read_tail(path, max_bytes: int) -> str:
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes))
        data = handle.read(max_bytes)
    text = data.decode("utf-8", errors="replace")
    if size > max_bytes:
        # Drop the partial first line left by the byte cut.
        text = "[truncated]\n" + text.split("\n", 1)[-1]
    return text


def _worker_diagnostic_entries(log_dir) -> list[tuple[str, str]]:
    """Newest worker diagnostics per folder, each file and folder size-capped."""
    entries: list[tuple[str, str]] = []
    for folder in _WORKER_DIAGNOSTIC_DIRS:
        root = log_dir / folder
        try:
            candidates = [
                path for path in root.iterdir()
                if path.is_file() and _WORKER_FILE_NAME_RE.match(path.name)
            ]
            candidates.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
        except OSError:
            continue
        budget = _WORKER_DIAGNOSTIC_DIR_MAX_BYTES
        for path in candidates:
            if budget <= 0:
                break
            try:
                text = _read_tail(path, min(_WORKER_DIAGNOSTIC_FILE_MAX_BYTES, budget))
            except OSError:
                continue
            if path.name.endswith(".last-operation.json"):
                text = _marker_fields(text)
            else:
                text = _traceback_structure(text)
            if not text:
                continue
            text = _sanitize_worker_diagnostic(text)
            budget -= len(text.encode("utf-8"))
            entries.append((f"workers/{folder}/{path.name}", text))
    return entries


class DiagnosticLogs:
    """One server's frontend buffers and explicit support-export dependencies."""

    def __init__(
        self,
        *,
        logger: logging.Logger,
        safe_diagnostics: SafeDiagnosticSink,
        software_version: str,
        model_loaded: Callable[[], bool],
    ) -> None:
        self._logger = logger
        self._safe_diagnostics = safe_diagnostics
        self._software_version = software_version
        self._model_loaded = model_loaded
        # Windows post independently; one sync must not replace another buffer.
        self._frontend_logs: dict[str, list[str]] = {}

    def store(self, source: object, lines: object) -> tuple[str, int]:
        """Replace one source buffer and enforce the aggregate ingest cap."""
        normalized_source = _normalize_frontend_log_source(source)
        self._frontend_logs[normalized_source] = _sanitize_frontend_logs(lines)
        _bound_frontend_log_buffers(self._frontend_logs)
        return normalized_source, len(self._frontend_logs[normalized_source])

    def clear(self) -> None:
        """Idempotently reset all synced frontend diagnostics and accounting."""
        self._frontend_logs.clear()

    def merge_frontend_logs(self, override: list[str] | None = None, override_source: str = "main") -> list[str]:
        """Combine per-source log buffers into one chronologically-ordered list,
        tagged with the source webview. Optionally override one source with a
        fresher buffer (used when a window POSTs its current logs to /api/logs/export)."""
        buffers: dict[str, list[str]] = {
            _normalize_frontend_log_source(source): _sanitize_frontend_logs(lines)
            for source, lines in self._frontend_logs.items()
        }
        if override is not None:
            buffers[_normalize_frontend_log_source(override_source)] = (
                _sanitize_frontend_logs(override)
            )
        _bound_frontend_log_buffers(buffers)

        ts_pattern = re.compile(r"^\[([^\]]+)\]")  # leading [ISO timestamp]
        tagged: list[tuple[str, str]] = []  # (timestamp, line)
        for source, lines in buffers.items():
            for line in lines:
                m = ts_pattern.match(line)
                ts = m.group(1) if m else ""
                tagged.append((ts, f"[{source}] {line}"))
        tagged.sort(key=lambda t: t[0])
        return [line for _, line in tagged]

    def build_log_zip(self, frontend_logs: list[str]) -> io.BytesIO:
        """Assemble a zip with backend logs, frontend logs, and system info."""
        # --- Force flush every active log handler ---
        # FileHandler.emit() normally flushes per call, but explicitly flushing
        # before reading the file guarantees the export captures everything
        # buffered up to this moment (including any in-flight writes from
        # other threads). Cheap and defensive.
        for h in list(logging.getLogger().handlers) + list(self._logger.handlers):
            try:
                h.flush()
            except Exception:
                pass

        # --- Backend logs ---
        log_dir = get_log_dir()
        backend_lines = _read_backend_log_lines(log_dir)

        # --- System info ---
        system_info = json.dumps({
            "app_version": self._software_version,
            "os": platform.platform(),
            "python_version": platform.python_version(),
            "model_loaded": self._model_loaded(),
        }, indent=2)

        # --- Assemble zip ---
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("backend.log", "\n".join(backend_lines))
            zf.writestr("frontend.log", "\n".join(frontend_logs))
            zf.writestr("system-info.json", system_info)
            for arcname, text in _worker_diagnostic_entries(log_dir):
                zf.writestr(arcname, text)
            safe_diagnostics = self._safe_diagnostics.serialized()
            if safe_diagnostics:
                zf.writestr("safe-diagnostics.jsonl", safe_diagnostics)
        buf.seek(0)
        return buf
