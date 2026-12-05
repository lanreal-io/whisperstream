"""Meeting notes jobs: route selection, consent gates, progress events and saving.

The route is the notes model setting (``meeting_notes_provider`` and
``meeting_notes_model``); its default, "", follows the global enhancement
selection. Profiles carry wording only, never a provider or model.

- **Local** (also whenever Lockdown forces Local) always drafts with the
  Customizable model (Gemma), downloaded and benchmark-passed, borrowed from
  the resident llama pool when Stream-1 Mini is the active model. Stream-1
  Mini never receives meeting content. Drafting locally is an explicit,
  on-device action, so it does not need enhancement to be on. The borrow
  lasts one draft and is released afterwards; when memory cannot hold Gemma
  the route reports ``insufficient_memory`` instead of a generic failure.
- **Cloud** needs enhancement on, the connection's own consent and key, plus
  a meeting-notes consent record for that exact recipient and model, because
  meetings contain other people's speech. Every request re-checks all of it.

Jobs run on the server event loop, one per meeting, and report content-free
``meeting.notes`` events. A redraft never touches the user's own notes and
replaces edited drafted sections only when the client confirmed it.

DO NOT LOG transcript text, names, titles, notes or model output.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .notes_drafter import (
    LOCAL_BUDGET,
    CloudTransport,
    LocalLlamaTransport,
    NotesDraftError,
    NotesDrafter,
    budget_for_provider,
)
from .records import has_speech

MEETING_NOTES_EVENT = "meeting.notes"
CUSTOMIZABLE_MODEL_ID = "gemma4-e2b-instruct"
_CLEANUP_PROFILE_IDS = frozenset({"chat", "code", "email"})
_PASSED_VERDICTS = frozenset({"viable", "marginal"})
_NOTES_CLOUD_PROVIDERS = ("gemini", "openai", "anthropic")
# Routes the notes panel offers to upgrade to the provider's notes-recommended
# catalog row. Only the notes model changes, and only when the person asks.
_SUGGEST_UPGRADE_FROM = frozenset({("gemini", "gemini-3.5-flash-lite")})


class NotesStartError(Exception):
    """A typed refusal for ``POST /draft-notes`` (and consent) with extra fields."""

    def __init__(self, code: str, status: int = 409, **extra: Any) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {"error": self.code, **self.extra}


@dataclass(frozen=True)
class NotesRoute:
    kind: str          # "local" | "cloud"
    provider: str
    model: str
    usable: bool
    reason: str | None = None
    target: Any = None  # ConsentTarget for cloud
    source: str = "enhancement"  # "enhancement" (follows it) | "notes" (the notes model setting)


@dataclass
class _Job:
    meeting_id: str
    profile_id: str
    style: str
    route: NotesRoute
    overwrite_edited: bool
    cancel_event: threading.Event = field(default_factory=threading.Event)
    future: Any = None


def customizable_model_ready(config: Any) -> bool:
    """Gemma's artifact is installed and its benchmark verdict passed."""
    from ..config_manager import get_local_gpu_verdict
    from ..enhancement_models import get_local_bundled_model, resolve_local_model_path

    model = get_local_bundled_model(CUSTOMIZABLE_MODEL_ID)
    if model is None or model.get("prompt_key") != "gemma":
        return False
    path = resolve_local_model_path(model)
    try:
        installed = path is not None and Path(path).is_file() and Path(path).stat().st_size > 0
    except OSError:
        installed = False
    return installed and get_local_gpu_verdict(config, CUSTOMIZABLE_MODEL_ID) in _PASSED_VERDICTS


def _api_key_for(config: Any, provider: str) -> str:
    """The stored key for *provider*, never another provider's key."""
    if provider == (getattr(config, "enhancement_provider", "") or "").lower():
        return config.active_api_key() or ""
    from ..config_manager import _PROVIDER_KEY_SLOT

    slot = _PROVIDER_KEY_SLOT.get(provider)
    return str(getattr(config, slot, "") or "") if slot else ""


