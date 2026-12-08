"""TranscriptStore — encrypted-at-rest history of dictations.

A SQLite index (``transcripts.db``) plus a ``recordings/`` directory under the
app data dir (``get_app_dir()``, honoring ``WHISPERSTREAM_DATA_DIR``). Transcript
text, enhancement provenance, waveform peaks, and audio bytes are encrypted
with AES-256-GCM via ``transcript_crypto`` (the data key is sealed at rest by
the selected platform secret provider). Metadata (timestamp, duration, model, and source)
stays plaintext so sort and pagination do not require decryption. Waveform
peaks and enhancement provenance each use a separate nonce/ciphertext pair so
the UI can decrypt them only while transcript content is available.

Threading: the SQLite connection is opened with ``check_same_thread=False`` and
one re-entrant lock serializes every connection operation, in-memory key
transition, and audio-file publication/removal lifecycle.

When the data key cannot be loaded (provider/account failure or a corrupt key
reference), ``decryptable`` is ``False``: ``save`` is a
no-op (returns ``None``) and ``list``/``get`` return the not-decryptable signal
instead of crashing, so the UI can surface a "can't open on this account"
banner.

# ============================================================================
# TRANSCRIPT DATA — DO NOT LOG
# MAKE SURE you do not log transcript data anywhere. If you add a new function
# that receives, returns, or passes transcript text, COPY this banner to it.
# Use `log_transcription_event()` from whisperstream.logger for metadata only
# (char count, word count, duration, stage name). Never pass `text`,
# `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
# Also never log key material (the data key or any nonce/ciphertext bytes).
# ============================================================================
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
from contextlib import closing
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .config_manager import get_app_dir
from .protected_secret_contract import ProtectedSecretStore
from .transcript_crypto import (
    DataKeyFailure,
    decrypt,
    decrypt_text,
    encrypt,
    encrypt_text,
    load_data_key,
    load_or_create_data_key_with_failure,
)

_log = logging.getLogger(__name__)

# How many characters of decrypted text feed the 2-line card snippet.
_SNIPPET_CHARS = 280

# Milliseconds in one day (retention windows are configured in days).
_DAY_MS = 86_400_000

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    created_at INTEGER,
    duration_ms INTEGER,
    model TEXT,
    raw_text BLOB,
    raw_nonce BLOB,
    enhanced_text BLOB,
    enhanced_nonce BLOB,
    audio_path TEXT,
    audio_nonce BLOB,
    peaks TEXT,
    peaks_ciphertext BLOB,
    peaks_nonce BLOB,
    enhancement_provenance BLOB,
    enhancement_provenance_nonce BLOB,
    source TEXT
)
"""

_CREATE_INDEX = "CREATE INDEX IF NOT EXISTS idx_recordings_created_at ON recordings(created_at)"

# ── meetings ──────────────────────────────────────────────────────────────── #
# Meetings share this store's connection, lock and data key. Only lifecycle
# metadata is readable; title, speakers, notes, drafted sections, profile id
# (``meta``), timed turns (``turns`` plus append-only ``meeting_turn_batches``)
# and the title/notes search text each use their own nonce/ciphertext pair.
# ``PRAGMA user_version`` records the store schema that added them.
MEETINGS_SCHEMA_VERSION = 1
MEETING_PAYLOAD_VERSION = 1
MEETING_STATES = frozenset({"recording", "processing", "ready", "failed", "recovering"})
# Active meetings are never age-purged; their capture or processing owns them.
_MEETING_ACTIVE_STATES = ("recording", "processing", "recovering")
_MEETINGS_DIR = "meetings"

