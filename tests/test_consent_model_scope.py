"""Which model changes keep consent.

Named providers (Gemini, OpenAI, Anthropic) are one recipient at a fixed
endpoint, so connection and meeting-notes consent cover any of their models.
Ollama and Custom keep exact model binding. Existing records are never
rewritten and keep admitting what they named.
"""
import pytest

from whisperstream import byok_consent
from whisperstream.consent_disclosure import disclosure_lines, meeting_notes_disclosure_lines
from whisperstream.enhancement_security import ConsentTarget

LEGAL = {"eula_version": "1", "eula_content_hash": "a", "privacy_policy_version": "1",
         "privacy_policy_content_hash": "b"}
OPENAI = "https://api.openai.com/v1"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("provider,endpoint", [
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    ("openai", OPENAI),
    ("anthropic", "https://api.anthropic.com/v1"),
])
def test_named_provider_consent_covers_other_models(provider, endpoint):
    first = ConsentTarget(provider, endpoint, "model-a")
    record = byok_consent.record_consent(provider, "body", target=first, legal_identity=LEGAL)
    byok_consent.record_meeting_notes_consent(first, legal_identity=LEGAL)
    assert record["processing_model"] == "model-a" and record["model_scope"] == "any"
    other = ConsentTarget(provider, endpoint, "model-b")
    assert byok_consent.has_target_consent(other)
    assert byok_consent.has_meeting_notes_consent(other)


def test_switching_provider_still_asks():
    byok_consent.record_consent("openai", "body", target=ConsentTarget("openai", OPENAI, "a"), legal_identity=LEGAL)
    gemini = ConsentTarget("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "a")
    assert not byok_consent.has_target_consent(gemini)


@pytest.mark.parametrize("provider,endpoint", [
    ("ollama", "http://127.0.0.1:11434"), ("custom", "https://example.invalid/v1"),
])
def test_ollama_and_custom_keep_model_binding(provider, endpoint):
    first = ConsentTarget(provider, endpoint, "model-a")
    record = byok_consent.record_consent(provider, "body", target=first, legal_identity=LEGAL)
    byok_consent.record_meeting_notes_consent(first, legal_identity=LEGAL)
    assert record["model_scope"] == "exact"
    assert byok_consent.has_target_consent(first) and byok_consent.has_meeting_notes_consent(first)
    other = ConsentTarget(provider, endpoint, "model-b")
    assert not byok_consent.has_target_consent(other)
    assert not byok_consent.has_meeting_notes_consent(other)
    moved = ConsentTarget(provider, "https://elsewhere.invalid/v1", "model-a")
    assert not byok_consent.has_target_consent(moved)


def test_existing_records_stay_valid_and_unchanged(data_dir):
    first = ConsentTarget("openai", OPENAI, "model-a")
    byok_consent.record_consent("openai", "body", target=first, legal_identity=LEGAL)
    byok_consent.record_meeting_notes_consent(first, legal_identity=LEGAL)
    records = byok_consent.list_records()
    for record in records:  # shape written before model_scope existed
        record.pop("model_scope")
    records[1]["disclosure_version"] = "meeting-notes-v2"
    byok_consent._write_raw(records)
    before = (data_dir / "byok-consent.json").read_bytes()
    other = ConsentTarget("openai", OPENAI, "model-b")
    assert byok_consent.has_target_consent(other)
    assert byok_consent.has_meeting_notes_consent(other)
    assert (data_dir / "byok-consent.json").read_bytes() == before


def test_revocation_still_wins():
    target = ConsentTarget("openai", OPENAI, "model-a")
    byok_consent.record_consent("openai", "body", target=target, legal_identity=LEGAL)
    byok_consent.remove_provider("openai")
    assert not byok_consent.has_target_consent(ConsentTarget("openai", OPENAI, "model-b"))


def test_notices_state_what_the_permission_covers():
    named = ConsentTarget("anthropic", "https://api.anthropic.com/v1", "m")
    assert ("Allowing this connection covers any Anthropic model you choose. Switching to another provider "
            "requires another privacy review. Turning Enhancement off also stops prompt tests and connection checks."
            ) in disclosure_lines(named)
    assert meeting_notes_disclosure_lines(named)[-1] == (
        "Allowing this covers any Anthropic model you choose for notes. Switching to another provider asks again.")
    custom = ConsentTarget("custom", "https://example.invalid/v1", "m")
    assert any(line.startswith("Allowing this connection covers the endpoint and model shown above.")
               for line in disclosure_lines(custom))
    assert meeting_notes_disclosure_lines(custom)[-1] == (
        "Allowing this covers the endpoint and model shown. Changing either asks again.")
