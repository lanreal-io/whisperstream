"""Protected local storage for the ChatGPT sign-in session.

Plan usage tokens rotate every hour, so they live in their own small file
instead of config.toml. The file holds only non-secret identifiers (the stable
host ID, the issued client ID) and an opaque protected-storage reference. The
token bundle, including the account email, is stored through the platform
ProtectedSecretStore (DPAPI on Windows, Keychain on Mac) and never in plain text.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json
from .protected_secret import get_protected_secret_store
from .protected_secret_contract import (
    ProtectedSecretError,
    ProtectedSecretPurpose,
    ProtectedSecretStore,
)

_log = logging.getLogger(__name__)

FILE_NAME = "openai-chatgpt.json"


@dataclass(frozen=True)
class StoredSession:
    client_id: str
    access_token: str
    refresh_token: str
    id_token: str
    expires_at: float
    email: str = ""
    plan: str = ""


class ChatGptSessionStore:
    def __init__(self, app_dir: Path, *, secret_store: ProtectedSecretStore | None = None) -> None:
        self._path = Path(app_dir) / FILE_NAME
        self._secrets = secret_store
        self._lock = threading.RLock()

    def _store(self) -> ProtectedSecretStore:
        return self._secrets if self._secrets is not None else get_protected_secret_store()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path, data)
        try:
            os.chmod(self._path, 0o600)
        except OSError:
            pass

    def host_id(self) -> str:
        with self._lock:
            data = self._read()
            value = data.get("host_id")
            if isinstance(value, str) and value.startswith("urn:uuid:"):
                return value
            data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            self._write(data)
            return data["host_id"]

    def pending_client_id(self) -> str | None:
        value = self._read().get("client_id")
        return value if isinstance(value, str) and value else None

    def set_pending_client_id(self, client_id: str) -> None:
        with self._lock:
            data = self._read()
            data["client_id"] = client_id
            self._write(data)

    def load_session(self) -> StoredSession | None:
        with self._lock:
            reference = self._read().get("reference")
            if not isinstance(reference, str) or not reference:
                return None
            try:
                payload = json.loads(self._store().load(reference).decode("utf-8"))
                return StoredSession(**payload)
            except ProtectedSecretError as error:
                _log.warning(
                    "chatgpt session load failed operation=%s failure=%s",
                    error.operation.value,
                    error.failure.value,
                )
            except (ValueError, TypeError, UnicodeDecodeError):
                _log.warning("chatgpt session load failed failure=corrupt")
            return None

    def save_session(self, session: StoredSession) -> None:
        with self._lock:
            data = self._read()
            previous = data.get("reference")
            reference = self._store().store(
                json.dumps(asdict(session)).encode("utf-8"),
                purpose=ProtectedSecretPurpose.OAUTH_SESSION,
            )
            data["reference"] = reference
            data["client_id"] = session.client_id
            self._write(data)
            if isinstance(previous, str) and previous and previous != reference:
                self._delete(previous)

    def clear_session(self, *, forget_host: bool = False) -> None:
        """Remove the stored session. ``forget_host`` also drops the install
        ID, so the next sign-in presents a new one (owner decision 2026-12-08:
        sign-out leaves nothing that identifies this install to OpenAI)."""
        with self._lock:
            data = self._read()
            previous = data.pop("reference", None)
            data.pop("client_id", None)
            if forget_host:
                data.pop("host_id", None)
            self._write(data)
            if isinstance(previous, str) and previous:
                self._delete(previous)

    def _delete(self, reference: str) -> None:
        try:
            self._store().delete(reference)
        except ProtectedSecretError as error:
            _log.warning(
                "chatgpt session delete failed operation=%s failure=%s",
                error.operation.value,
                error.failure.value,
            )
