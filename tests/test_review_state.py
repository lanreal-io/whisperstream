"""Unit tests for ReviewState persistence class."""

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from whisperstream.review_state import ReviewState


def make_review_state(tmp_path: Path) -> ReviewState:
    """Create a ReviewState backed by tmp_path."""
    with patch("whisperstream.review_state.get_app_dir", return_value=tmp_path):
        return ReviewState()


# ---------------------------------------------------------------------------
# 1. Initial state
# ---------------------------------------------------------------------------

def test_initial_state(tmp_path):
    rs = make_review_state(tmp_path)
    d = rs.to_dict()
    assert d["session_count"] == 0
    assert d["distinct_days"] == []
    assert d["permanently_dismissed"] is False
    assert d["prompt_count"] == 0
    assert d["last_prompt_date"] == ""
    assert d["last_dismiss_date"] == ""
    assert d["last_submitted_date"] == ""


# ---------------------------------------------------------------------------
# 2. record_session increments count and deduplicates dates
# ---------------------------------------------------------------------------

def test_record_session_increments(tmp_path):
    rs = make_review_state(tmp_path)
    rs.record_session()
    rs.record_session()
    rs.record_session()
    d = rs.to_dict()
    assert d["session_count"] == 3
    # All calls happen on the same day, so only one entry
    assert len(d["distinct_days"]) == 1
    assert d["distinct_days"][0] == date.today().isoformat()


# ---------------------------------------------------------------------------
# 3. First ask: 10 successful pastes over 3 days of use
# ---------------------------------------------------------------------------

def _days(*ages):
    return [(date.today() - timedelta(days=age)).isoformat() for age in ages]


@pytest.mark.parametrize("pastes,ages,expected", [
    (9, (0, 1, 2), False),
    (10, (0, 1), False),
    (10, (0, 1, 2), True),
    (10, (0, 9, 30), True),  # days of use, not a streak
])
def test_first_ask_threshold(tmp_path, pastes, ages, expected):
    rs = make_review_state(tmp_path)
    rs._data["session_count"] = pastes
    rs._data["distinct_days"] = _days(*ages)
    assert rs.should_show_prompt() is expected
    assert rs.is_first_ask() is True


# ---------------------------------------------------------------------------
# 7. Two dismissals permanently dismiss
# ---------------------------------------------------------------------------

def test_record_dismissal_twice_permanently_dismisses(tmp_path):
    rs = make_review_state(tmp_path)
    rs.record_dismissal()
    assert rs._data["permanently_dismissed"] is False
    rs.record_dismissal()
    assert rs._data["permanently_dismissed"] is True


def test_explicit_opt_out_permanently_dismisses_immediately(tmp_path):
    rs = make_review_state(tmp_path)

    rs.record_permanent_dismissal()

    assert rs._data["prompt_count"] == 1
    assert rs._data["last_dismiss_date"] == date.today().isoformat()
    assert rs._data["permanently_dismissed"] is True
    # should_show_prompt must respect this
    rs._data["session_count"] = 25
    for i in range(6):
        rs._data["distinct_days"].append((date.today() - timedelta(days=i)).isoformat())
    assert rs.should_show_prompt() is False


# ---------------------------------------------------------------------------
# 8. record_later restarts the interval but does NOT permanently dismiss
# ---------------------------------------------------------------------------

def test_record_later_sets_cooldown(tmp_path):
    rs = make_review_state(tmp_path)
    rs.record_later()
    assert rs._data["last_dismiss_date"] == date.today().isoformat()
    assert rs._data["permanently_dismissed"] is False
    assert rs._data["prompt_count"] == 0  # record_later does not increment prompt_count


# ---------------------------------------------------------------------------
# 9. Persistence survives reload
# ---------------------------------------------------------------------------

def test_persistence_survives_reload(tmp_path):
    rs = make_review_state(tmp_path)
    rs.record_session()
    rs.record_session()

    # Create a new instance backed by the same path
    rs2 = make_review_state(tmp_path)
    assert rs2._data["session_count"] == 2
    assert len(rs2._data["distinct_days"]) == 1


