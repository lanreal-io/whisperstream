"""Meeting notes drafting: prompts, validation, map-reduce, gates and the API.

Transcripts here are synthetic three-speaker dialogue; no real recordings.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.config_profiles import MEETING_PROFILE_ID
from whisperstream.enhancement_policy import MEETING_MODE, resolve_model_policy
from whisperstream.enhancement_models import get_local_bundled_model
from whisperstream.enhancement_security import consent_target
from whisperstream.history_security_contract import SecurityAvailability
from whisperstream.meetings import notes_drafter as nd
from whisperstream.meetings.notes_drafter import (
    LOCAL_BUDGET,
    DraftBudget,
    NotesDraftError,
    NotesDrafter,
    chunk_transcript,
    parse_piece,
)
from whisperstream.meetings.notes_service import (
    CUSTOMIZABLE_MODEL_ID,
    MEETING_NOTES_EVENT,
    MeetingNotesService,
    NotesStartError,
)
from whisperstream.meetings.records import export_markdown, public_meeting

DIALOGUE = [
    ("s1", 0.0, "Okay, let's start with the beta invite email."),
    ("s2", 6.0, "The invite still links to the old download page."),
    ("s3", 12.0, "I can fix that today, it's a one line change."),
    ("s1", 20.0, "Great. So we ship the new onboarding in the November release."),
    ("s2", 28.0, "Agreed. Release notes wait until Thursday."),
]


def _turns(dialogue=DIALOGUE):
    turns = []
    for speaker, start, text in dialogue:
        words = [
            {"text": w, "start": start + i * 0.3, "end": start + i * 0.3 + 0.25, "channel": "mic"}
            for i, w in enumerate(text.split())
        ]
        turns.append({"speaker_id": speaker, "start": start, "end": words[-1]["end"], "words": words})
    return turns


SPEAKERS = [
    {"id": "s1", "display_name": "Priya", "provisional": False},
    {"id": "s2", "display_name": None, "provisional": False},
    {"id": "s3", "display_name": "Daniel", "provisional": False},
]


def _record(**overrides):
    record = {
        "id": "m1", "state": "ready", "created_at": 1_700_000_000_000, "duration_ms": 40_000,
        "title": "Sync", "notes": "", "sections": [], "profile_id": None,
        "speakers": SPEAKERS, "turns": _turns(),
    }
    record.update(overrides)
    return record


PIECE = {
    "new_topics": [{"title": "Beta invite email", "start": 0, "points": ["The invite links to an old page."]}],
    "topic_points": [],
    "new_decisions": [{"text": "Ship the new onboarding in the November release.", "at": 20}],
    "changed_decisions": [],
    "new_action_items": [{"text": "Daniel fixes the invite link.", "owner": "s3", "at": 12}],
}
OVERVIEW = {"summary": ["The beta invite links to an old page.", "Onboarding ships in November."]}
EMPTY = {key: [] for key in PIECE}
KEEP_ALL = {"topics": [], "decisions": [], "action_items": []}


def answer_for(system: str) -> str:
    """A valid answer for whichever call the drafter is making."""
    if any(system.startswith(p) for p in (nd.LOCAL_CONSOLIDATE_PROMPT, nd.CLOUD_CONSOLIDATE_PROMPT)):
        return json.dumps(KEEP_ALL)
    return json.dumps(OVERVIEW if system.startswith("You write the overview") else PIECE)


class SmartTransport:
    """Answers each call validly, by which prompt it is."""

    def __init__(self):
        self.calls: list[tuple[str, str, int]] = []

    async def complete(self, system, user, *, max_tokens, schema=None, hint=None):
        self.calls.append((system, user, max_tokens))
        return answer_for(system)


class FakeTransport:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, int]] = []

    async def complete(self, system, user, *, max_tokens, schema=None, hint=None):
        self.calls.append((system, user, max_tokens))
        self.schemas = getattr(self, "schemas", []) + [schema]
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)


# Piece-mechanics tests run without the consolidation pass; its own tests below.
PIECES_ONLY = dataclasses.replace(LOCAL_BUDGET, consolidate=False)


def _draft(transport, record=None, budget=PIECES_ONLY, **kwargs):
    return asyncio.run(NotesDrafter(transport, budget).draft(record or _record(), **kwargs))


# --------------------------------------------------------------------------- #
# Transcript and validation
# --------------------------------------------------------------------------- #


def test_transcript_uses_display_names_with_speaker_ids_and_seconds():
    roster, chunks = chunk_transcript(_record(), 7000)
    assert roster == {"s1": "Priya", "s2": "Speaker 2", "s3": "Daniel"}
    assert len(chunks) == 1
    assert chunks[0].splitlines()[2] == "[12] Daniel (s3): I can fix that today, it's a one line change."


def test_chunks_keep_whole_turns_and_split_only_overlong_ones():
    long_text = " ".join(["word"] * 400)
    record = _record(turns=_turns(DIALOGUE + [("s1", 35.0, long_text)]))
    _roster, chunks = chunk_transcript(record, 300)
    assert all(len(chunk) <= 300 for chunk in chunks)
    assert len(chunks) > 3
    pieces = [line for chunk in chunks for line in chunk.splitlines() if line.startswith("[35] Priya (s1):")]
    assert sum(len(p.split(": ", 1)[1].split()) for p in pieces) == 400


IDS = {"speaker_ids": {"s1", "s2", "s3"}, "topic_ids": {"t1"}, "decision_ids": {"d1"}, "duration_s": 40}


def test_parse_piece_accepts_valid_answer_and_fenced_json():
    change = parse_piece("```json\n" + json.dumps(PIECE) + "\n```", **IDS)
    assert change["new_action_items"] == [{"text": "Daniel fixes the invite link.", "owner": "s3", "at": 12.0}]


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(extra=[]),
    lambda d: d["new_action_items"][0].update(owner="s9"),        # invented owner
    lambda d: d["new_action_items"][0].update(owner="Daniel"),    # a name, not an id
    lambda d: d["new_decisions"][0].pop("at"),
    lambda d: d.update(topic_points=[{"id": "t9", "points": ["x"]}]),       # unknown topic id
    lambda d: d.update(changed_decisions=[{"id": "d7", "at": 3}]),          # unknown decision id
    lambda d: d["new_decisions"][0].update(text=5),
])
def test_parse_piece_rejects_invalid_answers(mutate):
    data = json.loads(json.dumps(PIECE))
    mutate(data)
    with pytest.raises(nd._InvalidOutput):
        parse_piece(json.dumps(data), **IDS)


def test_parse_piece_is_lenient_on_times_and_empty_items():
    data = json.loads(json.dumps(PIECE))
    data["new_decisions"][0]["at"] = 999          # outside the meeting -> null, not a failure
    data["new_action_items"].append({"text": "  ", "owner": None, "at": True})
    data["new_decisions"] += [{"text": f"d{i}", "at": 1} for i in range(20)]
    change = parse_piece(json.dumps(data), **IDS)
    assert change["new_decisions"][0]["at"] is None
    assert len(change["new_action_items"]) == 1 and len(change["new_decisions"]) == 10


# --------------------------------------------------------------------------- #
# Drafter
# --------------------------------------------------------------------------- #


def test_single_piece_drafts_contract_sections_with_style():
    transport = FakeTransport([PIECE, OVERVIEW])
    progress = []
    sections = _draft(transport, style="Use bullet fragments.", on_progress=lambda d, t: progress.append((d, t)))
    assert sections == [
        {"id": "summary", "items": [{"text": t} for t in OVERVIEW["summary"]], "edited": False},
        {"id": "topics", "items": [
            {"text": "Beta invite email", "heading": True, "at": 0.0},
            {"text": "The invite links to an old page."},
        ], "edited": False},
        {"id": "decisions", "items": [{"text": PIECE["new_decisions"][0]["text"], "at": 20.0}], "edited": False},
        {"id": "action_items", "items": [
            {"text": "{s3} fixes the invite link.", "owner_speaker_id": "s3", "at": 12.0},
        ], "edited": False},
    ]
    system, user, max_tokens = transport.calls[0]
    assert system.startswith(nd.LOCAL_PIECE_PROMPT) and "<STYLE>\nUse bullet fragments.\n</STYLE>" in system
    assert "<SPEAKERS>\ns1: Priya\ns2: Speaker 2\ns3: Daniel\n</SPEAKERS>" in user
    assert "<NOTES_SO_FAR>" in user and max_tokens == LOCAL_BUDGET.piece_max_tokens
    owner = transport.schemas[0]["schema"]["properties"]["new_action_items"]["items"]["properties"]["owner"]
    assert owner["enum"] == ["s1", "s2", "s3", None]
    assert transport.calls[1][0].startswith("You write the overview")
    assert progress[0] == (0, 2) and progress[-1] == (2, 2)


SMALL = DraftBudget(piece_chars=120, state_chars=2000, piece_max_tokens=10, overview_max_tokens=20, timeout_s=1)


def test_later_pieces_see_numbered_notes_and_can_change_a_decision():
    _roster, pieces = chunk_transcript(_record(), SMALL.piece_chars)
    assert len(pieces) >= 3
    later = {
        "new_topics": [], "topic_points": [{"id": "t1", "points": ["Daniel will fix it."]}],
        "new_decisions": [{"text": "Ship in December instead.", "at": 28}],
        "changed_decisions": [{"id": "d1", "at": 28}], "new_action_items": [],
    }
    transport = FakeTransport([PIECE, later] + [EMPTY] * (len(pieces) - 2) + [OVERVIEW])
    sections = {s["id"]: s for s in _draft(transport, budget=SMALL)}
    second_user = transport.calls[1][1]
    assert "t1 [0:00] Beta invite email" in second_user and "d1 (decided) Ship the new onboarding" in second_user
    assert "a1 {s3} fixes the invite link. (owner {s3})" in second_user
    first_ref = transport.schemas[0]["schema"]["properties"]["changed_decisions"]
    second_ref = transport.schemas[1]["schema"]["properties"]["changed_decisions"]
    assert first_ref["maxItems"] == 0 and second_ref["items"]["properties"]["id"]["enum"] == ["d1"]
    decisions = sections["decisions"]["items"]
    assert decisions[0] == {"text": "Ship the new onboarding in the November release.", "at": 20.0, "changed": True}
    assert decisions[1]["text"] == "Ship in December instead." and "changed" not in decisions[1]
    assert [i["text"] for i in sections["topics"]["items"]] == [
        "Beta invite email", "The invite links to an old page.", "{s3} will fix it.",
    ]
    assert len(transport.calls) == len(pieces) + 1


def test_notes_so_far_shrinks_oldest_topics_first():
    state = nd.NotesState()
    for i in range(10):
        state.apply({"new_topics": [{"title": f"Topic {i}", "start": i * 60, "points": ["p" * 100]}],
                     "topic_points": [], "new_decisions": [], "changed_decisions": [], "new_action_items": []})
    view = state.view(900, {})
    assert len(view) <= 900 and "t1 [0:00] Topic 0" in view
    assert "t1 [0:00] Topic 0:" not in view and "t10 [9:00] Topic 9: " in view


def test_context_overflow_splits_the_piece():
    transport = FakeTransport([nd._ContextExceeded(), PIECE, EMPTY, OVERVIEW])
    progress = []
    sections = _draft(transport, on_progress=lambda d, t: progress.append((d, t)))
    assert sections[2]["items"][0]["text"].startswith("Ship the new onboarding")
    assert len(transport.calls) == 4
    assert len(transport.calls[1][1]) < len(transport.calls[0][1])
    assert progress[-1] == (3, 3)


def test_invalid_answer_is_retried_once_then_fails_typed():
    transport = FakeTransport(["not json", PIECE, OVERVIEW])
    assert _draft(transport)[0]["items"]
    assert len(transport.calls) == 3

    # Invalid twice: the piece is halved once and each half retried; nothing
    # valid at all fails the draft with a typed reason.
    bad_owner = json.loads(json.dumps(PIECE))
    bad_owner["new_action_items"][0]["owner"] = "Daniel"
    transport = FakeTransport([bad_owner, "{}", "{}", "{}", "{}", "{}"])
    with pytest.raises(NotesDraftError) as exc:
        _draft(transport)
    assert exc.value.code == "invalid_output" and len(transport.calls) == 6


def test_one_bad_half_is_skipped_and_the_draft_still_succeeds():
    # Owner recordings: about 1 draft in 10 lost a whole meeting to one bad piece.
    transport = FakeTransport(["{}", "{}", PIECE, "{}", "{}", OVERVIEW])
    sections = _draft(transport)
    assert len(transport.calls) == 6
    assert any(section["items"] for section in sections if section["id"] != "summary")


def test_transport_failures_and_empty_transcripts_are_typed():
    with pytest.raises(NotesDraftError) as exc:
        _draft(FakeTransport([NotesDraftError("timeout")]))
    assert exc.value.code == "timeout"
    with pytest.raises(NotesDraftError) as exc:
        _draft(FakeTransport([]), record=_record(turns=[]))
    assert exc.value.code == "no_transcript"
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(NotesDraftError) as exc:
        _draft(FakeTransport([PIECE]), cancel_event=cancel)
    assert exc.value.code == "cancelled"


def test_drafting_never_logs_content(caplog):
    caplog.set_level("DEBUG")
    _draft(FakeTransport(["oops", PIECE, OVERVIEW]))
    text = caplog.text
    for secret in ("Priya", "Daniel", "invite", "onboarding"):
        assert secret not in text


def test_budget_by_provider():
    assert nd.budget_for_provider("local") is nd.LOCAL_BUDGET
    assert nd.budget_for_provider("gemini") is nd.CLOUD_BUDGET
    assert nd.budget_for_provider("anthropic") is nd.CLOUD_BUDGET
    assert nd.budget_for_provider("ollama") is nd.SMALL_CLOUD_BUDGET
    assert nd.budget_for_provider("custom") is nd.SMALL_CLOUD_BUDGET
    # Consolidation is on for local Gemma only, for now.
    assert nd.LOCAL_BUDGET.consolidate
    assert not nd.CLOUD_BUDGET.consolidate and not nd.SMALL_CLOUD_BUDGET.consolidate


def test_overview_length_scales_with_the_meeting():
    assert [nd.overview_sentences(m * 60) for m in (5, 30, 60, 180)] == [3, 5, 7, 10]


# --------------------------------------------------------------------------- #
# Policy: Meeting notes is never a dictation cleanup profile
# --------------------------------------------------------------------------- #


def test_meeting_profile_is_unsupported_for_dictation_without_chat_fallback():
    profile = {"id": "meeting", "name": "Meeting notes", "prompt": "x"}
    mini = get_local_bundled_model("stream-1-mini")
    for provider, metadata in (("local", mini), ("local", get_local_bundled_model(CUSTOMIZABLE_MODEL_ID)),
                               ("gemini", None)):
        resolution = resolve_model_policy(provider, metadata, model_id="m").prepare("meeting", profile)
        assert resolution.profile_mode == MEETING_MODE
        assert resolution.mode_supported is False


# --------------------------------------------------------------------------- #
# Profile seeding
# --------------------------------------------------------------------------- #


def test_meeting_profile_seeds_once_and_never_overwrites_or_touches_selection():
    fresh = WhisperstreamConfig.from_dict({})
    meeting = [p for p in fresh.profiles if p["id"] == MEETING_PROFILE_ID]
    assert meeting and meeting[0]["name"] == "Meeting notes"

    mine = {"id": "meeting", "name": "My standup", "prompt": "Synthetic prompt"}
    config = WhisperstreamConfig.from_dict({
        "profiles": [{"id": "chat", "name": "Chat", "prompt": "c"}, dict(mine)],
        "default_profile_id": "chat",
        "enhancement_provider": "openai", "enhancement_openai_model": "synthetic-model",
    })
    assert [p for p in config.profiles if p["id"] == "meeting"] == [mine]
    assert config.enhancement_provider == "openai" and config.enhancement_openai_model == "synthetic-model"
    restored = WhisperstreamConfig.from_dict(config.to_dict())
    assert [p["id"] for p in restored.profiles].count("meeting") == 1


# --------------------------------------------------------------------------- #
# Consent records
# --------------------------------------------------------------------------- #

LEGAL = {"eula_version": "1", "eula_content_hash": "a", "privacy_policy_version": "1",
         "privacy_policy_content_hash": "b"}


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    return tmp_path


def _cloud_config(**overrides):
    values = dict(
        provider="gemini", enabled=True, key="k", lockdown=False,
        profiles=[{"id": "chat", "name": "Chat", "prompt": "c"},
                  {"id": "meeting", "name": "Meeting notes", "prompt": "Be brief."},
                  {"id": "mine", "name": "Detailed notes", "prompt": "Be thorough."}],
    )
    values.update(overrides)
    config = SimpleNamespace(
        enhancement_provider=values["provider"], enhancement_enabled=values["enabled"],
        enhancement_gemini_model="gemini-test", enhancement_openai_model="gpt-test",
        enhancement_anthropic_model="claude-test", enhancement_local_endpoint="",
        enhancement_custom_base_url="", enhancement_ollama_endpoint="",
        enhancement_local_model=values.get("local_model", "gemma4-e2b-instruct"),
        profiles=values["profiles"], meeting_notes_profile_id="meeting", lockdown_mode=values["lockdown"],
    )
    config.effective_provider = lambda: "local" if config.lockdown_mode else config.enhancement_provider
    config.active_api_key = lambda: values["key"]
    return config


def test_meeting_consent_is_separate_from_connection_consent(data_dir):
    from whisperstream import byok_consent

    target = consent_target(_cloud_config())
    record = byok_consent.record_meeting_notes_consent(target, legal_identity=LEGAL)
    assert byok_consent.has_meeting_notes_consent(target)
    from whisperstream.consent_disclosure import meeting_notes_disclosure_lines
    assert record["dialog_content_hash"] == byok_consent.hash_dialog_content(
        "\n".join(meeting_notes_disclosure_lines(target))
    )
    assert not byok_consent.has_target_consent(target)  # never grants the connection

    byok_consent.record_consent("gemini", "body", target=target, legal_identity=LEGAL)
    assert byok_consent.has_target_consent(target)
    other_model = consent_target(_cloud_config(), provider="openai")
    assert not byok_consent.has_meeting_notes_consent(other_model)

    byok_consent.remove_provider("gemini")
    assert not byok_consent.has_meeting_notes_consent(target)


# --------------------------------------------------------------------------- #
# Service gates and jobs
# --------------------------------------------------------------------------- #


@pytest.fixture()
def loop():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


class FakeController:
    def __init__(self, store, events):
        self.store = store
        self.events = events
        self.busy: set[str] = set()

    def is_busy(self, meeting_id):
        return meeting_id in self.busy

    def live_speakers(self, meeting_id):
        return None  # no meeting is recording in these tests

    def apply_drafted_sections(self, meeting_id, sections, profile_id, *, overwrite_edited, drafted_with=None):
        from whisperstream.meetings.controller import MeetingController

        MeetingController.apply_drafted_sections(self, meeting_id, sections, profile_id,
                                                 overwrite_edited=overwrite_edited, drafted_with=drafted_with)

    # Pieces of MeetingController that apply_drafted_sections uses.
    _edit_lock = threading.RLock()

    def _require_store(self):
        return self.store

    def _require_record(self, store, meeting_id):
        return store.get_meeting(meeting_id)

    def _emit_changed(self, meeting_id):
        self.events.append({"type": "meetings.changed", "meeting_id": meeting_id})


@pytest.fixture()
def store(data_dir):
    from whisperstream.transcript_store import TranscriptStore

    s = TranscriptStore()
    yield s
    s.close()


def _ready_meeting(store, **changes):
    meeting_id = store.create_meeting(title="Sync")
    store.update_meeting(meeting_id, state="ready", speakers=SPEAKERS, turns=_turns(),
                         notes="My own notes", duration_ms=40_000, **changes)
    return meeting_id


class Env:
    def __init__(self, store, loop, config, *, model_ready=True, answers=None, check_local=None,
                 acquire_error=None, catalog=None):
        self.events: list[dict] = []
        self.released: list = []
        self.acquire_error = acquire_error
        self.config = config
        self.controller = FakeController(store, self.events)
        self.transport = FakeTransport(answers) if answers else SmartTransport()
        self.cloud_calls = 0
        self.local_acquired = 0
        self.enhancer_configs: list = []
        self.service = MeetingNotesService(
            store=lambda: store, config=lambda: self.config, controller=lambda: self.controller,
            broadcast=self.events.append, loop=lambda: loop,
            acquire_local=self._acquire, cloud_enhancer=self._enhancer_for,
            model_ready=lambda _c: model_ready,
            release_local=self._release, check_local=check_local,
            cloud_catalog=(lambda: catalog) if catalog is not None else None,
        )

    def _enhancer_for(self, config):
        self.enhancer_configs.append(config)
        return self

    async def _release(self, resident):
        self.released.append(resident)

    async def _acquire(self):
        self.local_acquired += 1
        if self.acquire_error is not None:
            raise self.acquire_error
        return SimpleNamespace(supervisor=SimpleNamespace(base_url="http://127.0.0.1:1"), inference_lock=None)

    async def structured_completion(self, system, user, **kwargs):
        self.cloud_calls += 1
        return await self.transport.complete(system, user, max_tokens=kwargs["max_tokens"],
                                             schema=kwargs["json_schema"])

    def wait(self, meeting_id, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.service.is_drafting(meeting_id):
                return
            time.sleep(0.02)
        raise AssertionError("draft did not finish")


def _local_config(**overrides):
    return _cloud_config(provider="local", **overrides)


def test_local_draft_uses_customizable_model_and_keeps_user_notes(store, loop, monkeypatch):
    calls = []

    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        calls.append(self._model)
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    env = Env(store, loop, _local_config())
    meeting_id = _ready_meeting(store)
    assert env.service.start(meeting_id) == {"status": "drafting"}
    env.wait(meeting_id)
    record = store.get_meeting(meeting_id)
    assert record["notes"] == "My own notes" and record["profile_id"] == "meeting"
    assert [s["id"] for s in record["sections"]] == ["summary", "topics", "decisions", "action_items"]
    # one piece, the consolidation pass (on for local), the overview
    assert calls == [CUSTOMIZABLE_MODEL_ID] * 3 and env.local_acquired == 1
    notes_events = [e for e in env.events if e["type"] == MEETING_NOTES_EVENT]
    assert notes_events[0] == {"type": MEETING_NOTES_EVENT, "meeting_id": meeting_id, "phase": "drafting", "progress": None}
    assert notes_events[-1]["phase"] == "ready"
    assert env.service.notes_status(record) == "ready"
    assert public_meeting(record, include_turns=False)["notes_status"] == "ready"


def test_local_without_customizable_model_is_typed(store, loop):
    env = Env(store, loop, _local_config(), model_ready=False)
    meeting_id = _ready_meeting(store)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert exc.value.body() == {"error": "needs_customizable_model"}
    profiles = env.service.notes_profiles()
    assert profiles["default_id"] == "meeting"
    assert [p["id"] for p in profiles["profiles"]] == ["meeting", "mine"]
    assert profiles["profiles"][0] == {
        "id": "meeting", "name": "Meeting notes", "kind": "local", "provider": "local",
        "model": CUSTOMIZABLE_MODEL_ID, "usable": False, "reason": "needs_customizable_model",
        "source": "enhancement",
    }


def test_lockdown_forces_local_even_with_a_cloud_provider(store, loop):
    env = Env(store, loop, _cloud_config(lockdown=True), model_ready=False)
    route = env.service.route()
    assert (route.kind, route.provider) == ("local", "local")
    with pytest.raises(NotesStartError) as exc:
        env.service.start(_ready_meeting(store))
    assert exc.value.code == "needs_customizable_model" and env.cloud_calls == 0


def test_cloud_needs_connection_then_meeting_consent(store, loop, data_dir, monkeypatch):
    from whisperstream import byok_consent

    monkeypatch.setattr("whisperstream.consent_disclosure.legal_resource_identity", lambda: LEGAL)
    env = Env(store, loop, _cloud_config())
    meeting_id = _ready_meeting(store)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert exc.value.code == "enhancement_unavailable"  # no connection consent yet

    target = consent_target(env.config)
    byok_consent.record_consent("gemini", "body", target=target, legal_identity=LEGAL)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    body = exc.value.body()
    assert {k: body[k] for k in ("error", "provider", "model")} == {
        "error": "cloud_meeting_consent_required", "provider": "gemini", "model": "gemini-test",
    }
    # The dialog renders exactly the lines whose hash binds the consent record.
    from whisperstream.consent_disclosure import meeting_notes_disclosure_lines
    assert body["lines"] == meeting_notes_disclosure_lines(target)
    assert all(chr(0x2014) not in line for line in body["lines"])

    with pytest.raises(NotesStartError) as exc:
        env.service.record_consent("gemini", "other-model")
    assert exc.value.code == "consent_target_mismatch"
    env.service.record_consent("gemini", "gemini-test")
    env.service.start(meeting_id)
    env.wait(meeting_id)
    assert env.cloud_calls == 2 and store.get_meeting(meeting_id)["sections"]  # one piece + overview

    env.config.enhancement_enabled = False
    assert env.service.route().reason == "enhancement_unavailable"


def test_cloud_draft_stops_when_consent_is_revoked_mid_draft(store, loop, data_dir, monkeypatch):
    from whisperstream import byok_consent

    env = Env(store, loop, _cloud_config())
    target = consent_target(env.config)
    byok_consent.record_consent("gemini", "body", target=target, legal_identity=LEGAL)
    byok_consent.record_meeting_notes_consent(target, legal_identity=LEGAL)
    monkeypatch.setattr(nd, "CLOUD_BUDGET", DraftBudget(120, 2000, 10, 20, 1))

    async def revoking_complete(system, user, *, max_tokens, schema=None, hint=None):
        byok_consent.remove_provider("gemini")
        return json.dumps(EMPTY)

    env.transport.complete = revoking_complete
    meeting_id = _ready_meeting(store)
    env.service.start(meeting_id)
    env.wait(meeting_id)
    assert env.cloud_calls == 1
    assert env.events[-1]["phase"] == "failed" and env.events[-1]["error"] == "enhancement_unavailable"
    assert env.service.notes_status(store.get_meeting(meeting_id)) == "failed"


def test_edited_sections_need_confirmation_and_busy_meetings_refuse(store, loop, monkeypatch):
    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    edited = [{"id": "summary", "items": [{"text": "Mine"}], "edited": True},
              {"id": "decisions", "items": [], "edited": False}]
    env = Env(store, loop, _local_config())
    meeting_id = _ready_meeting(store, sections=edited)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id, profile_id="mine")
    assert exc.value.body() == {"error": "edited_sections", "sections": ["summary"]}
    env.service.start(meeting_id, profile_id="mine", overwrite_edited=True)
    env.wait(meeting_id)
    record = store.get_meeting(meeting_id)
    assert record["sections"][0]["items"][0]["text"] == OVERVIEW["summary"][0]
    assert record["profile_id"] == "mine" and record["notes"] == "My own notes"

    env.controller.busy.add(meeting_id)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id, overwrite_edited=True)
    assert exc.value.code == "meeting_busy"
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id, profile_id="chat")
    assert (exc.value.code, exc.value.status) == ("unknown_profile", 400)


def test_auto_draft_needs_enhancement_on_and_skips_gates_quietly(store, loop):
    env = Env(store, loop, _local_config(enabled=False))
    meeting_id = _ready_meeting(store)
    env.service.auto_draft(meeting_id)
    assert not env.events
    env.config = _cloud_config()  # no consent: stays "none"
    env.service.auto_draft(meeting_id)
    assert not env.events and env.service.notes_status(store.get_meeting(meeting_id)) == "none"


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #


def test_export_writes_contract_sections_with_owner_names_and_times():
    state = nd.NotesState()
    state.apply(parse_piece(json.dumps(PIECE), **IDS))
    state.apply({**EMPTY, "new_decisions": [{"text": "Ship in December.", "at": 30}],
                 "changed_decisions": [{"id": "d1", "at": 30}]})
    sections = nd.state_to_sections(state, OVERVIEW["summary"])
    body = export_markdown(_record(sections=sections))
    assert "## Summary" in body and "## Topics" in body and "## Decisions" in body and "## Action items" in body
    assert "### Beta invite email (0:00)\n\n- The invite links to an old page." in body
    assert "- Ship the new onboarding in the November release. (0:20) (changed later)" in body
    assert "- Daniel fixes the invite link. (Daniel, 0:12)" in body
    assert "—" not in body


# --------------------------------------------------------------------------- #
# REST routes
# --------------------------------------------------------------------------- #


@pytest.fixture()
def api(store, loop, data_dir, monkeypatch):
    from whisperstream.server.routes import meetings as routes
    from whisperstream.server.routes.meetings import register_meeting_routes

    monkeypatch.setattr(routes, "log_access", lambda *a, **k: None)
    monkeypatch.setattr("whisperstream.consent_disclosure.legal_resource_identity", lambda: LEGAL)

    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    env = Env(store, loop, _local_config())
    app = FastAPI()
    register_meeting_routes(
        app,
        controller=lambda: env.controller,
        notes=lambda: env.service,
        current_store=lambda: store,
        request_grant=lambda request: object(),
        acceptance_is_current=lambda grant: True,
        blocked_response=lambda path: JSONResponse(status_code=403, content={"error": "eula"}),
        locked_response=lambda: None,
        history_availability=lambda: SecurityAvailability.READY,
        diagnostics_locked=lambda: True,
        note_activity=lambda: None,
        unavailable_response=lambda availability: None,
    )
    return TestClient(app), env


def test_api_follows_the_notes_contract(api, store, data_dir):
    from whisperstream import byok_consent

    client, env = api
    meeting_id = _ready_meeting(store)
    profiles = client.get("/api/meetings/notes-profiles").json()
    assert profiles["default_id"] == "meeting" and profiles["profiles"][0]["usable"] is True

    started = client.post(f"/api/meetings/{meeting_id}/draft-notes", json={"profile_id": "meeting"})
    assert started.status_code == 202 and started.json() == {"status": "drafting"}
    env.wait(meeting_id)
    detail = client.get(f"/api/meetings/{meeting_id}").json()
    assert detail["notes_status"] == "ready" and detail["notes"] == "My own notes"
    assert detail["sections"][3]["items"][0]["owner_speaker_id"] == "s3"

    env.config = _cloud_config()
    byok_consent.record_consent("gemini", "body", target=consent_target(env.config), legal_identity=LEGAL)
    refused = client.post(f"/api/meetings/{meeting_id}/draft-notes", json={})
    assert refused.status_code == 409
    refusal = refused.json()
    assert refusal["error"] == "cloud_meeting_consent_required"
    assert (refusal["provider"], refusal["model"]) == ("gemini", "gemini-test")
    from whisperstream.consent_disclosure import meeting_notes_disclosure_lines
    assert refusal["lines"] == meeting_notes_disclosure_lines(consent_target(env.config))
    consent = client.post("/api/meetings/notes-consent", json={"provider": "gemini", "model": "gemini-test"})
    assert consent.status_code == 204
    assert byok_consent.has_meeting_notes_consent(consent_target(env.config))
    assert client.post("/api/meetings/missing-id/draft-notes").status_code == 404


# --------------------------------------------------------------------------- #
# Cloud structured transport
# --------------------------------------------------------------------------- #


def test_structured_completion_falls_back_to_json_object_and_refuses_local(data_dir, monkeypatch):
    import httpx

    from whisperstream import llm_enhancer
    from whisperstream.byok_consent import record_consent
    from whisperstream.enhancement_security import EnhancementAdmissionError

    cfg = WhisperstreamConfig.from_dict({
        "enhancement_provider": "openai", "enhancement_enabled": True,
        "enhancement_openai_api_key": "synthetic-key", "enhancement_openai_model": "gpt-test",
    })
    target = consent_target(cfg)
    record_consent(target.provider, "Synthetic test consent", target=target)
    seen = []

    def respond(request):
        payload = json.loads(request.content)
        seen.append(payload["response_format"]["type"])
        if payload["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "schema unsupported"}})
        assert nd.JSON_OBJECT_HINT in payload["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(PIECE)}}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(llm_enhancer.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(respond)))
    enhancer = llm_enhancer.LLMEnhancer(cfg)
    answer = asyncio.run(enhancer.structured_completion(
        "system", "user", json_schema=nd.NOTES_JSON_SCHEMA, json_object_hint=nd.JSON_OBJECT_HINT,
        max_tokens=100, timeout_seconds=5,
    ))
    assert json.loads(answer) == PIECE and seen == ["json_schema", "json_object"]

    cfg.lockdown_mode = True  # effective provider becomes local: never dispatched
    with pytest.raises(EnhancementAdmissionError):
        asyncio.run(enhancer.structured_completion(
            "system", "user", json_schema=nd.NOTES_JSON_SCHEMA, json_object_hint=nd.JSON_OBJECT_HINT,
            max_tokens=100, timeout_seconds=5,
        ))
    assert len(seen) == 2


def test_unnamed_labels_follow_ids_after_a_merge_in_drafts_and_export():
    # s2 was merged away; s3 stays "Speaker 3", not "Speaker 2" by position.
    speakers = [
        {"id": "s1", "display_name": "Priya", "provisional": False},
        {"id": "s3", "display_name": None, "provisional": False},
    ]
    dialogue = [(sid if sid != "s2" else "s1", start, text) for sid, start, text in DIALOGUE]
    record = _record(speakers=speakers, turns=_turns(dialogue))
    roster, _chunks = chunk_transcript(record, 7000)
    assert roster == {"s1": "Priya", "s3": "Speaker 3"}
    body = export_markdown(record)
    assert "**Speaker 3** [0:12]" in body and "Speaker 2" not in body


def test_silent_meeting_reports_no_speech_and_refuses_draft_up_front(store, loop):
    env = Env(store, loop, _local_config())
    meeting_id = store.create_meeting(title="Quiet")
    store.update_meeting(meeting_id, state="ready", speakers=[], turns=[], duration_ms=8_000)
    record = store.get_meeting(meeting_id)
    assert public_meeting(record, include_turns=True)["has_speech"] is False
    assert public_meeting(record, include_turns=False)["has_speech"] is False
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert (exc.value.status, exc.value.body()) == (409, {"error": "no_transcript"})
    assert env.local_acquired == 0 and not env.service.is_drafting(meeting_id)
    assert not [e for e in env.events if e["type"] == MEETING_NOTES_EVENT]
    env.config.enhancement_enabled = True
    env.service.auto_draft(meeting_id)  # skipped quietly
    assert not env.service.is_drafting(meeting_id)


def test_meeting_with_words_reports_speech(store):
    record = store.get_meeting(_ready_meeting(store))
    assert public_meeting(record, include_turns=True)["has_speech"] is True
    assert public_meeting(record, include_turns=False)["has_speech"] is True


def test_local_borrow_is_released_after_the_draft(store, loop, monkeypatch):
    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    env = Env(store, loop, _local_config())
    meeting_id = _ready_meeting(store)
    env.service.start(meeting_id)
    env.wait(meeting_id)
    assert env.local_acquired == 1 and len(env.released) == 1


def test_insufficient_memory_is_typed_in_profiles_start_and_event(store, loop):
    env = Env(store, loop, _local_config(), check_local=lambda: "insufficient_memory")
    meeting_id = _ready_meeting(store)
    profile = env.service.notes_profiles()["profiles"][0]
    assert (profile["usable"], profile["reason"]) == (False, "insufficient_memory")
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert (exc.value.status, exc.value.body()) == (409, {"error": "insufficient_memory"})

    # Memory that fit at the check but not at the borrow fails the job typed.
    env = Env(store, loop, _local_config(), acquire_error=nd.NotesDraftError("insufficient_memory"))
    assert env.service.start(meeting_id) == {"status": "drafting"}
    env.wait(meeting_id)
    failed = [e for e in env.events if e["type"] == MEETING_NOTES_EVENT][-1]
    assert (failed["phase"], failed["error"]) == ("failed", "insufficient_memory")
    assert env.released == []


# --------------------------------------------------------------------------- #
# Notes model setting
# --------------------------------------------------------------------------- #


def _notes_model_config(provider="openai", model="gpt-notes", **overrides):
    config = _cloud_config(**overrides)
    config.meeting_notes_provider = provider
    config.meeting_notes_model = model
    config.meeting_notes_mode = "model" if provider else "enhancement"
    config.enhancement_gemini_api_key = "k"
    config.enhancement_openai_api_key = "openai-key"
    config.enhancement_anthropic_api_key = ""
    config.enhancement_api_key = "k"
    return config


def test_default_notes_model_follows_enhancement_and_lists_keyed_providers(store, loop):
    config = _notes_model_config(provider="", model="")
    env = Env(store, loop, config)
    route = env.service.route()
    assert (route.kind, route.provider, route.model, route.source) == ("cloud", "gemini", "gemini-test", "enhancement")
    notes_model = env.service.notes_profiles()["notes_model"]
    assert notes_model["provider"] == "" and notes_model["model"] == ""
    assert notes_model["enhancement"] == {"kind": "cloud", "provider": "gemini", "model": "gemini-test",
                                          "local_model": CUSTOMIZABLE_MODEL_ID, "fine_tuned": False}
    assert (notes_model["mode"], notes_model["endpoint"], notes_model["options"]["model"]) == ("enhancement", "", None)
    # Cloud choices: providers with a stored key, each with the packaged catalog.
    assert [p["id"] for p in notes_model["providers"]] == ["gemini", "openai"]
    assert notes_model["providers"][0]["models"][0] == {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite"}
    assert notes_model["suggestion"] is None and notes_model["lockdown"] is False


def test_cloud_notes_model_uses_its_own_provider_consent_and_enhancer(store, loop, data_dir, monkeypatch):
    from whisperstream import byok_consent
    from whisperstream.meetings.notes_service import notes_route_config

    monkeypatch.setattr("whisperstream.consent_disclosure.legal_resource_identity", lambda: LEGAL)
    config = _notes_model_config()
    # Dictation is connected; the notes model is not yet.
    byok_consent.record_consent("gemini", "body", target=consent_target(config), legal_identity=LEGAL)
    env = Env(store, loop, config)
    meeting_id = _ready_meeting(store)
    route = env.service.route()
    assert (route.kind, route.provider, route.model, route.source) == ("cloud", "openai", "gpt-notes", "notes")
    assert (route.usable, route.reason) == (False, "notes_model_unavailable")
    profile = env.service.notes_profiles()["profiles"][0]
    assert (profile["provider"], profile["model"], profile["source"], profile["reason"]) == (
        "openai", "gpt-notes", "notes", "notes_model_unavailable")
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert exc.value.code == "notes_model_unavailable"

    _, view, _ = notes_route_config(config)
    notes_target = consent_target(view, provider="openai")
    byok_consent.record_consent("openai", "body", target=notes_target, legal_identity=LEGAL)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert (exc.value.body()["error"], exc.value.body()["model"]) == ("cloud_meeting_consent_required", "gpt-notes")
    env.service.record_consent("openai", "gpt-notes")
    assert byok_consent.has_meeting_notes_consent(notes_target)
    env.service.start(meeting_id)
    env.wait(meeting_id)
    assert env.cloud_calls == 2 and store.get_meeting(meeting_id)["sections"]
    sent_with = env.enhancer_configs[-1]
    assert (sent_with.enhancement_provider, sent_with.enhancement_openai_model) == ("openai", "gpt-notes")
    # The drafted notes remember their route, so a later notes model change offers Redraft.
    record = store.get_meeting(meeting_id)
    assert record["drafted_with"] == {"provider": "openai", "model": "gpt-notes"}
    assert public_meeting(record, include_turns=False)["drafted_with"] == {"provider": "openai", "model": "gpt-notes"}
    # Dictation's stored selection is untouched.
    assert (config.enhancement_provider, config.enhancement_openai_model) == ("gemini", "gpt-test")

    config.enhancement_enabled = False
    assert env.service.route().reason == "enhancement_unavailable"
    config.enhancement_enabled = True
    config.enhancement_openai_api_key = ""
    assert env.service.route().reason == "notes_model_unavailable"
    assert [p["id"] for p in env.service.notes_profiles()["notes_model"]["providers"]] == ["gemini"]


def test_local_notes_model_drafts_on_device_while_dictation_is_cloud(store, loop, monkeypatch):
    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    env = Env(store, loop, _notes_model_config(provider="local", model=""))
    route = env.service.route()
    assert (route.kind, route.usable, route.source) == ("local", True, "notes")
    meeting_id = _ready_meeting(store)
    env.service.start(meeting_id)
    env.wait(meeting_id)
    assert env.local_acquired == 1 and env.cloud_calls == 0
    assert [e for e in env.events if e["type"] == MEETING_NOTES_EVENT][-1]["phase"] == "ready"
    assert store.get_meeting(meeting_id)["drafted_with"] == {"provider": "local", "model": CUSTOMIZABLE_MODEL_ID}
    # Notes drafted before the route was recorded report none.
    assert public_meeting(store.get_meeting(_ready_meeting(store)), include_turns=False)["drafted_with"] is None

    missing = Env(store, loop, _notes_model_config(provider="local", model=""), model_ready=False)
    assert (missing.service.route().reason, missing.service.route().source) == ("needs_customizable_model", "notes")


def test_lockdown_forces_local_notes_and_offers_no_cloud_models(store, loop):
    env = Env(store, loop, _notes_model_config(lockdown=True))
    route = env.service.route()
    assert (route.kind, route.source) == ("local", "enhancement")
    notes_model = env.service.notes_profiles()["notes_model"]
    assert notes_model["lockdown"] is True and notes_model["providers"] == []
    # The stored choice survives Lockdown.
    assert (notes_model["provider"], notes_model["model"]) == ("openai", "gpt-notes")


def test_notes_view_uses_only_the_notes_providers_key_and_never_mutates_config():
    from whisperstream.meetings.notes_service import notes_route_config

    config = WhisperstreamConfig(
        enhancement_provider="gemini", enhancement_gemini_api_key="gemini-key",
        enhancement_api_key="gemini-key", meeting_notes_provider="anthropic",
        meeting_notes_model="claude-sonnet-5", meeting_notes_mode="model",
    )
    provider, view, source = notes_route_config(config)
    assert (provider, source) == ("anthropic", "notes")
    assert view is not config
    assert view.effective_provider() == "anthropic" and view.enhancement_anthropic_model == "claude-sonnet-5"
    assert view.active_api_key() == ""  # never the dictation provider's key
    assert (config.enhancement_provider, config.enhancement_anthropic_model) == ("gemini", "claude-haiku-4-5-20251001")
    assert notes_route_config(WhisperstreamConfig(enhancement_provider="gemini"))[2] == "enhancement"


def _flagged_catalog(model="gemini-4-hydrogen"):
    """The bundled catalog with exactly ``model`` (or, for None, no row) flagged for notes."""
    from whisperstream.cloud_model_manifest import load_bundled_manifest

    catalog = load_bundled_manifest()
    for row in catalog["gemini"]:
        row.pop("notes_recommended", None)
        if row["id"] == model:
            row["notes_recommended"] = True
    return catalog


def test_flash_lite_notes_route_suggests_the_notes_recommended_model(store, loop, data_dir):
    from whisperstream import byok_consent

    config = _notes_model_config(provider="", model="")
    config.enhancement_gemini_model = "gemini-3.5-flash-lite"
    byok_consent.record_consent("gemini", "body", target=consent_target(config), legal_identity=LEGAL)

    # No catalog row flagged: no suggestion.
    assert Env(store, loop, config, catalog=_flagged_catalog(None)).service.notes_profiles()["notes_model"]["suggestion"] is None
    # The bundled catalog flags Gemini 4 Helium (owner pick).
    assert Env(store, loop, config).service.notes_profiles()["notes_model"]["suggestion"] == {
        "provider": "gemini", "model": "gemini-helium", "label": "Gemini 4 Helium"}

    env = Env(store, loop, config, catalog=_flagged_catalog())
    notes_model = env.service.notes_profiles()["notes_model"]
    assert notes_model["suggestion"] == {"provider": "gemini", "model": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen"}
    gemini = next(p for p in notes_model["providers"] if p["id"] == "gemini")
    assert [m for m in gemini["models"] if m.get("notes_recommended")] == [
        {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen", "notes_recommended": True}]

    # Unusable routes and other models get no suggestion; nothing is changed.
    config.enhancement_enabled = False
    assert env.service.notes_profiles()["notes_model"]["suggestion"] is None
    config.enhancement_enabled = True
    config.enhancement_gemini_model = "gemini-3.7-flash"
    assert env.service.notes_profiles()["notes_model"]["suggestion"] is None
    assert (config.meeting_notes_provider, config.meeting_notes_model) == ("", "")


def test_notes_so_far_never_show_an_ellipsis_or_a_cut_point():
    # A visible "…" in the notes so far taught the model to end points with one.
    state = nd.NotesState()
    long_point = "We agreed the onboarding checklist needs a second pass from design " * 3
    state.topics.append(nd._Topic("t1", "Onboarding " * 30, 10.0, ["Short point.", long_point.strip(), "Third."]))
    state.decisions.append(nd._Decision("d1", "Ship it " * 40, 20.0))
    view = state.view(5_000, {"s1": "Speaker 1"})
    assert "…" not in view and "..." not in view
    topic_line = next(line for line in view.splitlines() if line.startswith("t1 "))
    assert "Short point." in topic_line and "Third." not in topic_line  # whole points only


def test_trailing_ellipsis_is_removed_from_model_text():
    assert nd._text("Discussion on whether the scope of the pilot…") == "Discussion on whether the scope of the pilot"
    assert nd._text("Pricing is still open...") == "Pricing is still open"
    assert nd._text("…") is None
    assert nd._text("Keep the … in the middle.") == "Keep the … in the middle."


# --------------------------------------------------------------------------- #
# Speaker placeholders
# --------------------------------------------------------------------------- #


def test_prompts_ask_for_placeholders_and_substance_not_narration():
    # The tuned prompts (owner-approved 2026-11-13) word this per route; each still shows a
    # {sN} example and forbids names, "Speaker 2" labels and bare ids.
    for prompt in (nd.LOCAL_PIECE_PROMPT, nd.CLOUD_PIECE_PROMPT, nd.overview_prompt(3, "local"),
                   nd.overview_prompt(3, "cloud")):
        assert "{s2}" in prompt and "Speaker 2" in prompt and "name" in prompt
    assert 'Never write "{s1} said"' in nd.overview_prompt(3)
    assert "at most 3 short sentences" in nd.overview_prompt(3) and "{sentences}" not in nd.overview_prompt(3)


def test_unknown_placeholders_become_someone_and_known_ones_stay():
    data = json.loads(json.dumps(PIECE))
    data["new_action_items"][0]["text"] = "{s9} sends the table to {S2}."
    data["new_decisions"][0]["text"] = "{s1} and {Daniel} agreed to ship."
    data["new_topics"][0]["points"] = ["Pricing stays open. {x} raised it."]
    change = parse_piece(json.dumps(data), **IDS)
    assert change["new_action_items"][0]["text"] == "Someone sends the table to {s2}."
    assert change["new_decisions"][0]["text"] == "{s1} and someone agreed to ship."
    assert change["new_topics"][0]["points"] == ["Pricing stays open. Someone raised it."]
    assert nd.parse_overview(json.dumps({"summary": ["{s3} owns it; {s4} left."]}), sentences=3,
                          speaker_ids={"s1", "s3"}) == ["{s3} owns it; someone left."]


def test_overview_input_keeps_placeholders_and_the_draft_stores_them():
    piece = {**EMPTY, "new_action_items": [{"text": "{s3} fixes the invite link.", "owner": "s3", "at": 12}]}
    transport = FakeTransport([piece, {"summary": ["{s3} fixes the link; {s7} watches."]}])
    sections = _draft(transport)
    overview_user = transport.calls[1][1]
    assert "- {s3} fixes the invite link. (owner {s3})" in overview_user
    summary = next(s for s in sections if s["id"] == "summary")
    assert summary["items"] == [{"text": "{s3} fixes the link; someone watches."}]
    actions = next(s for s in sections if s["id"] == "action_items")
    assert actions["items"][0]["text"] == "{s3} fixes the invite link."


def test_render_note_text_uses_current_names_merges_and_labels():
    from whisperstream.meetings.model import note_speaker_names, render_note_text
    from whisperstream.meetings.records import notes_speaker_names

    names = notes_speaker_names(_record())
    assert render_note_text("{s1} asks {s2}; {s3} agrees.", names) == "Priya asks Speaker 2; Daniel agrees."
    # Unknown final ids render as their label; other braces stay as typed; plain text is unchanged.
    assert render_note_text("{s9} and {not a ref} and {x}", names) == "Speaker 9 and {not a ref} and {x}"
    assert render_note_text("No people here.", names) == "No people here."
    merged = note_speaker_names([
        {"id": "s1", "display_name": "Priya"},
        {"id": "s2", "display_name": "Old", "merged_into": "s3", "merge": {}},
        {"id": "s3", "display_name": None},
        {"id": "s4", "display_name": None, "merged_into": "s2", "merge": {}},
    ])
    assert merged == {"s1": "Priya", "s3": "Speaker 3", "s2": "Speaker 3", "s4": "Speaker 3"}


def test_export_renders_placeholders_and_merged_owner():
    speakers = [
        {"id": "s1", "display_name": "Priya", "provisional": False},
        {"id": "s3", "display_name": "Daniel", "provisional": False},
        {"id": "s2", "display_name": None, "provisional": False, "merged_into": "s3", "merge": {}},
    ]
    sections = [
        {"id": "summary", "items": [{"text": "{s2} proposed a pilot."}], "edited": False},
        {"id": "topics", "items": [{"text": "{s1}'s pricing", "heading": True, "at": 0},
                                   {"text": "{s1} objected."}], "edited": False},
        {"id": "action_items", "items": [{"text": "{s2} sends the table.", "owner_speaker_id": "s2"}],
         "edited": False},
    ]
    body = export_markdown(_record(speakers=speakers, sections=sections))
    assert "- Daniel proposed a pilot." in body
    assert "### Priya's pricing (0:00)" in body and "- Priya objected." in body
    assert "- Daniel sends the table. (Daniel)" in body
    assert "{s" not in body


def test_roster_labels_and_names_become_placeholders():
    roster = {"s1": "Speaker 1", "s2": "Saili", "s3": "Speaker 12", "s4": "You"}
    out = nd.roster_refs("Speaker 1 and Saili agreed; Speaker 12 owns it; s2 too. You decide.", roster)
    assert out == "{s1} and {s2} agreed; {s3} owns it; {s2} too. You decide."
    # Existing placeholders and partial words are left alone.
    assert nd.roster_refs("{s1} met Sailing", roster) == "{s1} met Sailing"
    # A name two speakers share stays as written.
    assert nd.roster_refs("Alex agreed", {"s1": "Alex", "s2": "Alex"}) == "Alex agreed"


# --------------------------------------------------------------------------- #
# Consolidation pass
# --------------------------------------------------------------------------- #

CPIECE = {
    "new_topics": [
        {"title": "Beta invite", "start": 0, "points": ["The invite links to an old page."]},
        {"title": "Release timing", "start": 20, "points": ["Onboarding ships in November."]},
        {"title": "Invite email fix", "start": 6, "points": ["The fix is a one line change."]},
    ],
    "topic_points": [],
    "new_decisions": [
        {"text": "Ship the new onboarding in the November release.", "at": 20},
        {"text": "Move the release notes.", "at": 28},
    ],
    "changed_decisions": [],
    "new_action_items": [
        {"text": "Fix the invite link.", "owner": "s1", "at": 12},
        {"text": "Write the release notes.", "owner": None, "at": 28},
    ],
}
CONSOLIDATED = {
    "topics": [{"title": "Beta invite email", "from": ["t1", "t3"], "points": [
        "The invite links to an old page.", "The fix is a one line change.", "the invite links to an old page.",
    ]}],
    "decisions": [{"id": "d2", "keep": False, "changed": False, "text": ""}],
    "action_items": [{"id": "a1", "keep": True, "text": "Daniel fixes the invite link.", "owner": "s3"}],
}


def test_consolidation_merges_topics_drops_proposals_and_fixes_owners():
    transport = FakeTransport([CPIECE, CONSOLIDATED, OVERVIEW])
    progress = []
    sections = {s["id"]: s for s in _draft(transport, budget=LOCAL_BUDGET,
                                           on_progress=lambda d, t: progress.append((d, t)))}
    # A merged topic sits where its earliest source was and starts at the earliest start.
    assert sections["topics"]["items"] == [
        {"text": "Beta invite email", "heading": True, "at": 0.0},
        {"text": "The invite links to an old page."},
        {"text": "The fix is a one line change."},
        {"text": "Release timing", "heading": True, "at": 20.0},
        {"text": "Onboarding ships in November."},
    ]
    assert sections["decisions"]["items"] == [
        {"text": "Ship the new onboarding in the November release.", "at": 20.0}]
    assert sections["action_items"]["items"] == [
        {"text": "{s3} fixes the invite link.", "owner_speaker_id": "s3", "at": 12.0},
        {"text": "Write the release notes.", "at": 28.0},
    ]
    system, user, max_tokens = transport.calls[1]
    assert system.startswith(nd.LOCAL_CONSOLIDATE_PROMPT) and max_tokens == LOCAL_BUDGET.consolidate_max_tokens
    # Each decision and action item carries the transcript lines around its time.
    assert "a1 [0:12] Fix the invite link. (owner {s1})" in user
    assert "  | [12] Daniel (s3): I can fix that today, it's a one line change." in user
    assert "  | [28] Speaker 2 (s2): Agreed. Release notes wait until Thursday." in user
    props = transport.schemas[1]["schema"]["properties"]
    assert props["decisions"]["items"]["properties"]["id"]["enum"] == ["d1", "d2"]
    assert props["action_items"]["items"]["properties"]["owner"]["enum"] == ["s1", "s2", "s3", None]
    # The overview is written from the consolidated notes.
    assert "Move the release notes" not in transport.calls[2][1]
    assert progress[0] == (0, 3) and progress[-1] == (3, 3)


def test_consolidation_can_clear_but_never_set_changed_and_shows_the_change():
    roster, lines = nd._roster_and_lines(_record())
    state = nd.NotesState(decisions=[
        nd._Decision("d1", "Ship in November.", 20.0, changed=True, changed_at=28.0),
        nd._Decision("d2", "Notes wait until Thursday.", 28.0),
    ])
    entries = nd.consolidation_entries(state, lines, roster, 2000)
    assert "d1 (changed later) [0:20] Ship in November." in entries[0].block
    assert "| [28] Speaker 2 (s2): Agreed." in entries[0].block   # where it changed
    answer = nd.parse_consolidation(json.dumps({"topics": [], "action_items": [], "decisions": [
        {"id": "d1", "keep": True, "changed": False, "text": ""},
        {"id": "d2", "keep": True, "changed": True, "text": "Release notes wait until Thursday."},
    ]}), speaker_ids={"s1", "s2", "s3"}, topic_ids=set(), decision_ids={"d1", "d2"}, action_ids=set())
    result = nd.consolidated_state(state, answer, roster)
    assert [(d.text, d.changed) for d in result.decisions] == [
        ("Ship in November.", False), ("Release notes wait until Thursday.", False)]


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(extra=[]),
    lambda d: d["decisions"][0].update(id="d9"),                 # unknown id
    lambda d: d["action_items"][0].update(owner="Daniel"),       # a name, not an id
    lambda d: d["topics"][0].update({"from": ["t1", "t9"]}),
    lambda d: d["decisions"][0].update(keep="no"),
])
def test_parse_consolidation_rejects_invalid_answers(mutate):
    data = json.loads(json.dumps(CONSOLIDATED))
    mutate(data)
    with pytest.raises(nd._InvalidOutput):
        nd.parse_consolidation(json.dumps(data), speaker_ids={"s1", "s2", "s3"}, topic_ids={"t1", "t2", "t3"},
                               decision_ids={"d1", "d2"}, action_ids={"a1", "a2"})


def test_consolidation_failure_keeps_the_unconsolidated_notes():
    expected = _draft(FakeTransport([CPIECE, OVERVIEW]))
    transport = FakeTransport([CPIECE, NotesDraftError("timeout"), OVERVIEW])
    assert _draft(transport, budget=LOCAL_BUDGET) == expected
    # A cloud route that is no longer allowed still stops the draft.
    with pytest.raises(NotesDraftError) as exc:
        _draft(FakeTransport([CPIECE, NotesDraftError("enhancement_unavailable")]), budget=LOCAL_BUDGET)
    assert exc.value.code == "enhancement_unavailable"


def test_long_notes_are_consolidated_in_chunks_with_their_own_ids():
    budget = dataclasses.replace(LOCAL_BUDGET, consolidate_chars=10)   # one entry per chunk
    transport = FakeTransport([PIECE, KEEP_ALL, KEEP_ALL, KEEP_ALL, OVERVIEW])
    progress = []
    _draft(transport, budget=budget, on_progress=lambda d, t: progress.append((d, t)))
    caps = [{k: s["schema"]["properties"][k]["maxItems"] for k in ("topics", "decisions", "action_items")}
            for s in transport.schemas[1:4]]
    assert caps == [{"topics": 1, "decisions": 0, "action_items": 0},
                    {"topics": 0, "decisions": 1, "action_items": 0},
                    {"topics": 0, "decisions": 0, "action_items": 1}]
    assert "<NOTES>\nTopics:\nt1 [0:00] Beta invite email" in transport.calls[1][1]
    assert progress[-1] == (5, 5)


def test_invalid_chunk_is_halved_and_a_failing_half_keeps_its_items():
    drop_d1 = {"topics": [], "decisions": [{"id": "d1", "keep": False, "changed": False, "text": ""}],
               "action_items": []}
    transport = FakeTransport([PIECE, "bad", "bad", "bad", "bad", drop_d1, OVERVIEW])
    sections = {s["id"]: s for s in _draft(transport, budget=LOCAL_BUDGET)}
    assert len(transport.calls) == 7
    assert sections["topics"]["items"][0]["text"] == "Beta invite email"   # skipped half: kept
    assert sections["decisions"]["items"] == []                          # valid half applied
    assert len(sections["action_items"]["items"]) == 1

    transport = FakeTransport([PIECE, nd._ContextExceeded(), KEEP_ALL, KEEP_ALL, OVERVIEW])
    _draft(transport, budget=LOCAL_BUDGET)
    assert len(transport.calls) == 5 and len(transport.calls[2][1]) < len(transport.calls[1][1])


def test_evidence_is_an_excerpt_around_the_moment_in_a_long_turn():
    words = " ".join(f"w{i}" for i in range(400))
    line = nd._Line("s1", 100.0, words, 200.0)
    out = nd.evidence_lines([line], {"s1": "Priya"}, [150.0], 240)
    assert len(out) == 1 and out[0].startswith("[100] Priya (s1): ")
    text = out[0].split(": ", 1)[1]
    assert len(text) <= 120 and "w0" not in text.split() and "w399" not in text.split()
    assert any(f"w{i}" in text.split() for i in range(190, 211))
    assert nd.evidence_lines([line], {}, [None], 240) == []


def test_consolidation_never_logs_content(caplog):
    caplog.set_level("DEBUG")
    _draft(FakeTransport([CPIECE, "oops", CONSOLIDATED, OVERVIEW]), budget=LOCAL_BUDGET)
    text = caplog.text
    assert "meeting notes consolidated chunks=1" in text
    for secret in ("Priya", "Daniel", "invite", "onboarding", "release"):
        assert secret not in text


def test_each_route_has_its_own_tuned_prompts():
    # Gemma's piece and consolidation prompts differ from Gemini's; the overview is shared.
    assert nd.route_prompt("piece", "local") != nd.route_prompt("piece", "cloud")
    assert nd.route_prompt("consolidate", "local") != nd.route_prompt("consolidate", "cloud")
    assert nd.route_prompt("overview", "local") == nd.route_prompt("overview", "cloud")
    assert nd.CLOUD_CONSOLIDATE_PROMPT == nd.CONSOLIDATE_SYSTEM_PROMPT  # untuned: cloud drafts in one piece
    assert nd.CLOUD_BUDGET.prompt_route == "cloud"
    # Ollama and custom endpoints draft in local-shaped calls, so they use the local prompts.
    assert nd.LOCAL_BUDGET.prompt_route == "local" and nd.SMALL_CLOUD_BUDGET.prompt_route == "local"


@pytest.mark.parametrize("budget,route", [
    (dataclasses.replace(nd.CLOUD_BUDGET, consolidate=True), "CLOUD"),
    (dataclasses.replace(nd.SMALL_CLOUD_BUDGET, consolidate=True), "LOCAL"),
    (LOCAL_BUDGET, "LOCAL"),
])
def test_drafter_uses_the_budget_route_prompts(monkeypatch, budget, route):
    for kind in nd.PROMPT_KINDS:
        for name in ("LOCAL", "CLOUD"):
            monkeypatch.setattr(nd, f"{name}_{kind.upper()}_PROMPT", f"{name} {kind} at most {{sentences}}")
    answers = {"piece": CPIECE, "consolidate": KEEP_ALL, "overview": OVERVIEW}
    systems = []

    class RouteTransport:
        async def complete(self, system, user, *, max_tokens, schema=None, hint=None):
            systems.append(system)
            return json.dumps(answers[system.split()[1]])

    _draft(RouteTransport(), budget=budget)
    assert systems == [f"{route} piece at most {{sentences}}", f"{route} consolidate at most {{sentences}}",
                       f"{route} overview at most 3"]


# --------------------------------------------------------------------------- #
# List caps scale with the meeting minutes a call covers (runaway guards only)
# --------------------------------------------------------------------------- #

TODAYS_SLICE_CAPS = {"new_topics": 6, "topic_points": 4, "new_decisions": 10, "changed_decisions": 10,
                     "new_action_items": 10, "points": 4}


def _schema_caps(schema):
    props = schema["schema"]["properties"]
    caps = {key: props[key]["maxItems"] for key in nd._PER_PIECE}
    caps["points"] = props["new_topics"]["items"]["properties"]["points"]["maxItems"]
    return caps


def _no_refs(caps):
    """Caps as a schema shows them before the notes have any topic or decision ids."""
    return {**caps, "topic_points": 0, "changed_decisions": 0}


def _spread_turns(minutes, count):
    """``count`` short turns spread evenly over ``minutes`` of meeting (the last ends by then)."""
    step = (minutes * 60 - 2) / max(1, count - 1)
    return _turns([(f"s{i % 3 + 1}", round(i * step, 1), f"Point number {i} about the plan.") for i in range(count)])


def test_slice_of_up_to_ten_minutes_keeps_todays_caps():
    assert nd.piece_caps(2) == nd.piece_caps(0) == nd.piece_caps(10) == TODAYS_SLICE_CAPS
    assert _schema_caps(nd.piece_json_schema(["s1"], ["t1"], ["d1"], nd.piece_caps(2))) == TODAYS_SLICE_CAPS
    assert _schema_caps(nd.piece_json_schema(["s1"], ["t1"], ["d1"])) == TODAYS_SLICE_CAPS
    # A slice past ten minutes scales like any other call; points per topic stay 4.
    assert nd.piece_caps(15)["new_topics"] == 9 and nd.piece_caps(15)["points"] == 4


@pytest.mark.parametrize("minutes,expected", [
    (30, {"new_topics": 18, "topic_points": 12, "new_decisions": 30, "changed_decisions": 30,
          "new_action_items": 30, "points": 8}),
    (180, {"new_topics": 108, "topic_points": 72, "new_decisions": 180, "changed_decisions": 180,
           "new_action_items": 180, "points": 8}),
])
def test_whole_meeting_caps_scale_with_minutes(minutes, expected):
    assert nd.piece_caps(minutes, whole_meeting=True) == expected
    limits = nd.meeting_limits(minutes)
    assert limits["topics"] >= expected["new_topics"] and limits["decisions"] >= expected["new_decisions"]
    assert limits["actions"] >= expected["new_action_items"]
    assert nd.meeting_limits(30) == {"topics": 40, "decisions": 60, "actions": 60}   # floors kept


def test_drafter_sizes_each_call_from_its_transcript_minutes():
    # Local slices of a 2-minute meeting: today's caps.
    record = _record(turns=_spread_turns(2, 20), duration_ms=120_000)
    _roster, pieces = nd.transcript_pieces(record, SMALL.piece_chars)
    assert len(pieces) > 1 and all(p.minutes <= 2 for p in pieces)
    transport = FakeTransport([EMPTY] * len(pieces) + [OVERVIEW])
    _draft(transport, record=record, budget=SMALL)
    assert all(_schema_caps(s) == _no_refs(TODAYS_SLICE_CAPS) for s in transport.schemas[:len(pieces)])

    # The whole meeting in one call: 30 minutes scale by 3, 8 points per topic.
    record = _record(turns=_spread_turns(30, 40), duration_ms=1_800_000)
    transport = FakeTransport([EMPTY, OVERVIEW])
    _draft(transport, record=record, budget=nd.CLOUD_BUDGET)
    assert _schema_caps(transport.schemas[0]) == _no_refs(nd.piece_caps(30, whole_meeting=True))


def test_three_hour_whole_meeting_answer_is_kept_whole():
    record = _record(turns=_spread_turns(180, 60), duration_ms=180 * 60_000)
    caps = nd.piece_caps(180, whole_meeting=True)
    answer = {
        "new_topics": [{"title": f"Topic {i}", "start": i * 100, "points": [f"Point {i}.{j}" for j in range(8)]}
                       for i in range(caps["new_topics"])],
        "topic_points": [], "changed_decisions": [],
        "new_decisions": [{"text": f"Decision {i}", "at": i * 50} for i in range(caps["new_decisions"])],
        "new_action_items": [{"text": f"Task {i}", "owner": "s1", "at": i * 50}
                             for i in range(caps["new_action_items"])],
    }
    transport = FakeTransport([answer, OVERVIEW])
    sections = {s["id"]: s for s in _draft(transport, record=record, budget=nd.CLOUD_BUDGET)}
    assert _schema_caps(transport.schemas[0]) == _no_refs(caps)
    headings = [i for i in sections["topics"]["items"] if i.get("heading")]
    assert len(headings) == 108 and len(sections["topics"]["items"]) == 108 * 9
    assert len(sections["decisions"]["items"]) == 180 and len(sections["action_items"]["items"]) == 180


def test_parse_piece_keeps_everything_the_schema_allows_and_trims_past_it():
    caps = nd.piece_caps(180, whole_meeting=True)
    full = {
        "new_topics": [{"title": f"T{i}", "start": 1, "points": [f"p{j}" for j in range(8)]}
                       for i in range(caps["new_topics"])],
        "topic_points": [{"id": "t1", "points": [f"q{j}" for j in range(8)]}] * caps["topic_points"],
        "new_decisions": [{"text": f"d{i}", "at": 1} for i in range(caps["new_decisions"])],
        "changed_decisions": [{"id": "d1", "at": 1}] * caps["changed_decisions"],
        "new_action_items": [{"text": f"a{i}", "owner": None, "at": 1} for i in range(caps["new_action_items"])],
    }
    change = parse_piece(json.dumps(full), **IDS, caps=caps)
    assert {key: len(change[key]) for key in nd._PER_PIECE} == {key: caps[key] for key in nd._PER_PIECE}
    assert all(len(t["points"]) == 8 for t in change["new_topics"] + change["topic_points"])
    over = json.loads(json.dumps(full))
    over["new_topics"][0]["points"].append("p8")
    over["new_decisions"].append({"text": "one more", "at": 1})
    change = parse_piece(json.dumps(over), **IDS, caps=caps)
    assert len(change["new_topics"][0]["points"]) == 8 and len(change["new_decisions"]) == 180
    # A slice keeps 4 points, as its schema allows.
    assert len(parse_piece(json.dumps(full), **IDS)["new_topics"][0]["points"]) == 4


def test_consolidation_caps_scale_with_the_minutes_a_chunk_covers():
    roster, lines = nd._roster_and_lines(_record(turns=_spread_turns(60, 30), duration_ms=3_600_000))
    state = nd.NotesState(topics=[nd._Topic(f"t{i + 1}", f"Topic {i}", i * 600.0, [f"p{i}"]) for i in range(6)])
    entries = nd.consolidation_entries(state, lines, roster, 480)
    # Six topics ten minutes apart, the last running to the end of the meeting: 60 minutes.
    assert nd.chunk_minutes(entries) == pytest.approx(60, abs=0.1)
    assert nd.chunk_minutes(entries[:1]) == pytest.approx(10)
    assert nd.merged_points_cap(nd.chunk_minutes(entries[:1])) == 10 == nd.MAX_MERGED_POINTS
    assert nd.merged_points_cap(60) == 60 and nd.merged_points_cap(180) == 180

    budget = dataclasses.replace(LOCAL_BUDGET, consolidate_chars=100_000)   # one chunk
    transport = FakeTransport([KEEP_ALL])
    drafter = NotesDrafter(transport, budget)
    asyncio.run(drafter._consolidate_chunk(entries, "system", "<SPEAKERS></SPEAKERS>", {"s1"}, None))
    points = transport.schemas[0]["schema"]["properties"]["topics"]["items"]["properties"]["points"]
    assert points["maxItems"] == nd.merged_points_cap(nd.chunk_minutes(entries)) == 60

    # The parser keeps what that schema allows, and the empty-points fallback uses the same cap.
    merged = {"topics": [{"title": "All", "from": [t.id for t in state.topics],
                          "points": [f"m{i}" for i in range(61)]}], "decisions": [], "action_items": []}
    ids = {"speaker_ids": {"s1"}, "topic_ids": {t.id for t in state.topics}, "decision_ids": set(),
           "action_ids": set()}
    assert len(nd.parse_consolidation(json.dumps(merged), **ids, max_points=60)["topics"][0]["points"]) == 60
    assert len(nd.parse_consolidation(json.dumps(merged), **ids)["topics"][0]["points"]) == 10
    many = nd.NotesState(topics=[nd._Topic(f"t{i + 1}", f"T{i}", i * 600.0, [f"p{i}.{j}" for j in range(6)])
                                 for i in range(6)])
    merged["topics"][0]["points"] = []
    result = nd.consolidated_state(many, nd.parse_consolidation(json.dumps(merged), **ids, max_points=60), roster)
    assert len(result.topics) == 1 and len(result.topics[0].points) == 36


# --------------------------------------------------------------------------- #
# Connect a notes provider in place (the notes model menu's Connect dialog)
# --------------------------------------------------------------------------- #

HYDROGEN = "gemini-4-hydrogen"


def _connect_config(**overrides):
    """Dictation on Anthropic; no Gemini key yet."""
    values = dict(
        enhancement_enabled=True, enhancement_provider="anthropic",
        enhancement_anthropic_api_key="anthropic-key", enhancement_api_key="anthropic-key",
        enhancement_anthropic_model="claude-sonnet-5",
    )
    values.update(overrides)
    return WhisperstreamConfig(**values)


@pytest.fixture()
def legal(monkeypatch):
    monkeypatch.setattr("whisperstream.consent_disclosure.legal_resource_identity", lambda: LEGAL)


def test_notes_model_offers_the_recommended_model_without_a_key(store, loop):
    env = Env(store, loop, _connect_config())
    notes_model = env.service.notes_profiles()["notes_model"]
    assert notes_model["recommended"] == {"provider": "gemini", "model": "gemini-helium", "label": "Gemini 4 Helium"}
    assert [p["id"] for p in notes_model["providers"]] == ["anthropic"]
    assert notes_model["providers"][0]["current_model"] == "claude-sonnet-5"
    locked = Env(store, loop, _connect_config(lockdown_mode=True)).service.notes_profiles()["notes_model"]
    assert locked["recommended"] is None


def test_new_draft_clears_the_notes_warning_dismissal(store):
    mid = store.create_meeting(title="Sync")
    store.update_meeting(mid, notes_warning_dismissed=True)
    controller = FakeController(store, [])
    controller.apply_drafted_sections(
        mid, [], "meeting", overwrite_edited=True,
        drafted_with={"provider": "local", "model": "gemma4-e2b-instruct"},
    )
    assert "notes_warning_dismissed" not in store.get_meeting(mid)


# --------------------------------------------------------------------------- #
# Notes setting: mode, every Enhancement target, Start-meeting decline
# --------------------------------------------------------------------------- #


def _real_config(**overrides):
    """A real config with Enhancement on Gemini, connected, and the bundled profiles."""
    values = dict(
        enhancement_enabled=True, enhancement_provider="gemini",
        enhancement_gemini_api_key="gemini-key", enhancement_api_key="gemini-key",
    )
    values.update(overrides)
    return WhisperstreamConfig(**values)


def test_notes_off_has_no_route_and_refuses_manual_and_automatic_drafts(store, loop):
    config = _notes_model_config()
    config.meeting_notes_mode = "off"
    config.meeting_auto_draft_notes = True
    env = Env(store, loop, config)
    route = env.service.route()
    assert (route.kind, route.usable, route.reason) == ("off", False, "notes_off")
    meeting_id = _ready_meeting(store)
    with pytest.raises(NotesStartError) as exc:
        env.service.start(meeting_id)
    assert (exc.value.status, exc.value.body()) == (409, {"error": "notes_off"})
    env.service.auto_draft(meeting_id)
    assert not env.service.is_drafting(meeting_id) and env.cloud_calls == env.local_acquired == 0
    notes_model = env.service.notes_profiles()["notes_model"]
    assert notes_model["mode"] == "off"
    # The stored model is kept for when the person turns notes back on.
    assert (notes_model["provider"], notes_model["model"]) == ("openai", "gpt-notes")
    # Lockdown never turns drafting back on.
    config.lockdown_mode = True
    assert env.service.route().reason == "notes_off"


def test_same_as_enhancement_keeps_the_stored_notes_model(store, loop):
    config = _notes_model_config()
    config.meeting_notes_mode = "enhancement"
    env = Env(store, loop, config)
    route = env.service.route()
    assert (route.provider, route.model, route.source) == ("gemini", "gemini-test", "enhancement")
    notes_model = env.service.notes_profiles()["notes_model"]
    assert (notes_model["mode"], notes_model["provider"], notes_model["model"]) == ("enhancement", "openai", "gpt-notes")
    # The first option reports what choosing it would do, without changing anything.
    assert notes_model["options"]["model"] == {
        "kind": "cloud", "provider": "openai", "model": "gpt-notes", "usable": False,
        "endpoint": "https://api.openai.com/v1", "reason": "notes_model_unavailable"}
    assert notes_model["options"]["enhancement"]["provider"] == "gemini"
    assert config.meeting_notes_mode == "enhancement"


def test_following_a_fine_tuned_local_enhancement_cannot_draft(store, loop, monkeypatch):
    for local_model in ("stream-1-mini", "stream-1"):
        env = Env(store, loop, _local_config(local_model=local_model))
        route = env.service.route()
        assert (route.kind, route.model, route.usable, route.reason, route.source) == (
            "local", local_model, False, "enhancement_cannot_draft", "enhancement")
        meeting_id = _ready_meeting(store)
        with pytest.raises(NotesStartError) as exc:
            env.service.start(meeting_id)
        assert exc.value.code == "enhancement_cannot_draft"
        assert env.local_acquired == 0  # no Gemma borrow
        notes_model = env.service.notes_profiles()["notes_model"]
        assert notes_model["enhancement"] == {"kind": "local", "provider": "local", "model": local_model,
                                              "local_model": local_model, "fine_tuned": True}
        assert notes_model["options"]["enhancement"]["reason"] == "enhancement_cannot_draft"

    # Enhancement on the Customizable model drafts with it.
    gemma = Env(store, loop, _local_config())
    assert (gemma.service.route().usable, gemma.service.route().model) == (True, CUSTOMIZABLE_MODEL_ID)
    assert gemma.service.notes_profiles()["notes_model"]["enhancement"]["fine_tuned"] is False
    # Choosing Local for notes still drafts with Gemma while dictation stays on Stream-1 Mini.
    own = _local_config(local_model="stream-1-mini")
    own.meeting_notes_provider, own.meeting_notes_model, own.meeting_notes_mode = "local", "", "model"
    assert Env(store, loop, own).service.route().usable
    # Lockdown drafts with Gemma whatever Enhancement's local model is.
    locked = Env(store, loop, _local_config(local_model="stream-1-mini", lockdown=True))
    assert (locked.service.route().usable, locked.service.route().model) == (True, CUSTOMIZABLE_MODEL_ID)
    assert locked.service.notes_profiles()["notes_model"]["enhancement"]["fine_tuned"] is False


def test_ollama_notes_model_uses_its_own_endpoint_and_exact_consent(store, loop, data_dir):
    from whisperstream import byok_consent
    from whisperstream.meetings.notes_service import notes_route_config, notes_target

    config = _real_config(
        meeting_notes_mode="model", meeting_notes_provider="ollama", meeting_notes_model="qwen3",
        meeting_notes_endpoint="http://127.0.0.1:11500",
    )
    config.validate()
    env = Env(store, loop, config)
    provider, view, source = notes_route_config(config)
    assert (provider, source) == ("ollama", "notes")
    assert (view.enhancement_ollama_endpoint, view.enhancement_ollama_model) == ("http://127.0.0.1:11500", "qwen3")
    # Enhancement's saved Ollama endpoint and model are untouched.
    assert (config.enhancement_ollama_endpoint, config.enhancement_ollama_model) == ("http://localhost:11434", "llama3.2")
    target = notes_target(config)
    assert (target.provider, target.endpoint, target.model) == ("ollama", "http://127.0.0.1:11500", "qwen3")
    route = env.service.route()
    assert (route.kind, route.usable, route.reason) == ("cloud", False, "notes_model_unavailable")
    # Consent for Enhancement's Ollama endpoint does not cover the notes endpoint.
    byok_consent.record_consent("ollama", "body", target=consent_target(config, provider="ollama"), legal_identity=LEGAL)
    assert not env.service.route().usable
    byok_consent.record_consent("ollama", "body", target=target, legal_identity=LEGAL)
    route = env.service.route()
    assert route.usable and route.target == target  # no key needed for Ollama
    assert env.service.notes_profiles()["notes_model"]["endpoint"] == "http://127.0.0.1:11500"

    # Without its own endpoint, notes use Enhancement's saved one.
    config.meeting_notes_endpoint = ""
    assert notes_target(config).endpoint == "http://localhost:11434"


def test_custom_notes_model_shares_the_custom_key_slot(store, loop, data_dir):
    from whisperstream import byok_consent
    from whisperstream.meetings.notes_service import notes_route_config, notes_target

    config = _real_config(
        enhancement_custom_base_url="https://enh.example.com/v1", enhancement_custom_model="enh-model",
        meeting_notes_mode="model", meeting_notes_provider="custom", meeting_notes_model="notes-model",
    )
    env = Env(store, loop, config)
    target = notes_target(config)
    assert (target.endpoint, target.model) == ("https://enh.example.com/v1", "notes-model")
    byok_consent.record_consent("custom", "body", target=target, legal_identity=LEGAL)
    assert env.service.route().reason == "notes_model_unavailable"  # no custom key yet
    config.enhancement_custom_api_key = "custom-key"
    assert env.service.route().usable
    _, view, _ = notes_route_config(config)
    assert view.active_api_key() == "custom-key" and view.enhancement_custom_model == "notes-model"
    # Its own base URL is a different target needing its own consent.
    config.meeting_notes_endpoint = "https://notes.example.com/v1"
    assert notes_target(config).endpoint == "https://notes.example.com/v1"
    assert env.service.route().reason == "notes_model_unavailable"
    assert config.enhancement_custom_model == "enh-model"


def test_notes_model_reports_the_meeting_notes_notice_for_start(store, loop, data_dir, legal):
    from whisperstream import byok_consent
    from whisperstream.consent_disclosure import meeting_notes_disclosure_lines

    config = _notes_model_config(provider="", model="")
    target = consent_target(config)
    env = Env(store, loop, config)
    # Unusable routes ask nothing at Start; draft time reports them.
    assert env.service.notes_profiles()["notes_model"]["meeting_consent"] is None
    byok_consent.record_consent("gemini", "body", target=target, legal_identity=LEGAL)
    consent = env.service.notes_profiles()["notes_model"]["meeting_consent"]
    assert consent == {"provider": "gemini", "model": "gemini-test", "endpoint": target.endpoint,
                       "lines": meeting_notes_disclosure_lines(target)}
    env.service.record_consent("gemini", "gemini-test")
    assert env.service.notes_profiles()["notes_model"]["meeting_consent"] is None
    # Local notes never ask.
    assert Env(store, loop, _local_config()).service.notes_profiles()["notes_model"]["meeting_consent"] is None


def test_meeting_notes_notice_v2_names_provider_terms_and_accepts_v1_records(data_dir):
    from whisperstream import byok_consent
    from whisperstream.consent_disclosure import MEETING_NOTES_DISCLOSURE_VERSION, meeting_notes_disclosure_lines

    target = consent_target(_cloud_config())
    lines = meeting_notes_disclosure_lines(target)
    comfortable = lines.index("Make sure everyone in the meeting is comfortable with this.")
    assert lines[comfortable + 1] == (
        "The provider's own terms apply to meetings too, as the connection's privacy notice explains. "
        "If those terms let the provider use what you send or have people review it, "
        "don't send personal, sensitive or confidential meetings."
    )
    assert MEETING_NOTES_DISCLOSURE_VERSION == "meeting-notes-v3"
    record = byok_consent.record_meeting_notes_consent(target, legal_identity=LEGAL)
    assert record["disclosure_version"] == "meeting-notes-v3"
    # v1 and v2 records (accepted before later wording) still admit drafting.
    records = byok_consent.list_records()
    for old in ("meeting-notes-v1", "meeting-notes-v2"):
        records[-1]["disclosure_version"] = old
        byok_consent._write_raw(records)
        assert byok_consent.has_meeting_notes_consent(target)
    records[-1]["disclosure_version"] = "meeting-notes-v0"
    byok_consent._write_raw(records)
    assert not byok_consent.has_meeting_notes_consent(target)


def test_declining_at_start_skips_only_the_automatic_cloud_draft(store, loop, data_dir, legal):
    from whisperstream import byok_consent

    config = _notes_model_config(provider="", model="")
    target = consent_target(config)
    byok_consent.record_consent("gemini", "body", target=target, legal_identity=LEGAL)
    byok_consent.record_meeting_notes_consent(target, legal_identity=LEGAL)
    env = Env(store, loop, config)
    declined = _ready_meeting(store)
    env.service.decline_auto_cloud(declined)
    assert store.get_meeting(declined)["auto_cloud_notes_declined"] is True
    env.service.auto_draft(declined)
    assert not env.service.is_drafting(declined) and env.cloud_calls == 0
    # The stored mark survives a restart (a new service over the same store).
    assert Env(store, loop, config).service._auto_cloud_declined(declined)
    # Another meeting drafts automatically.
    other = _ready_meeting(store)
    env.service.auto_draft(other)
    env.wait(other)
    assert store.get_meeting(other)["sections"] and "auto_cloud_notes_declined" not in store.get_meeting(other)
    # Draft notes on the declined meeting still runs through the consent check.
    env.service.start(declined)
    env.wait(declined)
    assert store.get_meeting(declined)["sections"]


def test_declining_at_start_leaves_local_automatic_drafts(store, loop, monkeypatch):
    async def fake_complete(self, system, user, *, max_tokens, schema=None, hint=None):
        return answer_for(system)

    monkeypatch.setattr(nd.LocalLlamaTransport, "complete", fake_complete)
    env = Env(store, loop, _local_config())
    meeting_id = _ready_meeting(store)
    env.service.decline_auto_cloud(meeting_id)
    env.service.auto_draft(meeting_id)
    env.wait(meeting_id)
    assert env.local_acquired == 1