def notes_route_config(config: Any) -> tuple[str, Any, str]:
    """(provider, config view, source) that notes drafting uses.

    Lockdown forces local. An empty notes provider follows the Enhancement
    selection with the live config. A cloud notes model gets a shallow view
    with that provider and model selected, so its key slot, consent identity,
    thinking preference and dispatch all resolve exactly as for dictation;
    the stored config is never changed.
    """
    if getattr(config, "lockdown_mode", False):
        return "local", config, "enhancement"
    choice = (getattr(config, "meeting_notes_provider", "") or "").lower()
    if choice == "local":
        return "local", config, "notes"
    model = getattr(config, "meeting_notes_model", "") or ""
    if choice in _NOTES_CLOUD_PROVIDERS and model:
        view = copy.copy(config)
        view.enhancement_provider = choice
        setattr(view, f"enhancement_{choice}_model", model)
        # The legacy active-key mirror belongs to the dictation provider; the
        # view must never fall back to it for another provider.
        view.enhancement_api_key = _api_key_for(config, choice)
        return choice, view, "notes"
    return (config.effective_provider() or "").lower(), config, "enhancement"


def notes_profiles_of(config: Any) -> list[dict[str, Any]]:
    """Profiles usable for notes: the bundled Meeting notes first, then custom ones.

    Chat, Code and Email are dictation cleanup prompts and never draft notes.
    """
    rows = [
        p for p in getattr(config, "profiles", []) or []
        if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"] not in _CLEANUP_PROFILE_IDS
    ]
    rows.sort(key=lambda p: p["id"] != "meeting")
    return rows