# ---------------------------------------------------------------------------
# 10. Corrupt file falls back to defaults without error
# ---------------------------------------------------------------------------

def test_corrupt_file_fallback(tmp_path):
    state_file = tmp_path / "review_state.json"
    state_file.write_text("this is not valid json }{{{", encoding="utf-8")

    # Should not raise; should load defaults
    rs = make_review_state(tmp_path)
    assert rs._data["session_count"] == 0
    assert rs._data["permanently_dismissed"] is False


# ---------------------------------------------------------------------------
# 11. Later asks: 14, 60, then 180 days, each after 5 more days of use
# ---------------------------------------------------------------------------

def _asked(tmp_path, *, asks, days_ago, active_ages):
    rs = make_review_state(tmp_path)
    rs._data["session_count"] = 50
    rs._data["distinct_days"] = _days(*active_ages, days_ago, days_ago + 1, days_ago + 2)
    rs._data["prompt_count"] = asks
    rs._data["last_prompt_date"] = _days(days_ago)[0]
    return rs


@pytest.mark.parametrize("asks,gap", [(1, 14), (2, 60), (3, 180), (9, 180)])
def test_gap_grows_with_each_ask(tmp_path, asks, gap):
    active = (0, 1, 2, 3, 4)
    assert _asked(tmp_path, asks=asks, days_ago=gap - 1, active_ages=active).should_show_prompt() is False
    assert _asked(tmp_path, asks=asks, days_ago=gap, active_ages=active).should_show_prompt() is True


def test_later_ask_needs_five_days_of_use_since_the_last(tmp_path):
    # The day of the ask itself does not count.
    assert _asked(tmp_path, asks=1, days_ago=30, active_ages=(0, 1, 2, 3)).should_show_prompt() is False
    assert _asked(tmp_path, asks=1, days_ago=30, active_ages=(0, 1, 2, 3, 4)).should_show_prompt() is True


def test_shown_prompt_counts_and_restarts_the_gap(tmp_path):
    rs = make_review_state(tmp_path)
    rs._data["session_count"] = 10
    rs._data["distinct_days"] = _days(0, 1, 2)
    rs.record_prompt_shown()
    assert rs._data["prompt_count"] == 1
    assert rs.is_first_ask() is False
    assert rs.should_show_prompt() is False


def test_later_does_not_count_a_second_ask(tmp_path):
    rs = _asked(tmp_path, asks=1, days_ago=30, active_ages=(0, 1, 2, 3, 4))
    rs.record_later()
    assert rs._data["prompt_count"] == 1
    assert rs.should_show_prompt() is False


def test_unreadable_dates_do_not_break_the_check(tmp_path):
    rs = _asked(tmp_path, asks=1, days_ago=30, active_ages=(0, 1, 2, 3, 4))
    rs._data["distinct_days"].append("not-a-date")
    rs._data["last_dismiss_date"] = "garbage"
    assert rs.should_show_prompt() is True


def test_github_handoff_ends_asks(tmp_path):
    rs = _asked(tmp_path, asks=1, days_ago=400, active_ages=(0, 1, 2, 3, 4))
    rs.record_submission()
    assert rs.should_show_prompt() is False


def test_existing_permanent_dismissal_carries_over(tmp_path):
    (tmp_path / "review_state.json").write_text(json.dumps({
        "session_count": 500, "distinct_days": _days(*range(30)),
        "prompt_count": 2, "permanently_dismissed": True,
    }), encoding="utf-8")
    assert make_review_state(tmp_path).should_show_prompt() is False


def test_hiding_the_link_survives_reload_and_leaves_asks_alone(tmp_path):
    rs = make_review_state(tmp_path)
    assert rs.star_link_hidden() is False
    rs.hide_star_link()
    rs = make_review_state(tmp_path)
    assert rs.star_link_hidden() is True
    rs._data["session_count"] = 10
    rs._data["distinct_days"] = _days(0, 1, 2)
    assert rs.should_show_prompt() is True


def test_opening_github_or_opting_out_keeps_the_link(tmp_path):
    rs = make_review_state(tmp_path)
    rs.record_submission()
    rs.record_permanent_dismissal()
    assert rs.star_link_hidden() is False
