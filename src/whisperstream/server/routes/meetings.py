"""Meeting REST routes under ``/api/meetings``.

Content routes apply the transcript routes' checks in the same order: exact
EULA acceptance, the Lockdown surface lock (423), history availability, then
acceptance again before content leaves, with a content-free access-log entry
and an idle-timer reset for every authorized access. ``GET /state`` and
``POST /end`` are content-free and skip the lock so a meeting can always be
ended, even while Lockdown is locked.

Socket events: ``meeting.state`` (phase, capture status, processing step and
progress), ``meeting.transcript`` (live turns, content-class),
``meetings.changed`` (``meeting_id`` or null) and ``meeting.notes`` (drafting
phase and progress, content-free).

Notes drafting (``POST /{id}/draft-notes``, ``POST /notes-consent``,
``GET /notes-profiles``) follows the Phase 3 notes API contract; the
``MeetingNotesService`` owns its gates and jobs.

DO NOT LOG request bodies, titles, names, notes or transcript text.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from ...access_log import log_access
from ...history_security_contract import SecurityAvailability
from ...meetings.controller import MeetingController, MeetingControllerError
from ...meetings.notes_service import MeetingNotesService, NotesStartError
from ...meetings.records import export_markdown, iter_wav_bytes, public_meeting, wav_size
from ...meetings.segment_writer import MeetingAudio
from ...transcript_store import (
    MeetingNotFoundError,
    MeetingStoreUnavailableError,
    TranscriptIntegrityError,
)
from .. import playback_tokens
from .transcripts import _parse_range_header

_MAX_TITLE_CHARS = 500
_MAX_NOTES_CHARS = 200_000
_MAX_SECTIONS_BYTES = 500_000
_MAX_NAME_CHARS = 200


class StartBody(BaseModel):
    title: Optional[str] = None
    # False when the person declined the meeting-notes notice at Start: the
    # meeting still starts and gets no automatic cloud draft.
    auto_cloud_notes: Optional[bool] = None


class PatchBody(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    sections: Optional[list[dict[str, Any]]] = None
    # Hide (True) or restore (False) the Gemma notes warning for this meeting.
    notes_warning_dismissed: Optional[bool] = None


class RenameBody(BaseModel):
    speaker_id: str
    name: Optional[str] = None


class MergeBody(BaseModel):
    source_id: str
    target_id: str


class UndoMergeBody(BaseModel):
    source_id: Optional[str] = None


class ReassignBody(BaseModel):
    turn_index: int
    speaker_id: str


class AssignWordsBody(BaseModel):
    turn_index: int
    first_word: int
    last_word: int
    # None creates a new unnamed speaker.
    speaker_id: Optional[str] = None


class SplitBody(BaseModel):
    # Character offsets into the edited text; equal for a cursor.
    start: int
    end: int
    # None creates a new unnamed speaker.
    speaker_id: Optional[str] = None


class EditTurnBody(BaseModel):
    turn_index: int
    text: str
    split: Optional[SplitBody] = None


class UndoSplitBody(BaseModel):
    turn_index: int
    first_word: int
    last_word: int
    previous_speaker_id: str


class UndoEditTurnBody(BaseModel):
    turn_index: int
    # The turn's exact words before the edit, as the edit returned them.
    previous_words: list[dict[str, Any]]
    split: Optional[UndoSplitBody] = None


class DraftNotesBody(BaseModel):
    profile_id: Optional[str] = None
    overwrite_edited: Optional[bool] = None


class NotesConsentBody(BaseModel):
    provider: str
    model: str


class MicrophoneBody(BaseModel):
    # The app's audio_input_device form: a Windows device name, a Mac
    # opaque id, or "" for the system default.
    device: str = ""


_MAX_DEVICE_CHARS = 512


def _error(exc: MeetingControllerError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"error": exc.code})


def _bad_request(code: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": code})


def _validated_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    # MEETING DATA - DO NOT LOG.
    for section in sections:
        if not isinstance(section.get("id"), str) or not isinstance(section.get("edited"), bool):
            return None
    try:
        size = len(json.dumps(sections, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        return None
    return sections if size <= _MAX_SECTIONS_BYTES else None


def register_meeting_routes(
    api: FastAPI, *, controller: Callable[[], MeetingController | None],
    current_store: Callable[[], Any],
    request_grant: Callable, acceptance_is_current: Callable,
    blocked_response: Callable, locked_response: Callable,
    history_availability: Callable[[], SecurityAvailability],
    diagnostics_locked: Callable[[], bool], note_activity: Callable[[], None],
    unavailable_response: Callable,
    notes: Callable[[], MeetingNotesService | None] = lambda: None,
    detector: Callable[[], Any] = lambda: None,
) -> Callable[[Any], str | None]:
    """Register the routes; return the shortcut's gated start (see below)."""

    def notes_status(record: dict[str, Any]) -> str | None:
        service = notes()
        return service.notes_status(record) if service is not None else None

    def grant_gate(grant: Any, path: str) -> tuple[Any, JSONResponse | None]:
        """Acceptance, Lockdown lock and availability, as the transcript routes."""
        if not acceptance_is_current(grant):
            return None, blocked_response(path)
        locked = locked_response()
        if locked is not None:
            return None, locked
        store = current_store()
        availability = history_availability()
        unavailable = unavailable_response(availability)
        if store is None or unavailable is not None:
            return None, unavailable or unavailable_response(SecurityAvailability.UNAVAILABLE)
        return store, None

    def content_gate(request: Request) -> tuple[Any, Any, JSONResponse | None]:
        grant = request_grant(request)
        store, denied = grant_gate(grant, request.url.path)
        return grant, store, denied

    def storage_failure(exc: Exception) -> JSONResponse:
        if isinstance(exc, TranscriptIntegrityError):
            return unavailable_response(SecurityAvailability.NOT_DECRYPTABLE)
        return unavailable_response(SecurityAvailability.UNAVAILABLE)

    def require_controller() -> MeetingController:
        meeting_controller = controller()
        if meeting_controller is None:
            raise MeetingControllerError("unavailable", 503)
        return meeting_controller

    def touched(action: str, meeting_id: str | None) -> None:
        log_access(action, meeting_id, enabled=diagnostics_locked())
        note_activity()

    async def run_edit(request: Request, action: Callable[[MeetingController], Any],
                       meeting_id: str) -> Any:
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            result = await asyncio.to_thread(action, require_controller())
        except MeetingControllerError as exc:
            return _error(exc)
        except MeetingNotFoundError:
            return JSONResponse(status_code=404, content={"error": "not_found"})
        except (TranscriptIntegrityError, MeetingStoreUnavailableError) as exc:
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("save", meeting_id)
        return result if result is not None else {"ok": True}

    # ---------------------------------------------------------------- session

    @api.get("/api/meetings/state")
    async def meeting_state(request: Request):
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        try:
            return require_controller().state()
        except MeetingControllerError as exc:
            return _error(exc)

    # ------------------------------------------------------------- detection

    def detection_action(request: Request, action: str):
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        meeting_detector = detector()
        if meeting_detector is None:
            return {"state": "idle", "app": None}
        return getattr(meeting_detector, action)()

    @api.get("/api/meetings/detection")
    async def meeting_detection_state(request: Request):
        # Content-free: a state plus the meeting app's display name and icon.
        return detection_action(request, "state")

    @api.post("/api/meetings/detection/dismiss")
    async def meeting_detection_dismiss(request: Request):
        return detection_action(request, "dismiss")

    @api.post("/api/meetings/detection/keep")
    async def meeting_detection_keep(request: Request):
        return detection_action(request, "keep")

    @api.post("/api/meetings/start")
    async def start_meeting(request: Request, body: Optional[StartBody] = None):
        # MEETING DATA - DO NOT LOG (title).
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        title = (body.title if body and body.title else "")
        if len(title) > _MAX_TITLE_CHARS:
            return _bad_request("title_too_long")
        try:
            meeting_controller = require_controller()
            capability = meeting_controller.capability()
            if not capability.available:
                raise MeetingControllerError(capability.reason or "unsupported_platform")
            if not acceptance_is_current(grant):
                return blocked_response(request.url.path)
            state = await asyncio.to_thread(meeting_controller.start, title=title)
        except MeetingControllerError as exc:
            return _error(exc)
        touched("save", state.get("meeting_id"))
        service = notes()
        if body is not None and body.auto_cloud_notes is False and service is not None and state.get("meeting_id"):
            await asyncio.to_thread(service.decline_auto_cloud, state["meeting_id"])
        return state

    @api.post("/api/meetings/end")
    async def end_meeting(request: Request):
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        try:
            return require_controller().end()
        except MeetingControllerError as exc:
            return _error(exc)

    @api.post("/api/meetings/microphone")
    async def switch_meeting_microphone(request: Request, body: MicrophoneBody):
        """Switch the recording meeting's microphone. Content-free (a device
        identifier, never logged); like ``/end`` it needs only acceptance."""
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        if len(body.device) > _MAX_DEVICE_CHARS:
            return _bad_request("device_too_long")
        try:
            return await asyncio.to_thread(require_controller().switch_microphone, body.device)
        except MeetingControllerError as exc:
            return _error(exc)

    # ------------------------------------------------- computer-audio permission

    @api.post("/api/meetings/computer-audio-permission/{action}")
    async def computer_audio_permission(action: str, request: Request):
        """Explicit Mac System Audio Recording request or Settings recovery.

        Content-free. Requires the same explicit user-intent header as
        ``/api/permissions/request`` so passive reads can never prompt.
        """
        from ..middleware import _is_trusted_permission_action_request  # noqa: PLC0415

        if not _is_trusted_permission_action_request(request):
            return JSONResponse(status_code=403, content={"error": "explicit_permission_intent_required"})
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        if action not in ("request", "open-settings"):
            return JSONResponse(status_code=404, content={"error": "not_found"})
        from ...macos_system_audio import (  # noqa: PLC0415
            open_system_audio_settings,
            request_system_audio_access,
        )

        operation = request_system_audio_access if action == "request" else open_system_audio_settings
        outcome = await asyncio.to_thread(operation)
        controller = meeting_controller_or_none()
        if controller is not None:
            controller.publish_state()
        return outcome.as_dict()

    def meeting_controller_or_none() -> MeetingController | None:
        try:
            return require_controller()
        except MeetingControllerError:
            return None

    def start_from_shortcut(grant: Any) -> str | None:
        """Start a meeting for the meeting shortcut with ``POST /start``'s gates.

        Returns None on success or a content-free denial code. Runs on the
        caller's (non-event-loop) thread.
        """
        _store, denied = grant_gate(grant, "/api/meetings/start")
        if denied is not None:
            return f"http_{denied.status_code}"
        try:
            meeting_controller = require_controller()
            if not acceptance_is_current(grant):
                return "acceptance_blocked"
            state = meeting_controller.start()
        except MeetingControllerError as exc:
            return exc.code
        touched("save", state.get("meeting_id"))
        return None

    # ---------------------------------------------------------------- notes setup

    def require_notes() -> MeetingNotesService:
        service = notes()
        if service is None:
            raise MeetingControllerError("unavailable", 503)
        return service

    @api.get("/api/meetings/notes-profiles")
    async def notes_profiles(request: Request):
        # Content-free: profile names, route kind and usability only.
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        try:
            return await asyncio.to_thread(require_notes().notes_profiles)
        except MeetingControllerError as exc:
            return _error(exc)

    @api.post("/api/meetings/notes-consent")
    async def notes_consent(body: NotesConsentBody, request: Request):
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        try:
            await asyncio.to_thread(require_notes().record_consent, body.provider, body.model)
        except MeetingControllerError as exc:
            return _error(exc)
        except NotesStartError as exc:
            return JSONResponse(status_code=exc.status, content=exc.body())
        return Response(status_code=204)

    # ---------------------------------------------------------- audio storage
    # Registered before the /api/meetings/{meeting_id} routes so "audio-storage"
    # is never read as a meeting id. Content-free: sizes and counts only.

    @api.get("/api/meetings/audio-storage")
    async def meeting_audio_storage(request: Request):
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            usage = await asyncio.to_thread(require_controller().audio_usage)
        except MeetingControllerError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        return usage

    @api.delete("/api/meetings/audio-storage")
    async def delete_all_meeting_audio(request: Request):
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            count = await asyncio.to_thread(require_controller().delete_all_audio)
        except MeetingControllerError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        if count:
            touched("delete_audio", None)
        return {"deleted": count}

    @api.delete("/api/meetings/{meeting_id}/audio")
    async def delete_meeting_audio(meeting_id: str, request: Request):
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            deleted = await asyncio.to_thread(require_controller().delete_audio, meeting_id)
        except MeetingControllerError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("delete_audio", meeting_id)
        return {"deleted": deleted}

    # ---------------------------------------------------------------- records

    @api.get("/api/meetings")
    async def list_meetings(
        request: Request, before: Optional[int] = None, limit: int = 20, q: Optional[str] = None
    ):
        # MEETING DATA - DO NOT LOG (query, titles, names).
        grant = request_grant(request)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        locked = locked_response()
        if locked is not None:
            return locked
        store = current_store()
        empty = {"items": [], "next_cursor": None, "decryptable": False}
        if store is None:
            return {**empty, "availability": "unavailable"}
        availability = history_availability()
        if availability.value in {"key-error", "key-missing", "not-decryptable", "unavailable"}:
            return {**empty, "availability": availability.value}
        touched("list", None)
        try:
            result = store.list_meetings(before=before, limit=max(1, min(int(limit), 100)), q=q)
        except TranscriptIntegrityError:
            return {**empty, "availability": SecurityAvailability.NOT_DECRYPTABLE.value}
        except Exception:  # noqa: BLE001 - typed storage boundary
            return {**empty, "availability": SecurityAvailability.UNAVAILABLE.value}
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        return {
            "items": [
                public_meeting(item, include_turns=False, notes_status=notes_status(item))
                for item in result["items"]
            ],
            "next_cursor": result["next_cursor"],
            "decryptable": True,
            "availability": availability.value,
        }

    def fetch(store: Any, meeting_id: str) -> dict[str, Any] | None:
        try:
            return store.get_meeting(meeting_id)
        except ValueError:
            return None

    @api.get("/api/meetings/{meeting_id}")
    async def get_meeting(meeting_id: str, request: Request):
        # MEETING DATA - DO NOT LOG.
        grant, store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            record = fetch(store, meeting_id)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if record is None:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("get", meeting_id)
        result = public_meeting(record, include_turns=True, notes_status=notes_status(record))
        meeting_controller = meeting_controller_or_none()
        live_speakers = meeting_controller.live_speakers(meeting_id) if meeting_controller else None
        if live_speakers is not None:
            # The recording meeting's streamed speakers (meeting.speakers).
            result["live_speakers"] = live_speakers
        return result

    @api.patch("/api/meetings/{meeting_id}")
    async def patch_meeting(meeting_id: str, body: PatchBody, request: Request):
        # MEETING DATA - DO NOT LOG.
        changes: dict[str, Any] = {}
        if body.title is not None:
            if len(body.title) > _MAX_TITLE_CHARS:
                return _bad_request("title_too_long")
            changes["title"] = body.title.strip()
        if body.notes is not None:
            if len(body.notes) > _MAX_NOTES_CHARS:
                return _bad_request("notes_too_long")
            changes["notes"] = body.notes
        if body.sections is not None:
            sections = _validated_sections(body.sections)
            if sections is None:
                return _bad_request("invalid_sections")
            changes["sections"] = sections
        if body.notes_warning_dismissed is not None:
            changes["notes_warning_dismissed"] = body.notes_warning_dismissed
        return await run_edit(
            request, lambda c: c.update_details(meeting_id, changes), meeting_id
        )

    @api.delete("/api/meetings/{meeting_id}")
    async def delete_meeting(meeting_id: str, request: Request):
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            meeting_controller = require_controller()
            if meeting_controller.is_busy(meeting_id):
                raise MeetingControllerError("meeting_busy")
            service = notes()
            if service is not None:
                service.cancel(meeting_id)
            deleted = meeting_controller.delete(meeting_id)
        except MeetingControllerError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        if deleted:
            touched("delete", meeting_id)
        return {"deleted": deleted}

    # ---------------------------------------------------------------- speakers

    @api.post("/api/meetings/{meeting_id}/speakers/rename")
    async def rename_speaker(meeting_id: str, body: RenameBody, request: Request):
        # MEETING DATA - DO NOT LOG (name).
        if body.name is not None and len(body.name) > _MAX_NAME_CHARS:
            return _bad_request("name_too_long")
        return await run_edit(
            request, lambda c: c.rename_speaker(meeting_id, body.speaker_id, body.name), meeting_id
        )

    @api.post("/api/meetings/{meeting_id}/speakers/merge")
    async def merge_speakers(meeting_id: str, body: MergeBody, request: Request):
        return await run_edit(
            request, lambda c: c.merge_speakers(meeting_id, body.source_id, body.target_id), meeting_id
        )

    @api.post("/api/meetings/{meeting_id}/speakers/undo-merge")
    async def undo_merge(meeting_id: str, request: Request, body: Optional[UndoMergeBody] = None):
        source_id = body.source_id if body else None
        return await run_edit(request, lambda c: c.undo_merge(meeting_id, source_id), meeting_id)

    @api.post("/api/meetings/{meeting_id}/speakers/reassign")
    async def reassign_turn(meeting_id: str, body: ReassignBody, request: Request):
        return await run_edit(
            request, lambda c: c.reassign_turn(meeting_id, body.turn_index, body.speaker_id), meeting_id
        )

    @api.post("/api/meetings/{meeting_id}/speakers/assign-words")
    async def assign_words(meeting_id: str, body: AssignWordsBody, request: Request):
        return await run_edit(
            request,
            lambda c: c.assign_words(
                meeting_id, body.turn_index, body.first_word, body.last_word, body.speaker_id
            ),
            meeting_id,
        )

    @api.post("/api/meetings/{meeting_id}/turns/edit")
    async def edit_turn(meeting_id: str, body: EditTurnBody, request: Request):
        # MEETING DATA - DO NOT LOG (text).
        split = body.split.model_dump() if body.split else None
        return await run_edit(
            request, lambda c: c.edit_turn(meeting_id, body.turn_index, body.text, split), meeting_id
        )

    @api.post("/api/meetings/{meeting_id}/turns/undo-edit")
    async def undo_turn_edit(meeting_id: str, body: UndoEditTurnBody, request: Request):
        # MEETING DATA - DO NOT LOG (words).
        split = body.split.model_dump() if body.split else None
        return await run_edit(
            request,
            lambda c: c.undo_turn_edit(meeting_id, body.turn_index, body.previous_words, split),
            meeting_id,
        )

    @api.get("/api/meetings/{meeting_id}/speaker-suggestions")
    async def speaker_suggestions(meeting_id: str, request: Request, q: str = ""):
        # MEETING DATA - DO NOT LOG (query, names).
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            names = await asyncio.to_thread(require_controller().speaker_suggestions, meeting_id, q[:_MAX_NAME_CHARS])
        except MeetingControllerError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("list", meeting_id)
        return {"names": names}

    # ---------------------------------------------------------------- audio, export, notes

    @api.get("/api/meetings/{meeting_id}/audio")
    async def meeting_audio(meeting_id: str, request: Request, download: bool = False):
        # MEETING AUDIO - DO NOT LOG. Decrypted per request, streamed, never
        # written to disk; Range requests are served for seeking.
        grant, store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            record = fetch(store, meeting_id)
            audio = MeetingAudio(store, meeting_id) if record and record.get("has_audio") else None
        except FileNotFoundError:
            audio = None
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if audio is None:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("get_audio", meeting_id)
        total = wav_size(audio)
        start, end = _parse_range_header(request.headers.get("range"), total)
        headers = {"Accept-Ranges": "bytes"}
        if download:
            headers["Content-Disposition"] = 'attachment; filename="meeting.wav"'
        if start is None:
            headers["Content-Length"] = str(total)
            return StreamingResponse(
                iter_wav_bytes(audio, 0, total - 1), status_code=200,
                media_type="audio/wav", headers=headers,
            )
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        headers["Content-Length"] = str(end - start + 1)
        return StreamingResponse(
            iter_wav_bytes(audio, start, end), status_code=206, media_type="audio/wav", headers=headers,
        )

    @api.get("/api/meetings/{meeting_id}/audio/token")
    async def meeting_audio_token(meeting_id: str, request: Request):
        # The app's <audio> element cannot pass loopback admission on its own
        # (see server/playback_tokens.py). Never log the token.
        grant, _store, denied = content_gate(request)
        if denied is not None:
            return denied
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        return {"token": playback_tokens.mint("meetings", meeting_id)}

    @api.get("/api/meetings/{meeting_id}/export.md")
    async def export_meeting(meeting_id: str, request: Request):
        # MEETING DATA - DO NOT LOG.
        grant, store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            record = fetch(store, meeting_id)
        except Exception as exc:  # noqa: BLE001 - typed storage boundary
            return storage_failure(exc)
        if record is None:
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        if not acceptance_is_current(grant):
            return blocked_response(request.url.path)
        touched("get", meeting_id)
        return Response(
            content=export_markdown(record).encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="meeting.md"'},
        )

    @api.post("/api/meetings/{meeting_id}/draft-notes")
    async def draft_notes(meeting_id: str, request: Request, body: Optional[DraftNotesBody] = None):
        # MEETING DATA - DO NOT LOG.
        grant, store, denied = content_gate(request)
        if denied is not None:
            return denied
        try:
            if fetch(store, meeting_id) is None:
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
            service = require_notes()
            if not acceptance_is_current(grant):
                return blocked_response(request.url.path)
            started = await asyncio.to_thread(
                service.start, meeting_id,
                profile_id=body.profile_id if body else None,
                overwrite_edited=bool(body and body.overwrite_edited),
            )
        except MeetingControllerError as exc:
            return _error(exc)
        except NotesStartError as exc:
            return JSONResponse(status_code=exc.status, content=exc.body())
        except (TranscriptIntegrityError, MeetingStoreUnavailableError) as exc:
            return storage_failure(exc)
        touched("save", meeting_id)
        return JSONResponse(status_code=202, content=started)

    return start_from_shortcut