class MeetingNotesService:
    def __init__(
        self,
        *,
        store: Callable[[], Any],
        config: Callable[[], Any],
        controller: Callable[[], Any],
        broadcast: Callable[[dict[str, Any]], None],
        loop: Callable[[], asyncio.AbstractEventLoop | None],
        acquire_local: Callable[[], Any],
        cloud_enhancer: Callable[[Any], Any],
        model_ready: Callable[[Any], bool] = customizable_model_ready,
        cloud_catalog: Callable[[], dict[str, list[dict[str, Any]]]] | None = None,
        release_local: Callable[[Any], Any] | None = None,
        check_local: Callable[[], str | None] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._controller = controller
        self._broadcast = broadcast
        self._loop = loop
        self._acquire_local = acquire_local
        self._cloud_enhancer = cloud_enhancer
        self._model_ready = model_ready
        self._cloud_catalog = cloud_catalog or _bundled_catalog
        # release_local(resident) is awaited after a local draft; check_local()
        # returns a refusal code (``insufficient_memory``) or None, reserving nothing.
        self._release_local = release_local
        self._check_local = check_local
        self._logger = logger or logging.getLogger(__name__)
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._failed: set[str] = set()
        self._closed = False

    # ------------------------------------------------------------- routing

    def route(self, config: Any | None = None) -> NotesRoute:
        """The current notes route and whether it can run (content-free)."""
        from ..byok_consent import has_target_consent
        from ..enhancement_security import EnhancementAdmissionError, consent_target

        config = config if config is not None else self._config()
        provider, view, source = notes_route_config(config)
        if provider == "local":
            if not self._model_ready(config):
                return NotesRoute("local", "local", CUSTOMIZABLE_MODEL_ID, False, "needs_customizable_model",
                                  source=source)
            refusal = self._local_refusal()
            if refusal:
                return NotesRoute("local", "local", CUSTOMIZABLE_MODEL_ID, False, refusal, source=source)
            return NotesRoute("local", "local", CUSTOMIZABLE_MODEL_ID, True, source=source)
        try:
            target = consent_target(view, provider=provider)
        except EnhancementAdmissionError:
            return NotesRoute("cloud", provider, "", False, "enhancement_unavailable", source=source)
        enabled = bool(getattr(config, "enhancement_enabled", False))
        connected = (
            (provider == "ollama" or bool(_api_key_for(config, provider)))
            and has_target_consent(target)
        )
        usable = enabled and connected
        reason = None
        if not usable:
            # A notes model the person chose names its own fix (connect that
            # provider or pick another notes model); Enhancement off, or a
            # route that follows Enhancement, keeps the shared reason.
            reason = "notes_model_unavailable" if enabled and source == "notes" else "enhancement_unavailable"
        return NotesRoute("cloud", provider, target.model, usable, reason, target, source)

    def notes_config(self, config: Any | None = None) -> Any:
        """The config view the current notes route drafts with."""
        return notes_route_config(config if config is not None else self._config())[1]

    def _local_refusal(self) -> str | None:
        if self._check_local is None:
            return None
        try:
            return self._check_local()
        except Exception as exc:  # noqa: BLE001 - the draft itself re-checks admission
            self._logger.debug("meeting notes memory check failed error_type=%s", type(exc).__name__)
            return None

    def notes_profiles(self) -> dict[str, Any]:
        config = self._config()
        route = self.route(config)
        profiles = []
        for profile in notes_profiles_of(config):
            entry: dict[str, Any] = {
                "id": profile["id"], "name": str(profile.get("name") or profile["id"]),
                "kind": route.kind, "provider": route.provider, "model": route.model,
                "usable": route.usable, "source": route.source,
            }
            if route.reason:
                entry["reason"] = route.reason
            profiles.append(entry)
        ids = [p["id"] for p in profiles]
        configured = getattr(config, "meeting_notes_profile_id", "meeting")
        default_id = configured if configured in ids else ("meeting" if "meeting" in ids else (ids[0] if ids else None))
        return {"profiles": profiles, "default_id": default_id, "notes_model": self._notes_model(config, route)}

    def _catalog(self) -> dict[str, list[dict[str, Any]]]:
        try:
            return self._cloud_catalog()
        except Exception as exc:  # noqa: BLE001 - the picker degrades to no cloud rows
            self._logger.warning("meeting notes catalog unavailable error_type=%s", type(exc).__name__)
            return {}

    def _notes_model(self, config: Any, route: NotesRoute) -> dict[str, Any]:
        """The notes model setting, its choices and the upgrade suggestion.

        Content-free: provider ids, catalog model ids and labels, readiness.
        Cloud choices are the providers with a stored key; Lockdown offers none.
        """
        from ..enhancement_security import EnhancementAdmissionError, consent_target

        lockdown = bool(getattr(config, "lockdown_mode", False))
        catalog = self._catalog()
        follows = (config.effective_provider() or "").lower()
        if follows == "local":
            enhancement = {"kind": "local", "provider": "local", "model": CUSTOMIZABLE_MODEL_ID}
        else:
            try:
                enhancement_model = consent_target(config, provider=follows).model
            except EnhancementAdmissionError:
                enhancement_model = ""
            enhancement = {"kind": "cloud", "provider": follows, "model": enhancement_model}
        from ..cloud_model_manifest import notes_recommended_row

        providers = []
        recommended = None
        if not lockdown:
            for provider in _NOTES_CLOUD_PROVIDERS:
                # The catalog's notes pick is offered with or without a key;
                # without one, the menu connects it in place.
                row = notes_recommended_row(catalog, provider)
                if recommended is None and row is not None:
                    recommended = {"provider": provider, "model": row["id"], "label": row["label"]}
                if not _api_key_for(config, provider):
                    continue
                models = []
                for row in catalog.get(provider) or []:
                    model = {"id": row["id"], "label": row["label"]}
                    if row.get("notes_recommended") is True:
                        model["notes_recommended"] = True
                    models.append(model)
                entry: dict[str, Any] = {"id": provider, "models": models}
                # The model the person already uses with this provider.
                try:
                    current = consent_target(config, provider=provider).model
                except EnhancementAdmissionError:
                    current = ""
                if current:
                    entry["current_model"] = current
                providers.append(entry)
        return {
            "provider": getattr(config, "meeting_notes_provider", "") or "",
            "model": getattr(config, "meeting_notes_model", "") or "",
            "enhancement": enhancement,
            "local_ready": bool(self._model_ready(config)),
            "lockdown": lockdown,
            "providers": providers,
            "recommended": recommended,
            "suggestion": self._suggestion(route, catalog),
        }

    @staticmethod
    def _suggestion(route: NotesRoute, catalog: dict[str, list[dict[str, Any]]]) -> dict[str, str] | None:
        """Offer the catalog's notes-recommended model to a usable route on a
        model listed in ``_SUGGEST_UPGRADE_FROM``. With no row flagged, none."""
        from ..cloud_model_manifest import notes_recommended_row

        if route.kind != "cloud" or not route.usable or (route.provider, route.model) not in _SUGGEST_UPGRADE_FROM:
            return None
        row = notes_recommended_row(catalog, route.provider)
        if row is None or row["id"] == route.model:
            return None
        return {"provider": route.provider, "model": row["id"], "label": row["label"]}

    # ------------------------------------------------------------- connect

    def _connect_target(self, config: Any, provider: str, model: str) -> tuple[Any, Any]:
        """(notes config view, consent target) for notes on ``provider``/``model``.

        The same view a draft resolves once the notes model is set, so both
        consents name exactly the recipient and model drafting will use.
        """
        from ..enhancement_security import EnhancementAdmissionError, consent_target

        if getattr(config, "lockdown_mode", False):
            raise NotesStartError("lockdown_active", 423)
        provider = (provider or "").lower()
        if provider not in _NOTES_CLOUD_PROVIDERS:
            raise NotesStartError("unknown_provider", 400)
        if not any(row.get("id") == model for row in self._catalog().get(provider) or []):
            raise NotesStartError("unknown_model", 400)
        chosen = copy.copy(config)
        chosen.meeting_notes_provider = provider
        chosen.meeting_notes_model = model
        _, view, _ = notes_route_config(chosen)
        try:
            return view, consent_target(view, provider=provider)
        except EnhancementAdmissionError as exc:
            raise NotesStartError("enhancement_unavailable") from exc

    def provider_notice(self, provider: str, model: str) -> dict[str, Any]:
        """Both notices the Connect dialog shows, verbatim: the connection's
        privacy notice and the meeting-notes notice. The connect call must
        return their exact text, which each consent record is bound to."""
        from ..consent_disclosure import consent_context, meeting_notes_disclosure_lines
        from ..enhancement_security import EnhancementAdmissionError

        _, target = self._connect_target(self._config(), provider, model)
        try:
            context = consent_context(target)
        except EnhancementAdmissionError as exc:
            raise NotesStartError("consent_documents_unavailable", 503) from exc
        notes_lines = meeting_notes_disclosure_lines(target)
        return {
            "provider": target.provider,
            "model": target.model,
            "connection_lines": context["lines"],
            "connection_dialog_text": context["dialog_body_text"],
            "connection_context_token": context["context_token"],
            "notes_lines": notes_lines,
            "notes_dialog_text": "\n".join(notes_lines),
        }

    async def connect_provider(
        self,
        *,
        provider: str,
        model: str,
        api_key: str,
        connection_context_token: str,
        connection_dialog_text: str,
        notes_dialog_text: str,
        check: Callable[[Any], Awaitable[str | None]],
        save: Callable[[Any], None],
    ) -> dict[str, str]:
        """Connect a cloud provider for meeting notes from the Connect dialog.

        Records the connection consent (needed before the key check can send
        anything), checks the key against that provider, then saves the key in
        the provider's own slot, sets only the notes provider and model, and
        records the meeting-notes consent. The dictation provider and model are
        never changed. Lockdown refuses. The key and content are never logged.
        """
        from copy import deepcopy

        from ..byok_consent import ConsentStorageError, record_consent, record_meeting_notes_consent
        from ..config_manager import _PROVIDER_KEY_SLOT
        from ..consent_disclosure import consent_context, meeting_notes_disclosure_lines
        from ..enhancement_security import EnhancementAdmissionError

        key = (api_key or "").strip()
        if not key or len(key) > 512 or any(c.isspace() for c in key):
            raise NotesStartError("invalid_key", 400)
        config = self._config()
        view, target = self._connect_target(config, provider, model)
        try:
            context = consent_context(target)
        except EnhancementAdmissionError as exc:
            raise NotesStartError("consent_documents_unavailable", 503) from exc
        if (
            connection_context_token != context["context_token"]
            or connection_dialog_text != context["dialog_body_text"]
            or notes_dialog_text != "\n".join(meeting_notes_disclosure_lines(target))
        ):
            raise NotesStartError("consent_changed", 409)
        slot = _PROVIDER_KEY_SLOT[target.provider]
        try:
            record_consent(
                target.provider, context["dialog_body_text"], target=target,
                legal_identity=context["legal_identity"],
            )
        except ConsentStorageError as exc:
            raise NotesStartError("consent_store_unavailable", 503) from exc
        # The check runs on the notes view with the candidate key; Enhancement
        # may be off for dictation, so the check view turns it on for itself.
        candidate = copy.copy(view)
        setattr(candidate, slot, key)
        candidate.enhancement_api_key = key
        candidate.enhancement_enabled = True
        refusal = await check(candidate)
        if refusal is not None:
            self._logger.info("meeting notes connect refused provider=%s reason=%s", target.provider, refusal)
            raise NotesStartError(refusal, 400 if refusal == "invalid_key" else 502)
        updated = deepcopy(self._config())
        if target.provider == "anthropic" and getattr(updated, slot, "") != key:
            # A replaced Anthropic key never inherits workspace routing.
            updated.enhancement_anthropic_workspace_id = ""
        setattr(updated, slot, key)
        if (getattr(updated, "enhancement_provider", "") or "").lower() == target.provider:
            updated.enhancement_api_key = key
        updated.meeting_notes_provider = target.provider
        updated.meeting_notes_model = target.model
        updated.validate()
        save(updated)
        try:
            record_meeting_notes_consent(target, legal_identity=context["legal_identity"])
        except ConsentStorageError as exc:
            raise NotesStartError("consent_store_unavailable", 503) from exc
        self._logger.info("meeting notes provider connected provider=%s", target.provider)
        return {"provider": target.provider, "model": target.model}

    # ------------------------------------------------------------- consent

    def record_consent(self, provider: str, model: str) -> None:
        """Record meeting-notes consent for the current cloud recipient and model."""
        from ..byok_consent import ConsentStorageError, record_meeting_notes_consent
        from ..enhancement_security import EnhancementAdmissionError

        route = self.route()
        if route.kind != "cloud" or route.target is None:
            raise NotesStartError("enhancement_unavailable")
        if (provider or "").lower() != route.provider or (model or "") != route.model:
            raise NotesStartError("consent_target_mismatch")
        if not route.usable:
            raise NotesStartError("enhancement_unavailable")
        try:
            record_meeting_notes_consent(route.target)
        except ConsentStorageError as exc:
            raise NotesStartError("consent_store_unavailable", 503) from exc
        except EnhancementAdmissionError as exc:
            raise NotesStartError("consent_documents_unavailable", 503) from exc
        self._logger.info("meeting notes consent recorded provider=%s", route.provider)

    # ------------------------------------------------------------- status

    def is_drafting(self, meeting_id: str) -> bool:
        with self._lock:
            return meeting_id in self._jobs

    def notes_status(self, record: dict[str, Any]) -> str:
        meeting_id = record.get("id")
        with self._lock:
            if meeting_id in self._jobs:
                return "drafting"
            if meeting_id in self._failed:
                return "failed"
        return stored_notes_status(record)

    def _emit(self, meeting_id: str, phase: str, progress: tuple[int, int] | None = None,
              error: str | None = None) -> None:
        event: dict[str, Any] = {
            "type": MEETING_NOTES_EVENT, "meeting_id": meeting_id, "phase": phase,
            "progress": {"done": progress[0], "total": progress[1]} if progress else None,
        }
        if error:
            event["error"] = error
        try:
            self._broadcast(event)
        except Exception as exc:  # noqa: BLE001 - delivery is best effort
            self._logger.debug("meeting notes broadcast failed error_type=%s", type(exc).__name__)

    # ------------------------------------------------------------- start

    def start(self, meeting_id: str, *, profile_id: str | None = None,
              overwrite_edited: bool = False) -> dict[str, str]:
        """Start drafting or raise ``NotesStartError`` with the contract's code."""
        # MEETING DATA - DO NOT LOG.
        from ..byok_consent import has_meeting_notes_consent

        config = self._config()
        profiles = {p["id"]: p for p in notes_profiles_of(config)}
        if profile_id is None:
            profile_id = getattr(config, "meeting_notes_profile_id", "meeting")
            if profile_id not in profiles:
                profile_id = "meeting"
        profile = profiles.get(profile_id)
        if profile is None:
            raise NotesStartError("unknown_profile", 400)

        controller = self._controller()
        store = self._store()
        if store is None:
            raise NotesStartError("history_unavailable", 503)
        record = store.get_meeting(meeting_id)
        if record is None:
            raise NotesStartError("not_found", 404)
        if (controller is not None and controller.is_busy(meeting_id)) or record.get("state") not in {"ready", "failed"}:
            raise NotesStartError("meeting_busy")
        if not has_speech(record):
            # A silent meeting has nothing to draft from; refuse before any job.
            raise NotesStartError("no_transcript")
        with self._lock:
            if meeting_id in self._jobs:
                return {"status": "drafting"}

        route = self.route(config)
        if not route.usable:
            raise NotesStartError(route.reason or "enhancement_unavailable")
        if route.kind == "cloud" and not has_meeting_notes_consent(route.target):
            from ..consent_disclosure import meeting_notes_disclosure_lines
            raise NotesStartError(
                "cloud_meeting_consent_required",
                provider=route.provider,
                model=route.model,
                lines=meeting_notes_disclosure_lines(route.target),
            )
        if not overwrite_edited:
            edited = [
                s["id"] for s in record.get("sections") or []
                if isinstance(s, dict) and s.get("edited") is True and isinstance(s.get("id"), str)
            ]
            if edited:
                raise NotesStartError("edited_sections", sections=edited)

        loop = self._loop()
        if loop is None or loop.is_closed():
            raise NotesStartError("enhancement_unavailable")
        job = _Job(meeting_id, profile_id, str(profile.get("prompt") or ""), route, overwrite_edited)
        with self._lock:
            if self._closed:
                raise NotesStartError("enhancement_unavailable")
            if meeting_id in self._jobs:
                return {"status": "drafting"}
            self._jobs[meeting_id] = job
            self._failed.discard(meeting_id)
        self._emit(meeting_id, "drafting")
        self._logger.info("meeting notes drafting started kind=%s", route.kind)
        job.future = asyncio.run_coroutine_threadsafe(self._run(job), loop)
        job.future.add_done_callback(lambda _future: self._release_unstarted(job))
        return {"status": "drafting"}

    def _release_unstarted(self, job: _Job) -> None:
        # A job cancelled before its coroutine ran never reaches _run's finally.
        with self._lock:
            if self._jobs.get(job.meeting_id) is not job:
                return
            self._jobs.pop(job.meeting_id, None)
            self._failed.add(job.meeting_id)
        self._emit(job.meeting_id, "failed", error="cancelled")

    def auto_draft(self, meeting_id: str) -> None:
        """Controller hook after processing: draft only when enhancement is on."""
        config = self._config()
        if not bool(getattr(config, "enhancement_enabled", False)):
            return
        try:
            self.start(meeting_id)
        except NotesStartError as exc:
            # Cloud consent, a missing Customizable model and similar gates leave
            # the meeting at notes_status "none"; the UI offers Draft notes.
            self._logger.info("meeting notes auto draft skipped reason=%s", exc.code)

    # ------------------------------------------------------------- job

    def _cloud_guard(self, job: _Job) -> Callable[[], None]:
        from ..byok_consent import has_meeting_notes_consent

        def guard() -> None:
            route = self.route()
            if (
                route.kind != "cloud" or not route.usable
                or route.target is None or route.target.identity != job.route.target.identity
                or not has_meeting_notes_consent(route.target)
            ):
                raise NotesDraftError("enhancement_unavailable")
        return guard

    async def _transport(self, job: _Job, borrowed: list[Any]) -> Any:
        if job.route.kind == "local":
            if notes_route_config(self._config())[0] != "local":
                raise NotesDraftError("enhancement_unavailable")
            try:
                resident = await self._acquire_local()
                borrowed.append(resident)
            except NotesDraftError:
                raise
            except Exception as exc:  # noqa: BLE001 - typed, content-free failure
                self._logger.warning("meeting notes model load failed error_type=%s", type(exc).__name__)
                raise NotesDraftError("model_unavailable") from exc
            return LocalLlamaTransport(
                resident.supervisor.base_url, CUSTOMIZABLE_MODEL_ID,
                lock=getattr(resident, "inference_lock", None),
                gate=getattr(resident.supervisor, "request_gate", None),
            ), LOCAL_BUDGET
        enhancer = self._cloud_enhancer(self.notes_config())
        budget = budget_for_provider(job.route.provider)
        return CloudTransport(enhancer, guard=self._cloud_guard(job), timeout_s=budget.timeout_s), budget

    async def _run(self, job: _Job) -> None:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        error: str | None = None
        borrowed: list[Any] = []
        try:
            store = self._store()
            if store is None:
                raise NotesDraftError("history_unavailable")
            record = await asyncio.to_thread(store.get_meeting, job.meeting_id)
            if record is None:
                raise NotesDraftError("not_found")
            transport, budget = await self._transport(job, borrowed)
            drafter = NotesDrafter(transport, budget, self._logger)
            sections = await drafter.draft(
                record, style=job.style, cancel_event=job.cancel_event,
                on_progress=lambda done, total: self._emit(job.meeting_id, "drafting", (done, total)),
            )
            if job.cancel_event.is_set():
                raise NotesDraftError("cancelled")
            controller = self._controller()
            if controller is None:
                raise NotesDraftError("history_unavailable")
            await asyncio.to_thread(
                controller.apply_drafted_sections, job.meeting_id, sections, job.profile_id,
                overwrite_edited=job.overwrite_edited,
                drafted_with={"provider": job.route.provider, "model": job.route.model},
            )
        except NotesDraftError as exc:
            error = exc.code
        except asyncio.CancelledError:
            error = "cancelled"
        except Exception as exc:  # noqa: BLE001 - one draft never breaks the server
            self._logger.warning("meeting notes drafting failed error_type=%s", type(exc).__name__)
            error = "draft_failed"
        finally:
            for resident in borrowed:
                await self._release(resident)
            with self._lock:
                self._jobs.pop(job.meeting_id, None)
                if error:
                    self._failed.add(job.meeting_id)
        if error:
            self._logger.info("meeting notes drafting finished phase=failed error=%s", error)
            self._emit(job.meeting_id, "failed", error=error)
        else:
            self._logger.info("meeting notes drafting finished phase=ready")
            self._emit(job.meeting_id, "ready")

    async def _release(self, resident: Any) -> None:
        if self._release_local is None:
            return
        try:
            await asyncio.shield(self._release_local(resident))
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001 - releasing never fails the draft
            self._logger.warning("meeting notes model release failed error_type=%s", type(exc).__name__)

    # ------------------------------------------------------------- cancel

    def cancel(self, meeting_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(meeting_id)
        if job is None:
            return False
        job.cancel_event.set()
        if job.future is not None:
            job.future.cancel()
        return True

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel_event.set()
            if job.future is not None:
                job.future.cancel()


def _bundled_catalog() -> dict[str, list[dict[str, Any]]]:
    from ..cloud_model_manifest import load_bundled_manifest

    return load_bundled_manifest()


DRAFTED_SECTION_IDS = frozenset({"summary", "topics", "decisions", "action_items"})


def stored_notes_status(record: dict[str, Any]) -> str:
    """``ready`` when drafted sections are stored, otherwise ``none``."""
    sections = record.get("sections") or []
    return "ready" if any(isinstance(s, dict) and s.get("id") in DRAFTED_SECTION_IDS
                          for s in sections) else "none"


__all__ = [
    "CUSTOMIZABLE_MODEL_ID", "MEETING_NOTES_EVENT", "MeetingNotesService", "NotesRoute",
    "NotesStartError", "customizable_model_ready", "notes_profiles_of", "notes_route_config",
    "stored_notes_status",
]
