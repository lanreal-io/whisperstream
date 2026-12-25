"""ReviewState — thread-safe persistence for the GitHub star prompt.

Modeled on the UsageStats pattern in server.py. Persists to review_state.json
alongside stats.json in the app data directory.
"""

import json
import threading
from datetime import date
from typing import Any, Dict

from whisperstream.atomic_io import atomic_write_json
from whisperstream.config_manager import get_app_dir

# ── defaults ────────────────────────────────────────────────────────────────

_DEFAULTS: Dict[str, Any] = {
    "session_count": 0,
    "distinct_days": [],
    "prompt_count": 0,
    "last_prompt_date": "",
    "last_dismiss_date": "",
    "permanently_dismissed": False,
    "last_submitted_date": "",
    "star_link_hidden": False,
}


# The first ask needs this many successful pastes over this many days of use.
FIRST_ASK_SESSIONS = 10
FIRST_ASK_DAYS = 3
# Days to wait after the first, second and every later ask. There is no fixed
# limit; opening GitHub or "Don't ask again" ends the asks.
ASK_GAPS_DAYS = (14, 60, 180)
# Each later ask also needs this many days of use since the previous one.
ACTIVE_DAYS_BETWEEN_ASKS = 5


def _parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


class ReviewState:
    """Tracks review-prompt eligibility state. Thread-safe, file-backed."""

    def __init__(self) -> None:
        self._path = get_app_dir() / "review_state.json"
        self._lock = threading.Lock()
        self._data = self._load()

    # ── I/O ─────────────────────────────────────────────────────────────────

    def _load(self) -> Dict[str, Any]:
        try:
            if self._path.exists():
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                # Merge with defaults so new fields are always present.
                # Use json round-trip for a clean deep copy of defaults.
                result = json.loads(json.dumps(_DEFAULTS))
                result.update(loaded)
                return result
        except Exception:
            pass
        return json.loads(json.dumps(_DEFAULTS))

    def _save(self) -> None:
        try:
            atomic_write_json(self._path, self._data)
        except Exception:
            pass

    # ── mutators ─────────────────────────────────────────────────────────────

    def record_session(self) -> None:
        """Count one successful paste and record today in distinct_days."""
        today = date.today().isoformat()
        with self._lock:
            self._data["session_count"] += 1
            if today not in self._data["distinct_days"]:
                self._data["distinct_days"].append(today)
            self._save()

    def record_dismissal(self) -> None:
        """Increment prompt_count; permanently dismiss after 2 dismissals."""
        today = date.today().isoformat()
        with self._lock:
            self._data["prompt_count"] += 1
            self._data["last_dismiss_date"] = today
            if self._data["prompt_count"] >= 2:
                self._data["permanently_dismissed"] = True
            self._save()

    def record_permanent_dismissal(self) -> None:
        """Permanently suppress future prompts after an explicit opt-out."""
        today = date.today().isoformat()
        with self._lock:
            self._data["prompt_count"] += 1
            self._data["last_dismiss_date"] = today
            self._data["permanently_dismissed"] = True
            self._save()

    def record_prompt_shown(self) -> None:
        """Count one ask and start the interval before the next one."""
        today = date.today().isoformat()
        with self._lock:
            self._data["prompt_count"] += 1
            self._data["last_prompt_date"] = today
            self._save()

    def record_later(self) -> None:
        """Snooze: restart the ask interval without ending future asks."""
        today = date.today().isoformat()
        with self._lock:
            self._data["last_dismiss_date"] = today
            self._save()

    def record_submission(self) -> None:
        """Mark that the prompt handed off to GitHub; permanently suppress future prompts."""
        today = date.today().isoformat()
        with self._lock:
            self._data["last_submitted_date"] = today
            self._data["permanently_dismissed"] = True
            self._save()

    def hide_star_link(self) -> None:
        """Hide the sidebar star link for good. The card's asks are separate."""
        with self._lock:
            self._data["star_link_hidden"] = True
            self._save()

    # ── query ─────────────────────────────────────────────────────────────────

    def should_show_prompt(self) -> bool:
        """Return True when the usage and cadence rules allow an ask.

        Timing, Lockdown and other open windows are checked by the caller.
        Entitlement is unrestricted, so no license state is consulted.
        """
        with self._lock:
            data = self._data
            if data["permanently_dismissed"] or data["last_submitted_date"]:
                return False
            if (
                data["session_count"] < FIRST_ASK_SESSIONS
                or len(data["distinct_days"]) < FIRST_ASK_DAYS
            ):
                return False

            last_ask = max(
                (
                    day
                    for key in ("last_prompt_date", "last_dismiss_date")
                    if (day := _parse_day(data[key])) is not None
                ),
                default=None,
            )
            if last_ask is None:
                return True
            asks = max(1, data["prompt_count"])
            gap = ASK_GAPS_DAYS[min(asks, len(ASK_GAPS_DAYS)) - 1]
            if (date.today() - last_ask).days < gap:
                return False
            active_days = sum(
                1
                for value in data["distinct_days"]
                if (day := _parse_day(value)) is not None and day > last_ask
            )
            return active_days >= ACTIVE_DAYS_BETWEEN_ASKS

    def star_link_hidden(self) -> bool:
        with self._lock:
            return self._data["star_link_hidden"] is True

    def is_first_ask(self) -> bool:
        """True until one ask has been counted."""
        with self._lock:
            return self._data["prompt_count"] < 1

    # ── read ──────────────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._data)
