"""The automatic GitHub star prompt: session accounting and the Lockdown gate."""
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from whisperstream.delivery_contract import DeliveryFailure
from whisperstream.main import WhisperstreamApp
from whisperstream.text_injector import DeliveryOutcome
from tests.test_eula_server_boundary import ACCEPTED, _make_server
from tests.test_onboarding_enhancement_result import RAW, _enhancer, _make_app as _pipeline_app


def _app(*, managed=False, voluntary=False):
    app = object.__new__(WhisperstreamApp)
    app._require_acceptance = lambda *a, **k: True
    app.managed_lockdown_policy = SimpleNamespace(enabled=managed)
    app.config = SimpleNamespace(lockdown_mode=voluntary)
    app.review_state = MagicMock()
    app.review_state.should_show_prompt.return_value = True
    app.review_state.is_first_ask.return_value = True
    app._recording = False
    app._shutting_down = False
    app.dictation_state_snapshot = lambda: {"phase": "idle"}
    app.meeting_controller = SimpleNamespace(is_recording=lambda: False)
    app._broadcast = MagicMock()
    return app


@pytest.mark.parametrize("first,ask", [(True, "first"), (False, "later")])
def test_eligible_prompt_broadcasts_without_license_state(tmp_path, first, ask):
    app = _app()
    app.review_state.is_first_ask.return_value = first
    with patch("whisperstream.main.get_app_dir", return_value=tmp_path):
        app._check_review_prompt()
    app._broadcast.assert_called_once_with({"type": "review.prompt", "ask": ask})
    # Counted only when the frontend reports the card on screen.
    app.review_state.record_prompt_shown.assert_not_called()


@pytest.mark.parametrize("busy", [
    {"_recording": True},
    {"_shutting_down": True},
    {"_always_on_listener": object()},
    {"dictation_state_snapshot": lambda: {"phase": "processing"}},
    {"meeting_controller": SimpleNamespace(is_recording=lambda: True)},
])
def test_busy_moment_suppresses_prompt(tmp_path, busy):
    app = _app()
    for name, value in busy.items():
        setattr(app, name, value)
    with patch("whisperstream.main.get_app_dir", return_value=tmp_path):
        app._check_review_prompt()
    app._broadcast.assert_not_called()


def test_ineligible_prompt_is_not_broadcast_or_counted(tmp_path):
    app = _app()
    app.review_state.should_show_prompt.return_value = False
    with patch("whisperstream.main.get_app_dir", return_value=tmp_path):
        app._check_review_prompt()
    app._broadcast.assert_not_called()
    app.review_state.record_prompt_shown.assert_not_called()


@pytest.mark.parametrize("managed,voluntary,envelope", [(True, False, False), (False, True, False), (False, False, True)])
def test_lockdown_suppresses_prompt(tmp_path, managed, voluntary, envelope):
    app = _app(managed=managed, voluntary=voluntary)
    with patch("whisperstream.main.get_app_dir", return_value=tmp_path), \
         patch("whisperstream.main.lockdown_keystore.is_lockdown_enabled", return_value=envelope):
        app._check_review_prompt()
    app._broadcast.assert_not_called()
    app.review_state.should_show_prompt.assert_not_called()
    app.review_state.record_prompt_shown.assert_not_called()


def _delivering(outcome, **kwargs):
    app = _pipeline_app(**{"inject_suppressed": False, **kwargs})
    app.llm_enhancer = _enhancer()
    app.text_injector.inject.return_value = outcome
    app._enhance_then_inject(RAW, 1.0)
    return app


@pytest.mark.usefixtures("accepted_eula")
def test_successful_paste_counts_once_and_starts_the_timer():
    app = _delivering(DeliveryOutcome.focused())
    try:
        app.review_state.record_session.assert_called_once_with()
        assert app._idle_timer.interval == 10.0
        assert app._idle_timer.function == app._check_review_prompt
    finally:
        app._idle_timer.cancel()


@pytest.mark.usefixtures("accepted_eula")
@pytest.mark.parametrize("outcome", [
    DeliveryOutcome.failed(DeliveryFailure.INPUT_FAILED),
    DeliveryOutcome.cancelled(),
    DeliveryOutcome.blocked(),
])
def test_unsuccessful_paste_does_not_count_or_start_the_timer(outcome):
    app = _delivering(outcome)
    app.review_state.record_session.assert_not_called()
    assert getattr(app, "_idle_timer", None) is None


@pytest.mark.usefixtures("accepted_eula")
def test_onboarding_dictation_does_not_count():
    app = _delivering(DeliveryOutcome.focused(), inject_suppressed=True)
    app.review_state.record_session.assert_not_called()


def test_always_on_session_counts_once_without_a_timer():
    app = _app()
    for session in (1, 1, 2):
        app._note_successful_paste(SimpleNamespace(always_on_session=session))
    assert app.review_state.record_session.call_count == 2
    assert getattr(app, "_idle_timer", None) is None


def test_paste_during_a_new_recording_counts_without_a_timer():
    app = _app()
    app._recording = True
    app._note_successful_paste(None)
    app.review_state.record_session.assert_called_once_with()
    assert getattr(app, "_idle_timer", None) is None


@pytest.mark.parametrize("reason,method", [
    ("shown", "record_prompt_shown"),
    ("hide-link", "hide_star_link"),
    ("later", "record_later"),
    ("not-now", "record_dismissal"),
    ("never", "record_permanent_dismissal"),
    ("github", "record_submission"),
])
def test_prompt_outcomes_record_local_state_only(reason, method):
    server, app, _ = _make_server(ACCEPTED)
    response = TestClient(server.fastapi).post("/api/review/dismiss", json={"reason": reason})
    assert response.status_code == 200
    getattr(app.review_state, method).assert_called_once_with()


def test_star_links_are_exact_and_carry_only_their_source():
    source = (
        Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib" / "starLink.ts"
    ).read_text(encoding="utf-8")
    urls = {m.group(0) for m in re.finditer(r"https?://[^\s'\"<>`]+", source)}
    assert urls == {
        "https://whisperstream.io/star?from=app_card",
        "https://whisperstream.io/star?from=app_sidebar",
    }
