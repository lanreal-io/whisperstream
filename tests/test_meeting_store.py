"""Tests for encrypted meeting storage inside TranscriptStore.

Meetings share the transcript store's SQLite connection, lock and data key.
Every test uses a temporary ``WHISPERSTREAM_DATA_DIR`` so nothing touches the
real app data directory. Assertions on ciphertext-at-rest read the raw SQLite
bytes and check that no readable content leaks.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPERSTREAM_DATA_DIR", str(tmp_path))
    from whisperstream.transcript_store import TranscriptStore

    s = TranscriptStore()
    yield s
    s.close()


def _turn(speaker: str, start: float, text: str) -> dict:
    return {
        "speaker_id": speaker,
        "start": start,
        "end": start + 1.0,
        "words": [{"text": text, "start": start, "end": start + 0.5, "channel": "mic"}],
    }


def _speakers() -> list[dict]:
    return [
        {"id": "s1", "display_name": "Speaker 1", "provisional": True},
        {"id": "s2", "display_name": "Speaker 2", "provisional": True},
    ]


def _db_bytes(tmp_path: Path) -> bytes:
    data = b""
    for name in ("transcripts.db", "transcripts.db-wal"):
        p = tmp_path / name
        if p.exists():
            data += p.read_bytes()
    return data


# --------------------------------------------------------------------------- #
# Schema
# --------------------------------------------------------------------------- #


def test_schema_version_and_meetings_table(store, tmp_path):
    from whisperstream.transcript_store import MEETINGS_SCHEMA_VERSION

    with sqlite3.connect(tmp_path / "transcripts.db") as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        columns = {r[1] for r in conn.execute("PRAGMA table_info(meetings)")}
    assert version == MEETINGS_SCHEMA_VERSION >= 1
    readable = {"id", "created_at", "ended_at", "duration_ms", "state", "audio_path", "payload_version"}
    assert readable <= columns
    # No plaintext content columns.
    assert not {"title", "notes", "speakers", "turns"} & columns


# --------------------------------------------------------------------------- #
# Create / get / update / append
# --------------------------------------------------------------------------- #


def test_create_get_round_trip(store):
    mid = store.create_meeting(title="Weekly sync", created_at=1_000)
    m = store.get_meeting(mid)
    assert m["id"] == mid
    assert m["created_at"] == 1_000
    assert m["state"] == "recording"
    assert m["title"] == "Weekly sync"
    assert m["speakers"] == []
    assert m["turns"] == []
    assert m["notes"] == ""
    assert m["sections"] == []
    assert m["profile_id"] is None
    assert m["ended_at"] is None
    assert m["has_audio"] is False
    assert m["payload_version"] == 1


def test_get_unknown_meeting_returns_none(store):
    assert store.get_meeting("0" * 32) is None


def test_content_is_ciphertext_at_rest(store, tmp_path):
    mid = store.create_meeting(title="Zanzibar merger plan")
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "quixotic")])
    store.update_meeting(
        mid,
        speakers=[{"id": "s1", "display_name": "Bartholomew", "provisional": False}],
        notes="pineapple strategy",
        sections=[{"id": "summary", "title": "Summary", "body": "xylophone", "edited": False}],
        profile_id="meeting",
    )
    raw = _db_bytes(tmp_path)
    for secret in (b"Zanzibar", b"quixotic", b"Bartholomew", b"pineapple", b"xylophone"):
        assert secret not in raw


def test_incremental_append_preserves_order(store):
    mid = store.create_meeting()
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "one"), _turn("s2", 1.0, "two")])
    store.append_meeting_turns(mid, [_turn("s1", 2.0, "three")])
    turns = store.get_meeting(mid)["turns"]
    assert [t["words"][0]["text"] for t in turns] == ["one", "two", "three"]


def test_update_replaces_turns_and_drops_batches(store):
    mid = store.create_meeting()
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "live")])
    store.update_meeting(mid, turns=[_turn("s2", 0.0, "final")], state="ready")
    m = store.get_meeting(mid)
    assert [t["words"][0]["text"] for t in m["turns"]] == ["final"]
    assert m["state"] == "ready"
    # Appends after a replacement land after the replaced turns.
    store.append_meeting_turns(mid, [_turn("s2", 5.0, "later")])
    assert [t["words"][0]["text"] for t in store.get_meeting(mid)["turns"]] == ["final", "later"]


def test_update_merges_fields_and_readable_columns(store):
    mid = store.create_meeting(title="Draft", created_at=1_000)
    store.update_meeting(mid, speakers=_speakers(), notes="my notes")
    store.update_meeting(
        mid,
        title="Final",
        state="processing",
        ended_at=5_000,
        duration_ms=4_000,
        audio_path=f"meetings/{mid}/audio",
        sections=[{"id": "decisions", "title": "Decisions", "body": "Ship it", "edited": True}],
        profile_id="meeting",
    )
    m = store.get_meeting(mid)
    assert m["title"] == "Final"
    assert m["notes"] == "my notes"
    assert m["speakers"] == _speakers()
    assert m["sections"][0]["edited"] is True
    assert m["profile_id"] == "meeting"
    assert (m["state"], m["ended_at"], m["duration_ms"]) == ("processing", 5_000, 4_000)
    assert m["has_audio"] is True
    assert m["audio_path"] == f"meetings/{mid}/audio"


def test_drafted_with_is_optional_and_round_trips(store):
    mid = store.create_meeting(title="Sync")
    assert "drafted_with" not in store.get_meeting(mid)  # earlier drafts keep their payload
    store.update_meeting(mid, drafted_with={"provider": "gemini", "model": "gemini-3.8-flash"})
    store.update_meeting(mid, title="Renamed")
    assert store.get_meeting(mid)["drafted_with"] == {"provider": "gemini", "model": "gemini-3.8-flash"}
    store.update_meeting(mid, drafted_with=None)
    assert store.get_meeting(mid).get("drafted_with") is None
    for bad in ({"provider": "gemini"}, {"provider": "gemini", "model": 5}, "gemini",
                {"provider": "gemini", "model": "m", "extra": "x"}):
        with pytest.raises(ValueError):
            store.update_meeting(mid, drafted_with=bad)


def test_notes_warning_dismissed_is_optional_and_only_true_is_stored(store):
    mid = store.create_meeting(title="Sync")
    assert "notes_warning_dismissed" not in store.get_meeting(mid)
    store.update_meeting(mid, notes_warning_dismissed=True)
    store.update_meeting(mid, title="Renamed")
    assert store.get_meeting(mid)["notes_warning_dismissed"] is True
    store.update_meeting(mid, notes_warning_dismissed=False)
    assert "notes_warning_dismissed" not in store.get_meeting(mid)
    store.update_meeting(mid, notes_warning_dismissed=True)
    store.update_meeting(mid, notes_warning_dismissed=None)
    assert "notes_warning_dismissed" not in store.get_meeting(mid)
    for bad in ("yes", 1, {"x": 1}):
        with pytest.raises(ValueError):
            store.update_meeting(mid, notes_warning_dismissed=bad)


def test_update_uses_fresh_nonce_each_write(store, tmp_path):
    mid = store.create_meeting(title="Same")

    def nonces():
        with sqlite3.connect(tmp_path / "transcripts.db") as conn:
            return conn.execute(
                "SELECT meta_nonce, search_nonce FROM meetings WHERE id = ?", (mid,)
            ).fetchone()

    first = nonces()
    store.update_meeting(mid, title="Same")
    second = nonces()
    assert first[0] != second[0]
    assert first[1] != second[1]


def test_invalid_inputs_are_rejected(store):
    from whisperstream.transcript_store import MeetingNotFoundError

    mid = store.create_meeting()
    with pytest.raises(ValueError):
        store.update_meeting(mid, state="bogus")
    with pytest.raises(ValueError):
        store.update_meeting(mid, title=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.update_meeting(mid, audio_path="elsewhere/other.wav")
    with pytest.raises(ValueError):
        store.update_meeting(mid, audio_path=f"meetings/{mid}/../escape")
    with pytest.raises(MeetingNotFoundError):
        store.update_meeting("f" * 32, title="x")
    with pytest.raises(MeetingNotFoundError):
        store.append_meeting_turns("f" * 32, [_turn("s1", 0.0, "x")])
    with pytest.raises(ValueError):
        store.meeting_dir("../escape")


def test_meeting_dir_lives_under_meetings(store, tmp_path):
    mid = store.create_meeting()
    assert store.meeting_dir(mid) == tmp_path / "meetings" / mid


# --------------------------------------------------------------------------- #
# Locked / unavailable
# --------------------------------------------------------------------------- #


def test_locked_store_raises_typed_errors(store):
    from whisperstream.transcript_store import MeetingStoreUnavailableError

    mid = store.create_meeting(title="x")
    store.clear_data_key()
    with pytest.raises(MeetingStoreUnavailableError):
        store.create_meeting()
    with pytest.raises(MeetingStoreUnavailableError):
        store.append_meeting_turns(mid, [_turn("s1", 0.0, "x")])
    with pytest.raises(MeetingStoreUnavailableError):
        store.update_meeting(mid, title="y")
    with pytest.raises(MeetingStoreUnavailableError):
        store.get_meeting(mid)
    with pytest.raises(MeetingStoreUnavailableError):
        store.list_meetings()


def test_tampered_meeting_raises_integrity_error(store, tmp_path):
    from whisperstream.transcript_store import TranscriptIntegrityError

    mid = store.create_meeting(title="x")
    store._conn.execute(
        "UPDATE meetings SET meta_ciphertext = ? WHERE id = ?", (b"garbage-bytes-x", mid)
    )
    store._conn.commit()
    store._invalidate_integrity_cache_locked()
    with pytest.raises(TranscriptIntegrityError):
        store.get_meeting(mid)
    with pytest.raises(TranscriptIntegrityError):
        store.update_meeting(mid, title="y")
    assert store.probe_content_integrity() is False


def test_probe_content_integrity_covers_turn_batches(store):
    mid = store.create_meeting()
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "x")])
    assert store.probe_content_integrity() is True
    store._conn.execute("UPDATE meeting_turn_batches SET ciphertext = ?", (b"garbage-bytes-y",))
    store._conn.commit()
    store._invalidate_integrity_cache_locked()
    assert store.probe_content_integrity() is False


# --------------------------------------------------------------------------- #
# List and search
# --------------------------------------------------------------------------- #


def test_list_newest_first_with_cursor(store):
    ids = [store.create_meeting(title=f"m{i}", created_at=1_000 + i) for i in range(5)]
    page = store.list_meetings(limit=2)
    assert [i["id"] for i in page["items"]] == [ids[4], ids[3]]
    assert page["next_cursor"] == 1_003
    page2 = store.list_meetings(before=page["next_cursor"], limit=2)
    assert [i["id"] for i in page2["items"]] == [ids[2], ids[1]]
    page3 = store.list_meetings(before=page2["next_cursor"], limit=2)
    assert [i["id"] for i in page3["items"]] == [ids[0]]
    assert page3["next_cursor"] is None


def test_list_items_omit_turns(store):
    mid = store.create_meeting(title="t")
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "x")])
    store.update_meeting(mid, speakers=_speakers())
    item = store.list_meetings()["items"][0]
    assert item["title"] == "t"
    assert item["speakers"] == _speakers()
    assert "turns" not in item


def test_search_matches_titles_and_notes_only(store):
    a = store.create_meeting(title="Budget review", created_at=1)
    b = store.create_meeting(title="Standup", created_at=2)
    store.update_meeting(b, notes="Discuss the BUDGET forecast")
    c = store.create_meeting(title="Design", created_at=3)
    store.update_meeting(
        c, sections=[{"id": "summary", "title": "Summary", "body": "budget approved", "edited": False}]
    )
    d = store.create_meeting(title="Other", created_at=4)
    store.append_meeting_turns(d, [_turn("s1", 0.0, "budget")])  # transcript only
    found = [i["id"] for i in store.list_meetings(q="budget")["items"]]
    assert found == [c, b, a]


def test_search_paginates_in_batches(store):
    ids = []
    for i in range(7):
        ids.append(store.create_meeting(title=f"match {i}" if i % 2 == 0 else "nope", created_at=10 + i))
    page = store.list_meetings(q="match", limit=2)
    assert [i["id"] for i in page["items"]] == [ids[6], ids[4]]
    assert page["next_cursor"] == 14
    page2 = store.list_meetings(q="match", limit=2, before=page["next_cursor"])
    assert [i["id"] for i in page2["items"]] == [ids[2], ids[0]]


# --------------------------------------------------------------------------- #
# Delete, clear, retention, orphans
# --------------------------------------------------------------------------- #


def _make_audio(store, mid: str) -> Path:
    d = store.meeting_dir(mid)
    d.mkdir(parents=True, exist_ok=True)
    f = d / "segment-0000.bin"
    f.write_bytes(b"ciphertext")
    store.update_meeting(mid, audio_path=f"meetings/{mid}")
    return d


def test_delete_meeting_removes_row_batches_and_dir(store):
    mid = store.create_meeting()
    store.append_meeting_turns(mid, [_turn("s1", 0.0, "x")])
    d = _make_audio(store, mid)
    assert store.delete_meeting(mid) is True
    assert store.get_meeting(mid) is None
    assert not d.exists()
    assert store._conn.execute("SELECT COUNT(*) FROM meeting_turn_batches").fetchone()[0] == 0
    assert store.delete_meeting(mid) is False


def test_dictation_clear_leaves_meetings(store):
    store.save(raw_text="hi", enhanced_text=None, duration_ms=1, model="m", source="mic")
    mid = store.create_meeting()
    assert store.clear() == 1
    assert store.get_meeting(mid) is not None


def test_clear_meetings_removes_rows_and_dirs(store, tmp_path):
    mid = store.create_meeting()
    d = _make_audio(store, mid)
    assert store.clear_meetings() == 1
    assert store.list_meetings()["items"] == []
    assert not d.exists()


def test_purge_older_than_never_deletes_meetings(store):
    now = int(time.time() * 1000)
    old = store.create_meeting(created_at=now - 10 * 86_400_000)
    store.update_meeting(old, state="ready")
    old_dir = _make_audio(store, old)
    store.save(
        raw_text="old", enhanced_text=None, duration_ms=1, model="m", source="mic",
        created_at=now - 10 * 86_400_000,
    )
    purged = store.purge_older_than(now - 7 * 86_400_000)
    assert purged == 1  # the dictation only
    assert store.get_meeting(old) is not None
    assert old_dir.exists()


def test_run_retention_sweep_keeps_meetings(store):
    from whisperstream.transcript_store import run_retention_sweep

    now = int(time.time() * 1000)
    old = store.create_meeting(created_at=now - 10 * 86_400_000)
    store.update_meeting(old, state="ready")
    _make_audio(store, old)
    cfg = SimpleNamespace(transcript_retention_days=7)
    assert run_retention_sweep(cfg, store) == 0
    meeting = store.get_meeting(old)
    assert meeting is not None and meeting["has_audio"] is True


def _aged_meeting(store, *, days: int, state: str = "ready", audio: bool = True) -> str:
    now = int(time.time() * 1000)
    mid = store.create_meeting(created_at=now - days * 86_400_000)
    store.update_meeting(mid, state=state, ended_at=now - days * 86_400_000)
    if audio:
        _make_audio(store, mid)
    return mid


def test_purge_meeting_audio_older_than_keeps_text(store):
    now = int(time.time() * 1000)
    old = _aged_meeting(store, days=40)
    recent = _aged_meeting(store, days=5)
    failed = _aged_meeting(store, days=40, state="failed")
    active = _aged_meeting(store, days=40, state="processing")
    no_audio = _aged_meeting(store, days=40, audio=False)
    assert store.purge_meeting_audio_older_than(now - 30 * 86_400_000) == 1
    assert store.get_meeting(old)["has_audio"] is False
    assert not store.meeting_dir(old).exists()
    for mid in (recent, failed, active):
        assert store.get_meeting(mid)["has_audio"] is True
    assert store.get_meeting(no_audio) is not None


def test_purge_meeting_audio_uses_ended_at(store):
    now = int(time.time() * 1000)
    mid = store.create_meeting(created_at=now - 40 * 86_400_000)
    store.update_meeting(mid, state="ready", ended_at=now - 5 * 86_400_000)
    _make_audio(store, mid)
    assert store.purge_meeting_audio_older_than(now - 30 * 86_400_000) == 0


def test_run_retention_sweep_applies_meeting_audio_window(store):
    from whisperstream.transcript_store import run_retention_sweep

    old = _aged_meeting(store, days=40)
    cfg = SimpleNamespace(
        transcript_retention_days=0, meeting_keep_audio=True, meeting_audio_retention_days=30,
    )
    run_retention_sweep(cfg, store)
    assert store.get_meeting(old)["has_audio"] is False
    forever = _aged_meeting(store, days=400)
    run_retention_sweep(SimpleNamespace(transcript_retention_days=0, meeting_audio_retention_days=0), store)
    assert store.get_meeting(forever)["has_audio"] is True


def test_meeting_audio_usage_and_delete_all(store):
    a = _aged_meeting(store, days=1)
    b = _aged_meeting(store, days=2)
    busy = _aged_meeting(store, days=1, state="recording")
    _aged_meeting(store, days=1, audio=False)
    usage = store.meeting_audio_usage()
    assert usage == {"bytes": 3 * len(b"ciphertext"), "meetings": 3}
    assert store.delete_all_meeting_audio() == 2
    assert store.get_meeting(a)["has_audio"] is False
    assert store.get_meeting(b)["has_audio"] is False
    assert store.get_meeting(busy)["has_audio"] is True
    assert store.meeting_audio_usage() == {"bytes": len(b"ciphertext"), "meetings": 1}


def test_sweep_orphans_removes_unreferenced_meeting_dirs(store, tmp_path):
    keep = store.create_meeting()
    keep_dir = _make_audio(store, keep)
    orphan = tmp_path / "meetings" / ("a" * 32)
    orphan.mkdir(parents=True)
    (orphan / "segment-0000.bin").write_bytes(b"x")
    stray = tmp_path / "meetings" / "stray.tmp"
    stray.write_bytes(b"x")
    removed = store.sweep_orphans()
    assert removed == 2
    assert keep_dir.exists()
    assert not orphan.exists()
    assert not stray.exists()


def test_sweep_orphans_without_meetings_dir(store):
    assert store.sweep_orphans() == 0


# --------------------------------------------------------------------------- #
# Key operations
# --------------------------------------------------------------------------- #


def test_key_identity_counts_meetings(store):
    mid = store.create_meeting()
    live = store.data_key_for_recovery()
    assert store.key_identity(live) == (1, 1)
    assert store.key_identity(os.urandom(32)) == (0, 1)
    assert store.key_opens_history(live) is True
    assert store.key_opens_history(os.urandom(32)) is False
    store.save(raw_text="hi", enhanced_text=None, duration_ms=1, model="m", source="mic")
    assert store.key_identity(live) == (2, 2)
    assert mid


def test_has_records_counts_meetings(store):
    assert store.has_records() is False
    store.create_meeting()
    assert store.has_records() is True


def test_encrypted_history_exists_without_key_sees_meetings(store, tmp_path):
    from whisperstream.transcript_store import _encrypted_history_exists_without_key

    db = tmp_path / "transcripts.db"
    assert _encrypted_history_exists_without_key(db) is False
    store.create_meeting()
    assert _encrypted_history_exists_without_key(db) is True


def test_wipe_and_rekey_removes_meetings(store, tmp_path):
    mid = store.create_meeting(title="x")
    d = _make_audio(store, mid)
    from whisperstream.transcript_crypto import delete_data_key

    old_key = store.data_key_for_recovery()
    assert store.wipe_and_rekey(
        lambda: delete_data_key(tmp_path / "transcript.key", store=None)
    ) is True
    assert store.data_key_for_recovery() != old_key
    assert store.list_meetings()["items"] == []
    assert not d.exists()
    assert store._conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0] == 0