_CREATE_MEETINGS_TABLE = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL,
    ended_at INTEGER,
    duration_ms INTEGER,
    state TEXT NOT NULL,
    audio_path TEXT,
    payload_version INTEGER NOT NULL,
    meta_ciphertext BLOB NOT NULL,
    meta_nonce BLOB NOT NULL,
    turns_ciphertext BLOB NOT NULL,
    turns_nonce BLOB NOT NULL,
    search_ciphertext BLOB NOT NULL,
    search_nonce BLOB NOT NULL
)
"""

_CREATE_MEETINGS_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_meetings_created_at ON meetings(created_at)"
)

_CREATE_MEETING_BATCHES_TABLE = """
CREATE TABLE IF NOT EXISTS meeting_turn_batches (
    meeting_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ciphertext BLOB NOT NULL,
    nonce BLOB NOT NULL,
    PRIMARY KEY (meeting_id, seq)
)
"""

_MEETING_META_FIELDS = ("title", "speakers", "notes", "sections", "profile_id")
# Optional meta: {"provider", "model"} of the route that drafted the notes.
# Written only once a draft records it, so meetings drafted earlier keep the
# exact payload they had.
# ``notes_warning_dismissed`` is True once the person hid the Gemma notes
# warning for this meeting; a new draft clears it (stored only when True).
# ``auto_cloud_notes_declined`` is True when the person declined the
# meeting-notes notice at Start: no automatic cloud draft for this meeting.
_MEETING_OPTIONAL_META_FIELDS = ("drafted_with", "notes_warning_dismissed", "auto_cloud_notes_declined")
_DRAFTED_WITH_MAX_CHARS = 128
_UNSET: Any = object()
_MEETING_ID_RE = re.compile(r"[0-9a-f]{32}")
_MEETING_BLOB_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_MEETING_BLOB_NONCE_BYTES = 12
# Content-free, typed reason for a ``failed`` meeting (readable column).
_MEETING_FAILURE_REASON_RE = re.compile(r"[a-z][a-z_]{0,63}")
_MEETING_COLUMNS = (
    "id, created_at, ended_at, duration_ms, state, failure_reason, audio_path, payload_version, "
    "meta_ciphertext, meta_nonce, turns_ciphertext, turns_nonce"
)


class MeetingStoreUnavailableError(RuntimeError):
    """The data key is unavailable (Lockdown locked, account key failure).

    Meeting content is never silently dropped: callers must surface this state
    and retry after unlock. Carries no content.
    """


class MeetingNotFoundError(LookupError):
    """The requested meeting id has no row. Carries no content."""


_PEAKS_CIPHERTEXT_COLUMN = "peaks_ciphertext"
_PEAKS_NONCE_COLUMN = "peaks_nonce"
_PROVENANCE_CIPHERTEXT_COLUMN = "enhancement_provenance"
_PROVENANCE_NONCE_COLUMN = "enhancement_provenance_nonce"
_PROVENANCE_VERSION = 1
_PROVENANCE_OUTCOMES = frozenset({"success", "timeout", "error"})
_MAX_PROFILE_ID_CHARS = 128
_MAX_PROFILE_NAME_CHARS = 256


class TranscriptIntegrityError(RuntimeError):
    """A requested encrypted history record failed authentication.

    The exception deliberately carries no record content, path, ciphertext, or
    key material. HTTP owners use only its type to return the typed
    ``not-decryptable`` state instead of misreporting a missing record.
    """


def history_write_available(store: Any | None) -> bool:
    """Authorize an encrypted history write only for a healthy existing store.

    History-disabled and no-store callers keep their established no-op behavior;
    this gate is for callers that have already decided to persist content. The
    cached corpus probe makes repeated writes cheap while still failing closed
    after any requested-read authentication failure or store mutation.
    """

    if store is None or not bool(getattr(store, "decryptable", False)):
        return False
    try:
        probe = getattr(store, "probe_content_integrity", None)
        return not callable(probe) or bool(probe())
    except Exception:
        return False


def _encrypted_history_exists_without_key(db_path: Path) -> bool:
    """Fail closed only when a keyless database already contains history.

    An unavailable provider can leave behind a newly initialized empty DB.  A
    later restart may safely create its first key for that empty store.  If any
    row already exists, however, minting a replacement key would turn a missing
    protected reference into misleading, undecryptable records.
    """

    if not db_path.exists():
        return False
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            for table_name in ("recordings", "meetings"):
                table = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,),
                ).fetchone()
                if table is None:
                    continue
                row = connection.execute(
                    f"SELECT 1 FROM {table_name} LIMIT 1"
                ).fetchone()
                if row is not None:
                    return True
            return False
    except sqlite3.Error:
        # A malformed or inaccessible existing index is not a fresh-store
        # signal. Keep key creation closed and let store initialization surface
        # the storage failure through its existing path.
        return True


class TranscriptStore:
    """Thread-safe, file-backed, encrypted store of dictation history."""

    def __init__(
        self,
        *,
        protected_secret_store: ProtectedSecretStore | None = None,
    ) -> None:
        app_dir = get_app_dir()
        self._db_path = app_dir / "transcripts.db"
        self._recordings_dir = app_dir / "recordings"
        self._meetings_dir = app_dir / _MEETINGS_DIR
        self._data_key_path = app_dir / "transcript.key"
        self._protected_secret_store = protected_secret_store
        # One re-entrant lock owns the connection, the in-memory key lifetime,
        # and file-write -> row-commit publication. This prevents Lockdown from
        # clearing the key mid-encryption and prevents an orphan sweep from
        # observing a final audio filename before its row commits.
        self._lock = threading.RLock()
        # The platform availability adapter authenticates the whole persisted
        # corpus once per store revision. Repeated list refreshes reuse that
        # content-free result, while requested-page/detail/audio reads still
        # authenticate their exact ciphertext and raise a typed failure.
        self._integrity_revision = 0
        self._integrity_cache_revision = -1
        self._integrity_cache_result = False

        # Key sourcing depends on whether lockdown is active (F2):
        #   * NON-LOCKDOWN (no envelope): load (or create on first use) the
        #     DPAPI-sealed transcript.key exactly as before — path UNCHANGED.
        #   * LOCKDOWN (envelope present): the data key exists ONLY in memory
        #     after a successful unlock. Do NOT load or create a DPAPI-only key
        #     here — that would restore a key DPAPI alone can unwrap (the F2
        #     hole) and, since enable deletes transcript.key, would also mint a
        #     brand-new key that mismatches the envelope. Start with NO key
        #     (LOCKED); the unlock flow hands the key in via set_data_key() and
        #     lock/idle clears it via clear_data_key().
        # Local import avoids any module-load ordering coupling with the keystore.
        from . import lockdown_keystore

        self._lockdown = lockdown_keystore.is_lockdown_enabled(app_dir)
        # Why a non-Lockdown key is unavailable. MISSING means only a recovery
        # envelope or Start fresh can bring history back; saving stays paused.
        self.key_failure: DataKeyFailure | None = None
        if self._lockdown:
            self._data_key = None
        else:
            if (
                not self._data_key_path.exists()
                and _encrypted_history_exists_without_key(self._db_path)
            ):
                self._data_key = None
                self.key_failure = DataKeyFailure.MISSING
            else:
                self._data_key, self.key_failure = load_or_create_data_key_with_failure(
                    self._data_key_path,
                    store=self._protected_secret_store,
                )
        self.decryptable = self._data_key is not None

        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # WAL allows concurrent readers while a writer holds the lock.
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(_CREATE_TABLE)
        self._conn.execute(_CREATE_INDEX)
        self._ensure_encrypted_peaks_schema()
        self._ensure_encrypted_provenance_schema()
        self._ensure_meetings_schema()
        self._conn.commit()
        migration_result = self.migrate_legacy_peaks()
        if self._data_key is not None and migration_result is None:
            # Outside Lockdown there is no later unlock seam to retry through.
            # Fail history initialization closed instead of keeping legacy
            # fingerprinting metadata plaintext and readable indefinitely.
            self.close()
            raise RuntimeError("transcript peaks migration unavailable")

    # ── lockdown key lifecycle (F2) ───────────────────────────────────────── #
    # Under lockdown the data key lives ONLY in memory. The server hands it in
    # on a successful unlock and clears it on lock/idle; on disable it re-points
    # at the re-sealed DPAPI key. NEVER log the data key in any of these.

    def set_data_key(self, data_key: bytes) -> bool:
        """Install the in-memory data key from a successful lockdown unlock.

        Transitions the store to decryptable. DO NOT LOG ``data_key``.
        """
        # DO NOT LOG: data_key is key material.
        with self._lock:
            self._invalidate_integrity_cache_locked()
            self._data_key = data_key
            self.decryptable = data_key is not None
            self.key_failure = None
            # A store constructed while Lockdown is locked can add the schema
            # columns but cannot encrypt legacy plaintext peaks. Retry that
            # transactional migration every time an unlock supplies the key.
            migration_result = self._migrate_legacy_peaks_locked()
            if migration_result is None:
                self._data_key = None
                self.decryptable = False
                return False
            return True

    def clear_data_key(self) -> None:
        """Drop the in-memory data key on lock / idle / shutdown (lockdown).

        After this, reads decrypt nothing and ``save`` no-ops until the next
        unlock re-installs the key. DO NOT LOG key material.
        """
        # DO NOT LOG: _data_key is key material.
        with self._lock:
            self._invalidate_integrity_cache_locked()
            self._data_key = None
            self.decryptable = False

    def reload_data_key(self) -> bool:
        """Re-point at the protected key after Lockdown disable, reset or recovery.

        Disable and recovery re-materialize ``transcript.key`` first. Reset
        wipes history and removes the reference, so a first key may be minted
        only when no reference exists AND no encrypted rows remain, the same
        rule as construction. An existing reference is load-only and never
        replaced. DO NOT LOG key material.
        """
        # Load outside the critical section (DPAPI can be slow), then publish
        # and migrate atomically with respect to store readers/writers.
        if not self._data_key_path.exists() and _encrypted_history_exists_without_key(
            self._db_path
        ):
            data_key, failure = None, DataKeyFailure.MISSING
        elif self._data_key_path.exists():
            data_key, failure = load_data_key(
                self._data_key_path,
                store=self._protected_secret_store,
            )
        else:
            data_key, failure = load_or_create_data_key_with_failure(
                self._data_key_path,
                store=self._protected_secret_store,
            )
        with self._lock:
            self._invalidate_integrity_cache_locked()
            self._lockdown = False
            self.key_failure = failure
            self._data_key = data_key
            self.decryptable = data_key is not None
            migration_result = self._migrate_legacy_peaks_locked()
            if data_key is None or migration_result is None:
                self._data_key = None
                self.decryptable = False
                return False
            return True

    # ── internal helpers ──────────────────────────────────────────────────── #

    def _audio_rel(self, rid: str) -> str:
        """Audio path RELATIVE to the data dir (per scope decision 2)."""
        return f"recordings/{rid}.wav"

    def _invalidate_integrity_cache_locked(self) -> None:
        """Invalidate the corpus probe while the store lock is held."""

        self._integrity_revision += 1
        self._integrity_cache_revision = -1

    def _advance_integrity_cache_after_trusted_mutation_locked(self) -> None:
        """Advance a corpus revision after an authenticated app-owned mutation.

        A successful mutation writes or removes only data protected by this
        store's live key, so a verified-TRUE corpus remains verified without a
        full rescan. Unknown state remains unknown, and a pinned authentication
        failure remains false; a mutation must never turn either into success.
        """

        cached_for_current_revision = (
            self._integrity_cache_revision == self._integrity_revision
        )
        cached_result = self._integrity_cache_result
        self._integrity_revision += 1
        if cached_for_current_revision:
            self._integrity_cache_revision = self._integrity_revision
            self._integrity_cache_result = cached_result
        else:
            self._integrity_cache_revision = -1
            self._integrity_cache_result = False

    def _record_integrity_failure_locked(self) -> None:
        """Remember a content authentication failure for this store revision."""

        self._integrity_cache_revision = self._integrity_revision
        self._integrity_cache_result = False

    def _raise_integrity_failure_locked(self) -> None:
        self._record_integrity_failure_locked()
        raise TranscriptIntegrityError("encrypted transcript integrity unavailable")

    def _audio_path_for(self, rid: str) -> str:
        """Test/seam helper: the relative audio path for a record id."""
        return self._audio_rel(rid)

    def _abs_audio(self, rel: str) -> Path:
        return get_app_dir() / rel

    def _snippet(self, raw: str | None, enhanced: str | None) -> str:
        """A short snippet for the card, preferring enhanced text."""
        text = (enhanced if enhanced else raw) or ""
        text = " ".join(text.split())  # collapse whitespace for a clean 2-line clamp
        return text[:_SNIPPET_CHARS]

    def _ensure_encrypted_peaks_schema(self) -> None:
        """Add encrypted-peak columns without invalidating legacy databases."""
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(recordings)").fetchall()
        }
        if _PEAKS_CIPHERTEXT_COLUMN not in columns:
            self._conn.execute(
                f"ALTER TABLE recordings ADD COLUMN {_PEAKS_CIPHERTEXT_COLUMN} BLOB"
            )
        if _PEAKS_NONCE_COLUMN not in columns:
            self._conn.execute(
                f"ALTER TABLE recordings ADD COLUMN {_PEAKS_NONCE_COLUMN} BLOB"
            )

    def _ensure_encrypted_provenance_schema(self) -> None:
        """Add nullable provenance columns without needing the content key.

        This is intentionally separate from content migrations such as legacy
        waveform peaks. A locked Lockdown store can safely update the schema
        because no existing plaintext needs to be read or rewritten.
        """
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(recordings)").fetchall()
        }
        if _PROVENANCE_CIPHERTEXT_COLUMN not in columns:
            self._conn.execute(
                f"ALTER TABLE recordings ADD COLUMN "
                f"{_PROVENANCE_CIPHERTEXT_COLUMN} BLOB"
            )
        if _PROVENANCE_NONCE_COLUMN not in columns:
            self._conn.execute(
                f"ALTER TABLE recordings ADD COLUMN {_PROVENANCE_NONCE_COLUMN} BLOB"
            )

    def _ensure_meetings_schema(self) -> None:
        """Create the meeting tables and record the schema version.

        Needs no content key, so a locked Lockdown store migrates too.
        """
        self._conn.execute(_CREATE_MEETINGS_TABLE)
        self._conn.execute(_CREATE_MEETINGS_INDEX)
        self._conn.execute(_CREATE_MEETING_BATCHES_TABLE)
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(meetings)").fetchall()
        }
        if "failure_reason" not in columns:
            self._conn.execute("ALTER TABLE meetings ADD COLUMN failure_reason TEXT")
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version < MEETINGS_SCHEMA_VERSION:
            self._conn.execute(f"PRAGMA user_version = {MEETINGS_SCHEMA_VERSION}")

    @staticmethod
    def _validated_provenance(
        provenance: Any,
        *,
        has_enhanced: bool,
        stored_version: int | None = None,
    ) -> dict[str, str] | None:
        """Return the bounded public snapshot or fail closed to ``None``.

        The live pipeline passes an immutable object with attributes. Decrypted
        rows pass a JSON mapping plus ``stored_version``. Keeping validation at
        this boundary prevents malformed, future, or contradictory provenance
        from changing how readable transcript text is presented.
        """
        if provenance is None:
            return None
        if stored_version is not None:
            if (
                type(stored_version) is not int
                or stored_version != _PROVENANCE_VERSION
                or not isinstance(provenance, dict)
            ):
                return None
            if set(provenance) != {"profile_id", "profile_name", "outcome"}:
                return None
            profile_id = provenance.get("profile_id")
            profile_name = provenance.get("profile_name")
            outcome = provenance.get("outcome")
        else:
            try:
                profile_id = provenance.profile_id
                profile_name = provenance.profile_name
                outcome = provenance.outcome
            except Exception:
                return None

        if not isinstance(profile_id, str) or not profile_id.strip():
            return None
        if not isinstance(profile_name, str) or not profile_name.strip():
            return None
        if len(profile_id) > _MAX_PROFILE_ID_CHARS:
            return None
        if len(profile_name) > _MAX_PROFILE_NAME_CHARS:
            return None
        try:
            profile_id.encode("utf-8")
            profile_name.encode("utf-8")
        except UnicodeEncodeError:
            return None
        if not isinstance(outcome, str) or outcome not in _PROVENANCE_OUTCOMES:
            return None
        if outcome == "success" and not has_enhanced:
            return None
        return {
            "profile_id": profile_id,
            "profile_name": profile_name,
            "outcome": outcome,
        }

    def _decrypt_provenance(
        self,
        ciphertext: bytes | None,
        nonce: bytes | None,
        *,
        has_enhanced: bool,
    ) -> dict[str, str] | None:
        """Decrypt and validate one versioned provenance snapshot."""
        data_key = self._data_key
        if ciphertext is None or nonce is None or data_key is None:
            return None
        plaintext = decrypt(data_key, nonce, ciphertext)
        if plaintext is None:
            return None
        try:
            payload = json.loads(plaintext.decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict) or set(payload) != {
            "v",
            "profile_id",
            "profile_name",
            "outcome",
        }:
            return None
        version = payload.pop("v", None)
        return self._validated_provenance(
            payload,
            has_enhanced=has_enhanced,
            stored_version=version,
        )

    def migrate_legacy_peaks(self) -> int | None:
        """Encrypt legacy plaintext peak JSON transactionally when a key exists.

        A keyless Lockdown startup deliberately leaves legacy values untouched.
        The next successful unlock calls this method again. Any encryption or
        SQLite failure rolls back the complete batch, leaving every row eligible
        for a later retry instead of creating a partially migrated database.
        """
        with self._lock:
            return self._migrate_legacy_peaks_locked()

    def _migrate_legacy_peaks_locked(self) -> int | None:
        data_key = self._data_key
        if data_key is None:
            return 0
        rows = self._conn.execute(
            "SELECT id, peaks FROM recordings WHERE peaks IS NOT NULL"
        ).fetchall()
        if not rows:
            return 0
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            for row in rows:
                nonce, ciphertext = encrypt(
                    data_key, str(row["peaks"]).encode("utf-8")
                )
                self._conn.execute(
                    "UPDATE recordings SET peaks = NULL, peaks_ciphertext = ?, "
                    "peaks_nonce = ? WHERE id = ?",
                    (ciphertext, nonce, row["id"]),
                )
            self._conn.commit()
            # Legacy plaintext peaks are not authenticated input, so migration
            # cannot carry a prior TRUE corpus result across revisions.
            self._invalidate_integrity_cache_locked()
        except Exception as exc:
            self._conn.rollback()
            _log.warning(
                "transcript peaks migration status=retryable error_type=%s",
                type(exc).__name__,
            )
            return None
        _log.info("transcript peaks migration migrated=%d", len(rows))
        return len(rows)

    # ── write API ─────────────────────────────────────────────────────────── #

    def save(
        self,
        *,
        raw_text: str,
        enhanced_text: str | None,
        duration_ms: int,
        model: str,
        source: str,
        audio_bytes: bytes | None = None,
        sample_rate: int = 16000,  # noqa: ARG002 - WAV bytes already at this rate; kept for API symmetry
        peaks: list[float] | None = None,
        created_at: int | None = None,
        enhancement_provenance: Any | None = None,
    ) -> str | None:
        # ============================================================================
        # TRANSCRIPT DATA — DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # Use `log_transcription_event()` from whisperstream.logger for metadata only
        # (char count, word count, duration, stage name). Never pass `text`,
        # `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
        # ============================================================================
        rid = uuid.uuid4().hex
        ts = int(created_at) if created_at is not None else int(time.time() * 1000)
        with self._lock:
            data_key = self._data_key
            if not self.decryptable or data_key is None:
                # Cannot encrypt without the data key: persist nothing rather
                # than writing recoverable plaintext or corrupt rows.
                return None

            raw_nonce, raw_ct = encrypt_text(data_key, raw_text)
            if enhanced_text is not None:
                enh_nonce, enh_ct = encrypt_text(data_key, enhanced_text)
            else:
                enh_nonce, enh_ct = None, None

            audio_rel: str | None = None
            audio_nonce: bytes | None = None
            if audio_bytes is not None:
                audio_nonce, audio_ct = encrypt(data_key, audio_bytes)
                audio_rel = self._audio_rel(rid)
                try:
                    self._recordings_dir.mkdir(parents=True, exist_ok=True)
                    self._abs_audio(audio_rel).write_bytes(audio_ct)
                except Exception as exc:
                    # Audio write failed; persist the text-only row rather than
                    # losing the transcript. Never log transcript content.
                    _log.warning(
                        "transcript audio write failed error_type=%s",
                        type(exc).__name__,
                    )
                    audio_rel = None
                    audio_nonce = None

            peaks_nonce: bytes | None = None
            peaks_ct: bytes | None = None
            if peaks is not None:
                peaks_json = json.dumps(peaks, separators=(",", ":"))
                peaks_nonce, peaks_ct = encrypt(
                    data_key, peaks_json.encode("utf-8")
                )

            provenance_nonce: bytes | None = None
            provenance_ct: bytes | None = None
            normalized_provenance = self._validated_provenance(
                enhancement_provenance,
                has_enhanced=enhanced_text is not None,
            )
            if normalized_provenance is not None:
                provenance_json = json.dumps(
                    {"v": _PROVENANCE_VERSION, **normalized_provenance},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                provenance_nonce, provenance_ct = encrypt(
                    data_key, provenance_json.encode("utf-8")
                )

            try:
                self._conn.execute(
                    "INSERT INTO recordings (id, created_at, duration_ms, model, "
                    "raw_text, raw_nonce, enhanced_text, enhanced_nonce, "
                    "audio_path, audio_nonce, peaks, peaks_ciphertext, peaks_nonce, "
                    "enhancement_provenance, enhancement_provenance_nonce, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                    (
                        rid,
                        ts,
                        int(duration_ms),
                        model,
                        raw_ct,
                        raw_nonce,
                        enh_ct,
                        enh_nonce,
                        audio_rel,
                        audio_nonce,
                        peaks_ct,
                        peaks_nonce,
                        provenance_ct,
                        provenance_nonce,
                        source,
                    ),
                )
                self._conn.commit()
                self._advance_integrity_cache_after_trusted_mutation_locked()
            except Exception:
                # Roll back before unlink while still holding the same lock.
                # This prevents a delayed commit from publishing a row that
                # points at audio already removed by failure cleanup.
                self._conn.rollback()
                if audio_rel is not None:
                    self._unlink_audio(audio_rel, reason="insert_failed")
                raise
        return rid

    # ── read API ──────────────────────────────────────────────────────────── #

    def list(
        self,
        *,
        before: int | None = None,
        limit: int = 20,
        q: str | None = None,
    ) -> dict:
        with self._lock:
            return self._list_locked(before=before, limit=limit, q=q)

    def has_records(self) -> bool:
        """Return content-free persisted-row presence without decrypting a row."""

        with self._lock:
            return (
                self._conn.execute("SELECT 1 FROM recordings LIMIT 1").fetchone()
                is not None
                or self._conn.execute("SELECT 1 FROM meetings LIMIT 1").fetchone()
                is not None
            )

    def record_count(self) -> int:
        """Return the persisted row count without decrypting anything."""

        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM recordings").fetchone()[0])

    def has_audio(self) -> bool:
        """Return whether any saved row references audio, without decrypting."""

        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM recordings WHERE audio_path IS NOT NULL LIMIT 1"
                ).fetchone()
                is not None
            )

    def key_identity(self, data_key: bytes) -> tuple[int, int]:
        """Return (rows whose text *data_key* authenticates, total rows).

        AES-GCM authentication proves which key encrypted a row, so this tells
        a wrong key (opens none) apart from damaged content (opens most), which
        whole-corpus integrity can't. DO NOT LOG key or content.
        """
        # TRANSCRIPT DATA / KEY MATERIAL — DO NOT LOG.
        with self._lock:
            rows = self._conn.execute(
                "SELECT raw_text, raw_nonce FROM recordings"
            ).fetchall()
            meeting_rows = self._conn.execute(
                "SELECT meta_ciphertext, meta_nonce FROM meetings"
            ).fetchall()
        opened = 0
        for row in rows:
            if row["raw_text"] is None or row["raw_nonce"] is None:
                continue
            if decrypt_text(data_key, row["raw_nonce"], row["raw_text"]) is not None:
                opened += 1
        for row in meeting_rows:
            if decrypt(data_key, row["meta_nonce"], row["meta_ciphertext"]) is not None:
                opened += 1
        return opened, len(rows) + len(meeting_rows)

    def key_opens_history(self, data_key: bytes) -> bool:
        """Return whether *data_key* is the key of saved history (True when empty).

        Restore uses this so a recovery envelope for another key can never be
        written back over history it cannot read. One authenticated row proves
        the key; a damaged row elsewhere doesn't disqualify it.
        DO NOT LOG key or content.
        """
        opened, total = self.key_identity(data_key)
        return total == 0 or opened > 0

    def data_key_for_recovery(self) -> bytes | None:
        """Return the in-memory data key so a recovery envelope can wrap it.

        Only the recovery routes may call this. DO NOT LOG the result.
        """
        # DO NOT LOG: key material.
        with self._lock:
            return self._data_key if self.decryptable else None

    def _list_locked(
        self,
        *,
        before: int | None = None,
        limit: int = 20,
        q: str | None = None,
    ) -> dict:
        # ============================================================================
        # TRANSCRIPT DATA — DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # Use `log_transcription_event()` from whisperstream.logger for metadata only
        # (char count, word count, duration, stage name). Never pass `text`,
        # `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
        # ============================================================================
        if not self.decryptable or self._data_key is None:
            return {"items": [], "next_cursor": None, "decryptable": False}

        limit = max(1, int(limit))
        query = q.strip().lower() if q else None

        # Newest-first; fetch one extra to decide next_cursor. When searching,
        # we must scan + decrypt page-by-page until we collect `limit` matches.
        params: list[Any] = []
        where = ""
        if before is not None:
            where = "WHERE created_at < ?"
            params.append(int(before))

        items: list[dict] = []
        next_cursor: int | None = None

        if query is None:
            rows = self._conn.execute(
                "SELECT id, created_at, duration_ms, raw_text, raw_nonce, "
                "enhanced_text, enhanced_nonce, audio_path, "
                "enhancement_provenance, enhancement_provenance_nonce "
                f"FROM recordings {where} ORDER BY created_at DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
            page = rows[:limit]
            if len(rows) > limit:
                next_cursor = page[-1]["created_at"]
            for row in page:
                items.append(self._to_list_item(row))
        else:
            # Substring search over decrypted enhanced-or-raw text. Scan in
            # created_at-descending batches; cursor still tracks created_at.
            cursor = before
            while len(items) < limit:
                batch_where = "WHERE created_at < ?" if cursor is not None else ""
                batch_params: tuple = (int(cursor),) if cursor is not None else ()
                rows = self._conn.execute(
                    "SELECT id, created_at, duration_ms, raw_text, raw_nonce, "
                    "enhanced_text, enhanced_nonce, audio_path, "
                    "enhancement_provenance, enhancement_provenance_nonce "
                    f"FROM recordings {batch_where} ORDER BY created_at DESC LIMIT ?",
                    (*batch_params, limit),
                ).fetchall()
                if not rows:
                    break
                cursor = rows[-1]["created_at"]
                for row in rows:
                    raw = self._dec(row["raw_text"], row["raw_nonce"])
                    if raw is None:
                        self._raise_integrity_failure_locked()
                    enh = self._dec(row["enhanced_text"], row["enhanced_nonce"])
                    if row["enhanced_text"] is not None and enh is None:
                        self._raise_integrity_failure_locked()
                    haystack = (enh or "") + "\n" + (raw or "")
                    if query in haystack.lower():
                        items.append(self._to_list_item(row, raw=raw, enh=enh))
                        if len(items) == limit:
                            next_cursor = row["created_at"]
                            break
                if len(rows) < limit:
                    break
            # If we filled exactly `limit` but there may be more matching rows,
            # next_cursor was set above. Otherwise leave it None.
            if len(items) < limit:
                next_cursor = None

        return {"items": items, "next_cursor": next_cursor}

    def _to_list_item(self, row: sqlite3.Row, raw: str | None = None, enh: str | None = None) -> dict:
        if raw is None:
            raw = self._dec(row["raw_text"], row["raw_nonce"])
        if raw is None:
            self._raise_integrity_failure_locked()
        if enh is None and row["enhanced_text"] is not None:
            enh = self._dec(row["enhanced_text"], row["enhanced_nonce"])
            if enh is None:
                self._raise_integrity_failure_locked()
        provenance = self._decrypt_provenance(
            row["enhancement_provenance"],
            row["enhancement_provenance_nonce"],
            has_enhanced=enh is not None,
        )
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "duration_ms": row["duration_ms"],
            "has_audio": row["audio_path"] is not None,
            "has_enhanced": bool(enh),
            "enhancement_provenance": provenance,
            "snippet": self._snippet(raw, enh),
        }

    def get(self, id: str) -> dict | None:  # noqa: A002 - matches the documented API
        with self._lock:
            return self._get_locked(id)

    def _get_locked(self, id: str) -> dict | None:
        # ============================================================================
        # TRANSCRIPT DATA — DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # Use `log_transcription_event()` from whisperstream.logger for metadata only
        # (char count, word count, duration, stage name). Never pass `text`,
        # `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
        # ============================================================================
        if not self.decryptable or self._data_key is None:
            return None
        row = self._conn.execute(
            "SELECT id, created_at, duration_ms, model, raw_text, raw_nonce, "
            "enhanced_text, enhanced_nonce, audio_path, peaks, "
            "peaks_ciphertext, peaks_nonce, enhancement_provenance, "
            "enhancement_provenance_nonce, source FROM recordings WHERE id = ?",
            (id,),
        ).fetchone()
        if row is None:
            return None
        raw = self._dec(row["raw_text"], row["raw_nonce"])
        if raw is None:
            self._raise_integrity_failure_locked()
        enh = self._dec(row["enhanced_text"], row["enhanced_nonce"]) if row["enhanced_text"] is not None else None
        if row["enhanced_text"] is not None and enh is None:
            self._raise_integrity_failure_locked()
        peaks = self._decrypt_peaks(row)
        provenance = self._decrypt_provenance(
            row["enhancement_provenance"],
            row["enhancement_provenance_nonce"],
            has_enhanced=enh is not None,
        )
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "duration_ms": row["duration_ms"],
            "model": row["model"],
            "source": row["source"],
            "raw_text": raw,
            "enhanced_text": enh,
            "enhancement_provenance": provenance,
            "peaks": peaks,
            "has_audio": row["audio_path"] is not None,
        }

    def _decrypt_peaks(self, row: sqlite3.Row) -> list[float] | None:
        ciphertext = row["peaks_ciphertext"]
        nonce = row["peaks_nonce"]
        if ciphertext is not None and nonce is not None and self._data_key is not None:
            plaintext = decrypt(self._data_key, nonce, ciphertext)
            if plaintext is None:
                self._raise_integrity_failure_locked()
            try:
                return json.loads(plaintext.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._raise_integrity_failure_locked()
        # Compatibility for a keyless-start migration that has not run yet, or
        # for a migration failure that will be retried at the next unlock.
        try:
            return json.loads(row["peaks"]) if row["peaks"] else None
        except json.JSONDecodeError:
            self._raise_integrity_failure_locked()

    def get_audio_bytes(self, id: str) -> bytes | None:  # noqa: A002 - matches the documented API
        with self._lock:
            return self._get_audio_bytes_locked(id)

    def _get_audio_bytes_locked(self, id: str) -> bytes | None:
        # ============================================================================
        # TRANSCRIPT DATA — DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # Use `log_transcription_event()` from whisperstream.logger for metadata only
        # (char count, word count, duration, stage name). Never pass `text`,
        # `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
        # ============================================================================
        if not self.decryptable or self._data_key is None:
            return None
        row = self._conn.execute(
            "SELECT audio_path, audio_nonce FROM recordings WHERE id = ?",
            (id,),
        ).fetchone()
        if row is None or row["audio_path"] is None or row["audio_nonce"] is None:
            return None
        abs_path = self._abs_audio(row["audio_path"])
        try:
            ct = abs_path.read_bytes()
        except Exception:
            self._raise_integrity_failure_locked()
        plaintext = decrypt(self._data_key, row["audio_nonce"], ct)
        if plaintext is None:
            self._raise_integrity_failure_locked()
        return plaintext

    def _dec(self, ct: bytes | None, nonce: bytes | None) -> str | None:
        if ct is None or nonce is None or self._data_key is None:
            return None
        return decrypt_text(self._data_key, nonce, ct)

    def probe_content_integrity(self) -> bool:
        """Authenticate core text, peaks and referenced audio without disclosure.

        This is a fail-closed availability probe for the D-047 platform owner.
        It performs no migration or mutation and returns only a Boolean. Missing
        optional fields remain valid; an unreadable referenced audio file or any
        core AES-GCM/UTF-8/JSON authentication failure returns ``False``.
        Optional provenance is excluded: invalid metadata intentionally degrades
        to null independently of readable content, as documented by Transcripts.
        """
        with self._lock:
            if self._integrity_cache_revision == self._integrity_revision:
                return self._integrity_cache_result
            if not self.decryptable or self._data_key is None:
                self._record_integrity_failure_locked()
                return False
            result = True
            try:
                rows = self._conn.execute(
                    "SELECT raw_text, raw_nonce, enhanced_text, enhanced_nonce, "
                    "audio_path, audio_nonce, peaks_ciphertext, peaks_nonce "
                    "FROM recordings"
                ).fetchall()
                for row in rows:
                    if self._dec(row["raw_text"], row["raw_nonce"]) is None:
                        result = False
                        break
                    if row["enhanced_text"] is not None and self._dec(
                        row["enhanced_text"], row["enhanced_nonce"]
                    ) is None:
                        result = False
                        break
                    if row["peaks_ciphertext"] is not None:
                        raw_peaks = decrypt(
                            self._data_key,
                            row["peaks_nonce"],
                            row["peaks_ciphertext"],
                        )
                        if raw_peaks is None:
                            result = False
                            break
                        try:
                            decoded_peaks = json.loads(raw_peaks.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            result = False
                            break
                        if not isinstance(decoded_peaks, list):
                            result = False
                            break
                    if row["audio_path"] is not None:
                        ciphertext = self._abs_audio(row["audio_path"]).read_bytes()
                        if decrypt(
                            self._data_key,
                            row["audio_nonce"],
                            ciphertext,
                        ) is None:
                            result = False
                            break
                if result:
                    result = self._probe_meetings_locked()
            except (OSError, sqlite3.Error, TypeError, ValueError):
                result = False
            self._integrity_cache_revision = self._integrity_revision
            self._integrity_cache_result = result
            return result

    # ── meetings ──────────────────────────────────────────────────────────── #
    # ============================================================================
    # MEETING DATA — DO NOT LOG
    # Titles, speaker names, turns, words, notes and drafted sections are
    # transcript-class content. Log only states, counts and exception classes.
    # Never log key material, nonces or ciphertext.
    # ============================================================================

    @staticmethod
    def _validated_meeting_id(meeting_id: str) -> str:
        if not isinstance(meeting_id, str) or not _MEETING_ID_RE.fullmatch(meeting_id):
            raise ValueError("invalid meeting id")
        return meeting_id

    def meeting_dir(self, meeting_id: str) -> Path:
        """Directory that owns a meeting's audio (``meetings/<id>/``).

        Only returns the path; the capture owner creates and writes it.
        """
        return self._meetings_dir / self._validated_meeting_id(meeting_id)

    @staticmethod
    def _meeting_blob_aad(meeting_id: str, label: str) -> bytes:
        if not isinstance(label, str) or not _MEETING_BLOB_LABEL_RE.fullmatch(label):
            raise ValueError("invalid meeting blob label")
        return b"whisperstream.meeting-blob.v1\0" + meeting_id.encode("ascii") + b"\0" + label.encode("ascii")

    def seal_meeting_blob(self, meeting_id: str, label: str, data: bytes) -> bytes:
        """Encrypt meeting audio/manifest bytes with the store's data key.

        Returns ``nonce || ciphertext``. The meeting id and file ``label`` are
        authenticated, so a blob cannot be moved to another meeting or file.
        Raises ``MeetingStoreUnavailableError`` when the key is unavailable.
        """
        # MEETING DATA — DO NOT LOG.
        aad = self._meeting_blob_aad(self._validated_meeting_id(meeting_id), label)
        with self._lock:
            data_key = self._require_meeting_key_locked()
            nonce, ciphertext = encrypt(data_key, bytes(data), aad)
        return nonce + ciphertext

    def open_meeting_blob(self, meeting_id: str, label: str, blob: bytes) -> bytes | None:
        """Decrypt a ``seal_meeting_blob`` result; ``None`` if it fails to authenticate."""
        # MEETING DATA — DO NOT LOG.
        aad = self._meeting_blob_aad(self._validated_meeting_id(meeting_id), label)
        with self._lock:
            data_key = self._require_meeting_key_locked()
        if len(blob) <= _MEETING_BLOB_NONCE_BYTES:
            return None
        return decrypt(
            data_key, blob[:_MEETING_BLOB_NONCE_BYTES], blob[_MEETING_BLOB_NONCE_BYTES:], aad
        )

    def meeting_ids_in_states(self, states: tuple[str, ...] | list[str]) -> list[str]:
        """Ids of meetings in the given lifecycle states, oldest first. No decryption."""
        wanted = tuple(states)
        if not wanted or any(state not in MEETING_STATES for state in wanted):
            raise ValueError("invalid meeting state")
        marks = ", ".join("?" for _ in wanted)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id FROM meetings WHERE state IN ({marks}) ORDER BY created_at",
                wanted,
            ).fetchall()
        return [row["id"] for row in rows]

    def _require_meeting_key_locked(self) -> bytes:
        data_key = self._data_key
        if not self.decryptable or data_key is None:
            raise MeetingStoreUnavailableError("meeting store unavailable")
        return data_key

    @staticmethod
    def _validated_audio_path(meeting_id: str, audio_path: str | None) -> str | None:
        if audio_path is None:
            return None
        if not isinstance(audio_path, str) or "\\" in audio_path:
            raise ValueError("invalid meeting audio path")
        parts = audio_path.split("/")
        if (
            len(parts) < 2
            or parts[0] != _MEETINGS_DIR
            or parts[1] != meeting_id
            or any(p in {"", ".", ".."} for p in parts)
        ):
            raise ValueError("invalid meeting audio path")
        return audio_path

    @staticmethod
    def _validated_meta(meta: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(meta.get("title"), str):
            raise ValueError("invalid meeting title")
        if not isinstance(meta.get("notes"), str):
            raise ValueError("invalid meeting notes")
        if not isinstance(meta.get("speakers"), list):
            raise ValueError("invalid meeting speakers")
        if not isinstance(meta.get("sections"), list):
            raise ValueError("invalid meeting sections")
        profile_id = meta.get("profile_id")
        if profile_id is not None and not isinstance(profile_id, str):
            raise ValueError("invalid meeting profile id")
        drafted_with = meta.get("drafted_with")
        if drafted_with is not None and not (
            isinstance(drafted_with, dict)
            and set(drafted_with) == {"provider", "model"}
            and all(
                isinstance(drafted_with[k], str) and len(drafted_with[k]) <= _DRAFTED_WITH_MAX_CHARS
                for k in ("provider", "model")
            )
        ):
            raise ValueError("invalid meeting drafted_with")
        dismissed = meta.get("notes_warning_dismissed")
        if dismissed is not None and dismissed is not True:
            raise ValueError("invalid meeting notes_warning_dismissed")
        declined = meta.get("auto_cloud_notes_declined")
        if declined is not None and declined is not True:
            raise ValueError("invalid meeting auto_cloud_notes_declined")
        return meta

    @staticmethod
    def _search_text(meta: dict[str, Any]) -> str:
        """Title, user notes and drafted section text; never the transcript.

        Speaker placeholders in drafted text (``{s2}``) are searched under the
        speaker's current name. The meta is rewritten on every rename or
        merge, so this text follows them.
        """
        from .meetings.model import note_speaker_names, render_note_text

        parts: list[str] = [meta["title"], meta["notes"]]
        names = note_speaker_names(meta["speakers"])

        def collect(value: Any) -> None:
            if isinstance(value, str):
                parts.append(render_note_text(value, names))
            elif isinstance(value, dict):
                for item in value.values():
                    collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        collect(meta["sections"])
        return "\n".join(parts).lower()

    @staticmethod
    def _json_bytes(value: Any) -> bytes:
        try:
            return json.dumps(
                value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("meeting content is not serializable") from exc

    def _decrypt_json_locked(self, ciphertext: bytes | None, nonce: bytes | None) -> Any:
        data_key = self._data_key
        if ciphertext is None or nonce is None or data_key is None:
            self._raise_integrity_failure_locked()
        plaintext = decrypt(data_key, nonce, ciphertext)
        if plaintext is None:
            self._raise_integrity_failure_locked()
        try:
            return json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._raise_integrity_failure_locked()

    def _decrypt_meta_locked(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = self._decrypt_json_locked(row["meta_ciphertext"], row["meta_nonce"])
        if (
            not isinstance(payload, dict)
            or payload.get("v") != MEETING_PAYLOAD_VERSION
            or not {"v", *_MEETING_META_FIELDS} <= set(payload)
            or not set(payload) <= {"v", *_MEETING_META_FIELDS, *_MEETING_OPTIONAL_META_FIELDS}
        ):
            self._raise_integrity_failure_locked()
        payload.pop("v")
        try:
            return self._validated_meta(payload)
        except ValueError:
            self._raise_integrity_failure_locked()

    def _decrypt_turns_locked(self, meeting_id: str, row: sqlite3.Row) -> list[Any]:
        turns = self._decrypt_json_locked(row["turns_ciphertext"], row["turns_nonce"])
        if not isinstance(turns, list):
            self._raise_integrity_failure_locked()
        batches = self._conn.execute(
            "SELECT ciphertext, nonce FROM meeting_turn_batches "
            "WHERE meeting_id = ? ORDER BY seq",
            (meeting_id,),
        ).fetchall()
        for batch in batches:
            decoded = self._decrypt_json_locked(batch["ciphertext"], batch["nonce"])
            if not isinstance(decoded, list):
                self._raise_integrity_failure_locked()
            turns.extend(decoded)
        return turns

    def _encrypted_meta_locked(
        self, data_key: bytes, meta: dict[str, Any]
    ) -> tuple[bytes, bytes, bytes, bytes]:
        """Return fresh (meta_nonce, meta_ct, search_nonce, search_ct)."""
        meta_nonce, meta_ct = encrypt(
            data_key,
            self._json_bytes(
                {
                    "v": MEETING_PAYLOAD_VERSION,
                    **{k: meta[k] for k in _MEETING_META_FIELDS},
                    **{k: meta[k] for k in _MEETING_OPTIONAL_META_FIELDS if meta.get(k) is not None},
                }
            ),
        )
        search_nonce, search_ct = encrypt_text(data_key, self._search_text(meta))
        return meta_nonce, meta_ct, search_nonce, search_ct

    def create_meeting(
        self,
        *,
        title: str = "",
        created_at: int | None = None,
        state: str = "recording",
    ) -> str:
        """Create an encrypted meeting row and return its id.

        Raises ``MeetingStoreUnavailableError`` when the key is unavailable.
        """
        # MEETING DATA — DO NOT LOG.
        if state not in MEETING_STATES:
            raise ValueError("invalid meeting state")
        meta = self._validated_meta(
            {"title": title, "speakers": [], "notes": "", "sections": [], "profile_id": None}
        )
        mid = uuid.uuid4().hex
        ts = int(created_at) if created_at is not None else int(time.time() * 1000)
        with self._lock:
            data_key = self._require_meeting_key_locked()
            meta_nonce, meta_ct, search_nonce, search_ct = self._encrypted_meta_locked(
                data_key, meta
            )
            turns_nonce, turns_ct = encrypt(data_key, b"[]")
            try:
                self._conn.execute(
                    "INSERT INTO meetings (id, created_at, ended_at, duration_ms, state, "
                    "audio_path, payload_version, meta_ciphertext, meta_nonce, "
                    "turns_ciphertext, turns_nonce, search_ciphertext, search_nonce) "
                    "VALUES (?, ?, NULL, NULL, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        mid, ts, state, MEETING_PAYLOAD_VERSION, meta_ct, meta_nonce,
                        turns_ct, turns_nonce, search_ct, search_nonce,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
        return mid

    def append_meeting_turns(self, meeting_id: str, turns: list[Any]) -> int:
        """Append one encrypted batch of turns and return its sequence number.

        Used during recording so each committed window persists without
        re-encrypting the whole transcript.
        """
        # MEETING DATA — DO NOT LOG.
        self._validated_meeting_id(meeting_id)
        if not isinstance(turns, list):
            raise ValueError("invalid meeting turns")
        plaintext = self._json_bytes(turns)
        with self._lock:
            data_key = self._require_meeting_key_locked()
            exists = self._conn.execute(
                "SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if exists is None:
                raise MeetingNotFoundError("meeting not found")
            seq = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(seq), -1) + 1 FROM meeting_turn_batches "
                    "WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()[0]
            )
            nonce, ciphertext = encrypt(data_key, plaintext)
            try:
                self._conn.execute(
                    "INSERT INTO meeting_turn_batches (meeting_id, seq, ciphertext, nonce) "
                    "VALUES (?, ?, ?, ?)",
                    (meeting_id, seq, ciphertext, nonce),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
        return seq

    def update_meeting(
        self,
        meeting_id: str,
        *,
        title: Any = _UNSET,
        speakers: Any = _UNSET,
        notes: Any = _UNSET,
        sections: Any = _UNSET,
        profile_id: Any = _UNSET,
        drafted_with: Any = _UNSET,
        notes_warning_dismissed: Any = _UNSET,
        auto_cloud_notes_declined: Any = _UNSET,
        turns: Any = _UNSET,
        state: Any = _UNSET,
        failure_reason: Any = _UNSET,
        ended_at: Any = _UNSET,
        duration_ms: Any = _UNSET,
        audio_path: Any = _UNSET,
    ) -> None:
        """Update the given fields; omitted fields keep their stored value.

        Content is re-encrypted with fresh nonces on every write. Passing
        ``turns`` replaces the whole transcript, including appended batches.
        """
        # MEETING DATA — DO NOT LOG.
        self._validated_meeting_id(meeting_id)
        if state is not _UNSET and state not in MEETING_STATES:
            raise ValueError("invalid meeting state")
        if turns is not _UNSET and not isinstance(turns, list):
            raise ValueError("invalid meeting turns")
        if failure_reason is not _UNSET and failure_reason is not None and not (
            isinstance(failure_reason, str)
            and _MEETING_FAILURE_REASON_RE.fullmatch(failure_reason)
        ):
            raise ValueError("invalid meeting failure reason")
        if audio_path is not _UNSET:
            self._validated_audio_path(meeting_id, audio_path)
        for value in (ended_at, duration_ms):
            if value is not _UNSET and value is not None and type(value) is not int:
                raise ValueError("invalid meeting timing")
        changes = {
            k: v
            for k, v in {
                "title": title,
                "speakers": speakers,
                "notes": notes,
                "sections": sections,
                "profile_id": profile_id,
                "drafted_with": drafted_with,
                # False clears the field; only True is stored.
                "notes_warning_dismissed": (
                    None if notes_warning_dismissed is False else notes_warning_dismissed
                ),
                "auto_cloud_notes_declined": (
                    None if auto_cloud_notes_declined is False else auto_cloud_notes_declined
                ),
            }.items()
            if v is not _UNSET
        }
        if changes:
            # Validate shapes before touching the stored row.
            self._validated_meta(
                {"title": "", "speakers": [], "notes": "", "sections": [], "profile_id": None,
                 **changes}
            )
        turns_plaintext = self._json_bytes(turns) if turns is not _UNSET else None
        with self._lock:
            data_key = self._require_meeting_key_locked()
            row = self._conn.execute(
                "SELECT meta_ciphertext, meta_nonce FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if row is None:
                raise MeetingNotFoundError("meeting not found")
            assignments: list[str] = []
            params: list[Any] = []
            if changes:
                meta = self._decrypt_meta_locked(row)
                meta.update(changes)
                meta_nonce, meta_ct, search_nonce, search_ct = self._encrypted_meta_locked(
                    data_key, meta
                )
                assignments += [
                    "meta_ciphertext = ?", "meta_nonce = ?",
                    "search_ciphertext = ?", "search_nonce = ?",
                ]
                params += [meta_ct, meta_nonce, search_ct, search_nonce]
            if turns_plaintext is not None:
                turns_nonce, turns_ct = encrypt(data_key, turns_plaintext)
                assignments += ["turns_ciphertext = ?", "turns_nonce = ?"]
                params += [turns_ct, turns_nonce]
            for column, value in (
                ("state", state),
                ("failure_reason", failure_reason),
                ("ended_at", ended_at),
                ("duration_ms", duration_ms),
                ("audio_path", audio_path),
            ):
                if value is not _UNSET:
                    assignments.append(f"{column} = ?")
                    params.append(value)
            if not assignments:
                return
            try:
                self._conn.execute(
                    f"UPDATE meetings SET {', '.join(assignments)} WHERE id = ?",
                    (*params, meeting_id),
                )
                if turns_plaintext is not None:
                    self._conn.execute(
                        "DELETE FROM meeting_turn_batches WHERE meeting_id = ?",
                        (meeting_id,),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()

    def _meeting_summary(self, row: sqlite3.Row, meta: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "ended_at": row["ended_at"],
            "duration_ms": row["duration_ms"],
            "state": row["state"],
            "failure_reason": row["failure_reason"],
            "audio_path": row["audio_path"],
            "has_audio": row["audio_path"] is not None,
            "payload_version": row["payload_version"],
            **meta,
        }

    def get_meeting(self, meeting_id: str) -> dict[str, Any] | None:
        """Return the decrypted meeting with its full turns, or ``None``."""
        # MEETING DATA — DO NOT LOG.
        self._validated_meeting_id(meeting_id)
        with self._lock:
            self._require_meeting_key_locked()
            row = self._conn.execute(
                f"SELECT {_MEETING_COLUMNS} FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if row is None:
                return None
            meta = self._decrypt_meta_locked(row)
            result = self._meeting_summary(row, meta)
            result["turns"] = self._decrypt_turns_locked(meeting_id, row)
            return result

    def list_meetings(
        self,
        *,
        before: int | None = None,
        limit: int = 20,
        q: str | None = None,
    ) -> dict[str, Any]:
        """Newest-first meetings without turns; ``q`` searches titles and notes."""
        # MEETING DATA — DO NOT LOG.
        limit = max(1, int(limit))
        query = q.strip().lower() if q and q.strip() else None
        with self._lock:
            data_key = self._require_meeting_key_locked()
            items: list[dict[str, Any]] = []
            next_cursor: int | None = None
            if query is None:
                where, params = ("WHERE created_at < ?", (int(before),)) if before is not None else ("", ())
                rows = self._conn.execute(
                    f"SELECT {_MEETING_COLUMNS} FROM meetings {where} "
                    "ORDER BY created_at DESC LIMIT ?",
                    (*params, limit + 1),
                ).fetchall()
                page = rows[:limit]
                if len(rows) > limit:
                    next_cursor = page[-1]["created_at"]
                for row in page:
                    items.append(self._meeting_summary(row, self._decrypt_meta_locked(row)))
                return {"items": items, "next_cursor": next_cursor}

            # Decrypt only the search blob in created_at-descending batches.
            cursor = before
            while len(items) < limit:
                where, params = ("WHERE created_at < ?", (int(cursor),)) if cursor is not None else ("", ())
                rows = self._conn.execute(
                    f"SELECT {_MEETING_COLUMNS}, search_ciphertext, search_nonce "
                    f"FROM meetings {where} ORDER BY created_at DESC LIMIT ?",
                    (*params, limit),
                ).fetchall()
                if not rows:
                    break
                cursor = rows[-1]["created_at"]
                for row in rows:
                    haystack = decrypt_text(
                        data_key, row["search_nonce"], row["search_ciphertext"]
                    )
                    if haystack is None:
                        self._raise_integrity_failure_locked()
                    if query in haystack:
                        items.append(
                            self._meeting_summary(row, self._decrypt_meta_locked(row))
                        )
                        if len(items) == limit:
                            next_cursor = row["created_at"]
                            break
                if len(rows) < limit:
                    break
            if len(items) < limit:
                next_cursor = None
            return {"items": items, "next_cursor": next_cursor}

    def meeting_count(self) -> int:
        """Return the persisted meeting count without decrypting anything."""
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0])

    def delete_meeting(self, meeting_id: str) -> bool:
        """Delete one meeting, its turn batches and its audio directory."""
        self._validated_meeting_id(meeting_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if row is None:
                return False
            try:
                self._conn.execute(
                    "DELETE FROM meeting_turn_batches WHERE meeting_id = ?", (meeting_id,)
                )
                self._conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
            self._remove_meeting_dir(meeting_id, reason="row_deleted")
        return True

    def delete_meeting_audio(self, meeting_id: str) -> bool:
        """Remove a meeting's audio directory and clear its audio path.

        Used when the user keeps transcripts but not recordings. Returns
        ``False`` when the row is missing or the directory could not be
        removed; the row then names no audio either way.
        """
        self._validated_meeting_id(meeting_id)
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if row is None:
                return False
            try:
                self._conn.execute(
                    "UPDATE meetings SET audio_path = NULL WHERE id = ?", (meeting_id,)
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
            return self._remove_meeting_dir(meeting_id, reason="audio_not_kept")

    def clear_meetings(self) -> int:
        """Delete every meeting and its audio. Returns the meeting count.

        Separate from ``clear`` so clearing the dictation Transcripts tab never
        removes meetings. Ordinary deletion, not secure erasure.
        """
        with self._lock:
            count = int(self._conn.execute("SELECT COUNT(*) FROM meetings").fetchone()[0])
            try:
                self._conn.execute("DELETE FROM meeting_turn_batches")
                self._conn.execute("DELETE FROM meetings")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
            # No meeting rows survive, so every entry is now an orphan.
            self._sweep_meeting_orphans_locked()
        return count

    def _remove_meeting_dir(self, meeting_id: str, *, reason: str) -> bool:
        path = self._meetings_dir / meeting_id
        return self._remove_meeting_entry(path, reason=reason)

    @staticmethod
    def _remove_meeting_entry(path: Path, *, reason: str) -> bool:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            elif path.exists() or path.is_symlink():
                path.unlink()
            return True
        except FileNotFoundError:
            return True
        except Exception as exc:
            _log.warning(
                "meeting audio removal status=retryable reason=%s error_type=%s",
                reason,
                type(exc).__name__,
            )
            return False

    def _sweep_meeting_orphans_locked(self) -> int:
        """Remove entries under ``meetings/`` that no meeting row owns."""
        if not self._meetings_dir.exists():
            return 0
        referenced = {
            r["id"] for r in self._conn.execute("SELECT id FROM meetings").fetchall()
        }
        removed = 0
        for entry in self._meetings_dir.iterdir():
            if entry.name in referenced and entry.is_dir() and not entry.is_symlink():
                continue
            if self._remove_meeting_entry(entry, reason="orphan"):
                removed += 1
        return removed

    def _probe_meetings_locked(self) -> bool:
        """Authenticate every meeting's meta, turns, search text and batches."""
        data_key = self._data_key
        if data_key is None:
            return False
        rows = self._conn.execute(
            "SELECT meta_ciphertext, meta_nonce, turns_ciphertext, turns_nonce, "
            "search_ciphertext, search_nonce FROM meetings"
        ).fetchall()
        for row in rows:
            for column in ("meta", "turns", "search"):
                if decrypt(data_key, row[f"{column}_nonce"], row[f"{column}_ciphertext"]) is None:
                    return False
        for batch in self._conn.execute(
            "SELECT ciphertext, nonce FROM meeting_turn_batches"
        ).fetchall():
            if decrypt(data_key, batch["nonce"], batch["ciphertext"]) is None:
                return False
        return True

    # ── delete / clear / retention ─────────────────────────────────────────── #

    def delete(self, id: str) -> bool:  # noqa: A002 - matches the documented API
        with self._lock:
            row = self._conn.execute(
                "SELECT audio_path FROM recordings WHERE id = ?", (id,)
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM recordings WHERE id = ?", (id,))
            self._conn.commit()
            self._advance_integrity_cache_after_trusted_mutation_locked()
            self._unlink_audio(row["audio_path"], reason="row_deleted")
        return True

    def clear(self) -> int:
        """Ordinarily delete all rows and unlink app-owned audio. Returns the row count.

        SQLite DELETE and filesystem unlink are logical removal, not physical
        overwrite or a secure-erasure guarantee.
        """
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM recordings").fetchone()[0]
            self._conn.execute("DELETE FROM recordings")
            self._conn.commit()
            self._advance_integrity_cache_after_trusted_mutation_locked()
            # No row references survive, so ordinarily unlink every app-owned
            # audio file. A failed unlink remains an orphan for a later sweep.
            if self._recordings_dir.exists():
                for f in self._recordings_dir.glob("*.wav"):
                    try:
                        f.unlink()
                    except Exception as exc:
                        _log.warning(
                            "transcript audio unlink status=retryable reason=clear "
                            "error_type=%s",
                            type(exc).__name__,
                        )
        return int(count)

    def wipe_and_rekey(self, remove_old_keys: Callable[[], None]) -> bool:
        """Start fresh: delete every row and swap in a new key as one step.

        The old key is dropped before anything is deleted and the store lock is
        held throughout, so a concurrent save either finishes before the wipe
        or waits and encrypts under the new key. A save can never land under
        a key whose protected copy and recovery envelope are already gone.
        *remove_old_keys* deletes those copies; a failure propagates and leaves
        the store without a key. DO NOT LOG key material.
        """
        with self._lock:
            self._invalidate_integrity_cache_locked()
            self._data_key = None
            self.decryptable = False
            self.clear()
            self.clear_meetings()
            remove_old_keys()
            self._lockdown = False
            data_key, failure = load_or_create_data_key_with_failure(
                self._data_key_path,
                store=self._protected_secret_store,
            )
            self.key_failure = failure
            self._data_key = data_key
            self.decryptable = data_key is not None
            if data_key is None or self._migrate_legacy_peaks_locked() is None:
                self._data_key = None
                self.decryptable = False
                return False
            return True

    def purge_older_than(self, cutoff_ms: int) -> int:
        """Delete dictations older than cutoff and their audio. Returns count.

        Meetings are never purged here: their text stays until the user deletes
        it, and their audio follows its own window
        (``purge_meeting_audio_older_than``).
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, audio_path FROM recordings WHERE created_at < ?",
                (int(cutoff_ms),),
            ).fetchall()
            if not rows:
                return 0
            try:
                self._conn.execute(
                    "DELETE FROM recordings WHERE created_at < ?", (int(cutoff_ms),)
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            self._advance_integrity_cache_after_trusted_mutation_locked()
            for row in rows:
                self._unlink_audio(row["audio_path"], reason="retention")
        return len(rows)

    def _finished_audio_meeting_ids_locked(self, extra_where: str = "", params: tuple = ()) -> list[str]:
        """Meetings with audio that are not active and not failed.

        Failed meetings keep their audio so they can be reprocessed.
        """
        skip = (*_MEETING_ACTIVE_STATES, "failed")
        placeholders = ",".join("?" for _ in skip)
        where = f"audio_path IS NOT NULL AND state NOT IN ({placeholders}){extra_where}"
        return [
            r["id"]
            for r in self._conn.execute(
                f"SELECT id FROM meetings WHERE {where} ORDER BY created_at", (*skip, *params)
            ).fetchall()
        ]

    def purge_meeting_audio_older_than(self, cutoff_ms: int) -> int:
        """Delete the audio of finished meetings that ended before cutoff.

        Transcripts, speakers and notes stay. Returns the number of meetings
        whose audio was removed.
        """
        with self._lock:
            ids = self._finished_audio_meeting_ids_locked(
                " AND COALESCE(ended_at, created_at) < ?", (int(cutoff_ms),)
            )
        return sum(1 for mid in ids if self.delete_meeting_audio(mid))

    def delete_all_meeting_audio(self) -> int:
        """Delete the audio of every finished, non-failed meeting. Returns count."""
        with self._lock:
            ids = self._finished_audio_meeting_ids_locked()
        return sum(1 for mid in ids if self.delete_meeting_audio(mid))

    def meeting_audio_usage(self) -> dict[str, int]:
        """Bytes on disk and meeting count for meetings that still have audio."""
        with self._lock:
            ids = [
                r["id"]
                for r in self._conn.execute(
                    "SELECT id FROM meetings WHERE audio_path IS NOT NULL"
                ).fetchall()
            ]
        total = 0
        for mid in ids:
            path = self._meetings_dir / mid
            if not path.is_dir() or path.is_symlink():
                continue
            for f in path.rglob("*"):
                try:
                    if f.is_file() and not f.is_symlink():
                        total += f.stat().st_size
                except OSError:
                    continue
        return {"bytes": total, "meetings": len(ids)}

    def sweep_orphans(self) -> int:
        """Delete unreferenced dictation audio and meeting directories. Returns count."""
        with self._lock:
            removed = self._sweep_meeting_orphans_locked()
        if not self._recordings_dir.exists():
            return removed
        return removed + self._sweep_recording_orphans()

    def _sweep_recording_orphans(self) -> int:
        with self._lock:
            referenced = {
                Path(r["audio_path"]).name
                for r in self._conn.execute(
                    "SELECT audio_path FROM recordings WHERE audio_path IS NOT NULL"
                ).fetchall()
            }
            removed = 0
            for f in self._recordings_dir.glob("*.wav"):
                if f.name not in referenced:
                    try:
                        f.unlink()
                        removed += 1
                    except Exception as exc:
                        _log.warning(
                            "transcript orphan cleanup status=retryable error_type=%s",
                            type(exc).__name__,
                        )
        return removed

    def _unlink_audio(self, audio_path: str | None, *, reason: str) -> bool:
        if not audio_path:
            return True
        try:
            self._abs_audio(audio_path).unlink()
            return True
        except FileNotFoundError:
            return True
        except Exception as exc:
            _log.warning(
                "transcript audio unlink status=retryable reason=%s error_type=%s",
                reason,
                type(exc).__name__,
            )
            return False

    def close(self) -> None:
        """Release the connection and in-memory content key idempotently."""
        with self._lock:
            self._data_key = None
            self.decryptable = False
            conn = getattr(self, "_conn", None)
            self._conn = None
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def run_retention_sweep(
    config: Any,
    store: "TranscriptStore | None",
    *,
    raise_on_error: bool = False,
) -> int:
    """Purge transcripts past the retention window, then sweep orphan audio.

    Reused by startup, microphone/import saves, successful Lockdown unlock, and
    the retention-change endpoint to keep the store bounded without a timer.

    Behavior:
      * When ``config.transcript_retention_days > 0``: compute
        ``cutoff_ms = now_ms - days * 86_400_000`` and ``purge_older_than(cutoff)``.
      * When ``transcript_retention_days == 0`` (Forever): SKIP the age purge.
      * Meetings are never age-purged. When ``meeting_keep_audio`` and
        ``meeting_audio_retention_days > 0``, finished meetings lose only their
        audio past that window, independent of the transcript window.
      * In BOTH cases, ALWAYS ``sweep_orphans()`` afterward.

    A ``None`` store (init failed) or any sweep error is swallowed so callers can
    invoke this freely on startup/after-save without guarding. Returns the number
    of rows purged by the age sweep (0 when Forever, disabled, or on error).
    """
    if store is None:
        return 0
    # When the data key is unavailable the store is read-only/no-op; skip.
    if not getattr(store, "decryptable", True):
        return 0

    purged = 0
    audio_purged = 0
    try:
        days = int(getattr(config, "transcript_retention_days", 0) or 0)
        if days > 0:
            cutoff_ms = int(time.time() * 1000) - days * _DAY_MS
            purged = store.purge_older_than(cutoff_ms)
        audio_days = int(getattr(config, "meeting_audio_retention_days", 0) or 0)
        if audio_days > 0 and bool(getattr(config, "meeting_keep_audio", True)):
            audio_cutoff_ms = int(time.time() * 1000) - audio_days * _DAY_MS
            audio_purged = store.purge_meeting_audio_older_than(audio_cutoff_ms)
        # Orphan sweep runs regardless of the retention window (Forever included).
        orphans = store.sweep_orphans()
    except Exception as exc:
        # Metadata only — never log transcript text or key material.
        _log.warning("retention sweep failed reason=%s", type(exc).__name__)
        if raise_on_error:
            raise
        return 0

    # Metadata-only count (no transcript text).
    if purged or orphans or audio_purged:
        _log.info(
            "retention sweep purged=%d meeting_audio=%d orphans=%d",
            purged, audio_purged, orphans,
        )
    return purged
