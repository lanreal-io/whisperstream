"""Stored meeting records: speaker storage, API presentation and exports.

The store keeps a meeting's ``speakers`` as one encrypted list. Active
speakers are ``{"id", "display_name", "provisional"}``. A speaker folded into
another by a merge stays in the list with ``merged_into`` and the ``merge``
undo record, so a merge can be undone later; it is hidden from the API's
speaker list and reported under ``merges`` instead. A speaker left with no
turns by a reassignment is retired: it stays in the list with ``retired``
(its former position) so reassigning a turn back restores it with its name.
Retired speakers appear nowhere in the API.

Everything here carries meeting content: never log titles, names, notes,
sections or transcript text.
"""
from __future__ import annotations

import struct
import time
from collections.abc import Iterator
from typing import Any

import numpy as np

from .alignment import live_view_turns
from .model import (
    MeetingPayload,
    Speaker,
    SpeakerSpan,
    TimedWord,
    note_speaker_names,
    render_note_text,
    speaker_names,
)
from .segment_writer import CHANNELS, SAMPLE_RATE, MeetingAudio
from .speakers import MergeUndo

WAV_HEADER_BYTES = 44
_BYTES_PER_FRAME = 2


# --------------------------------------------------------------------------- #
# Speakers and payloads
# --------------------------------------------------------------------------- #


def _speaker_dict(speaker: Speaker) -> dict[str, Any]:
    return {
        "id": speaker.id,
        "display_name": speaker.display_name,
        "provisional": speaker.provisional,
    }


def _stored_speaker(item: dict[str, Any]) -> Speaker:
    name = item.get("display_name")
    return Speaker(
        id=item["id"],
        display_name=name if isinstance(name, str) else None,
        provisional=bool(item.get("provisional", False)),
    )


def is_merge_record(item: dict[str, Any]) -> bool:
    return isinstance(item.get("merged_into"), str)


def is_retired_record(item: dict[str, Any]) -> bool:
    return isinstance(item.get("retired"), dict) and not is_merge_record(item)


def split_stored_speakers(stored: list[Any]) -> tuple[list[Speaker], list[dict[str, Any]]]:
    """Return (active speakers, inactive records) from the stored list.

    Inactive records are merged-away speakers (with undo data) and retired
    speakers; tell them apart with ``is_merge_record``/``is_retired_record``.
    """
    # MEETING DATA - DO NOT LOG.
    active: list[Speaker] = []
    inactive: list[dict[str, Any]] = []
    for item in stored or ():
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        if is_merge_record(item) or is_retired_record(item):
            inactive.append(item)
            continue
        active.append(_stored_speaker(item))
    return active, inactive


def retired_record(speaker: Speaker, index: int) -> dict[str, Any]:
    # MEETING DATA - DO NOT LOG.
    return {**_speaker_dict(speaker), "retired": {"index": index}}


def speaker_from_retired(item: dict[str, Any]) -> tuple[Speaker, int]:
    """The retired speaker and its former position in the speaker list."""
    # MEETING DATA - DO NOT LOG.
    try:
        index = max(0, int(item["retired"].get("index", 0)))
    except (TypeError, ValueError):
        index = 0
    return _stored_speaker(item), index


def payload_from_record(record: dict[str, Any], *, provisional: bool) -> MeetingPayload:
    """Speakers and turns of a stored meeting as a ``MeetingPayload``.

    Speakers that appear only in turns (live channel speakers before anyone
    renamed them) are added unnamed, ``provisional`` as given.
    """
    # MEETING DATA - DO NOT LOG.
    active, _merged = split_stored_speakers(record.get("speakers") or [])
    payload = MeetingPayload.from_dict({"speakers": [], "turns": record.get("turns") or []})
    known = {s.id for s in active}
    speakers = list(active)
    for turn in payload.turns:
        if turn.speaker_id not in known:
            known.add(turn.speaker_id)
            speakers.append(Speaker(turn.speaker_id, None, provisional))
    return MeetingPayload(speakers=tuple(speakers), turns=payload.turns)


def live_payload(
    record: dict[str, Any], words: list[TimedWord],
    spans: dict[str, list[SpeakerSpan]] | None = None,
) -> MeetingPayload:
    """The live view as recording ended, used for live-name carry-over.

    ``spans`` are the speakers streamed during recording; words they reached
    carry those speakers and the rest their channel, as the live view showed
    them. Without spans every word carries its channel.
    """
    # MEETING DATA - DO NOT LOG.
    stored = payload_from_record(record, provisional=True)
    turns = live_view_turns(words, spans or {})
    names = {s.id: s.display_name for s in stored.speakers}
    speakers = []
    seen: set[str] = set()
    for turn in turns:
        if turn.speaker_id not in seen:
            seen.add(turn.speaker_id)
            speakers.append(Speaker(turn.speaker_id, names.get(turn.speaker_id), True))
    return MeetingPayload(speakers=tuple(speakers), turns=turns)


def stored_speakers(payload: MeetingPayload, merged: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # MEETING DATA - DO NOT LOG.
    return [_speaker_dict(s) for s in payload.speakers] + list(merged)


def merge_record(undo: MergeUndo) -> dict[str, Any]:
    # MEETING DATA - DO NOT LOG.
    return {
        **_speaker_dict(undo.source),
        "merged_into": undo.target_id,
        "merge": {
            "source_index": undo.source_index,
            "target_name_before": undo.target_name_before,
            "target_name_after": undo.target_name_after,
            "turn_indices": list(undo.turn_indices),
        },
    }


def undo_from_record(item: dict[str, Any]) -> MergeUndo:
    # MEETING DATA - DO NOT LOG.
    merge = item.get("merge")
    if not isinstance(merge, dict):
        raise ValueError("merge record is incomplete")
    name = item.get("display_name")
    return MergeUndo(
        source=Speaker(item["id"], name if isinstance(name, str) else None,
                       bool(item.get("provisional", False))),
        source_index=int(merge.get("source_index", 0)),
        target_id=str(item["merged_into"]),
        target_name_before=merge.get("target_name_before"),
        target_name_after=merge.get("target_name_after"),
        turn_indices=tuple(int(i) for i in merge.get("turn_indices", ())),
    )


def notes_speaker_names(record: dict[str, Any]) -> dict[str, str]:
    """Names that render note placeholders (``{s2}``) for this meeting.

    The transcript's names and unnamed labels, plus merged-away speakers under
    the name of the speaker they were merged into.
    """
    # MEETING DATA - DO NOT LOG (names).
    turn_ids: list[str] = []
    for turn in record.get("turns") or ():
        if isinstance(turn, dict) and isinstance(turn.get("speaker_id"), str):
            turn_ids.append(turn["speaker_id"])
    return note_speaker_names(record.get("speakers") or [], turn_ids)


def has_speech(record: dict[str, Any]) -> bool:
    """Whether the meeting has any transcribed words.

    With turns (a full record) this is exact. List items carry no turns, so
    there it falls back to stored speakers, which a finished speaker pass
    derives from words; a silent meeting ends ``ready`` with neither.
    """
    # MEETING DATA - DO NOT LOG.
    turns = record.get("turns")
    if isinstance(turns, list):
        return any(
            isinstance(word, dict) and str(word.get("text") or "").strip()
            for turn in turns if isinstance(turn, dict)
            for word in turn.get("words") or ()
        )
    active, _merged = split_stored_speakers(record.get("speakers") or [])
    return bool(active)


def public_meeting(record: dict[str, Any], *, include_turns: bool,
                   notes_status: str | None = None) -> dict[str, Any]:
    """API shape of a stored meeting (list items omit turns).

    ``notes_status`` comes from the notes service (``drafting``/``failed`` are
    in-memory job states); without one it is derived from stored sections.
    """
    # MEETING DATA - DO NOT LOG.
    if notes_status is None:
        from .notes_service import stored_notes_status
        notes_status = stored_notes_status(record)
    active, merged = split_stored_speakers(record.get("speakers") or [])
    result = {
        "id": record["id"],
        "created_at": record["created_at"],
        "ended_at": record.get("ended_at"),
        "duration_ms": record.get("duration_ms"),
        "state": record["state"],
        "failure_reason": record.get("failure_reason"),
        "has_audio": bool(record.get("has_audio")),
        "title": record.get("title") or "",
        "notes": record.get("notes") or "",
        "sections": record.get("sections") or [],
        "profile_id": record.get("profile_id"),
        # Provider and model of the route that drafted the notes; null for
        # notes drafted before it was recorded.
        "drafted_with": record.get("drafted_with"),
        # The person hid the Gemma notes warning for this meeting.
        "notes_warning_dismissed": record.get("notes_warning_dismissed") is True,
        "notes_status": notes_status,
        "has_speech": has_speech(record),
        "speakers": [_speaker_dict(s) for s in active],
        "merges": [
            {"source_id": m["id"], "target_id": m["merged_into"]}
            for m in merged if is_merge_record(m)
        ],
    }
    if include_turns:
        payload = payload_from_record(record, provisional=record["state"] != "ready")
        result["speakers"] = [_speaker_dict(s) for s in payload.speakers]
        result["turns"] = payload.to_dict()["turns"]
    return result


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #


def wav_header(frames: int) -> bytes:
    """44-byte header of a 16 kHz mono PCM16 WAV with ``frames`` samples."""
    data_bytes = frames * _BYTES_PER_FRAME
    return (
        b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, SAMPLE_RATE,
                                 SAMPLE_RATE * _BYTES_PER_FRAME, _BYTES_PER_FRAME, 16)
        + b"data" + struct.pack("<I", data_bytes)
    )


def mixed_pcm16(audio: MeetingAudio, start: int, end: int) -> bytes:
    """Microphone plus computer audio, summed and clipped, as PCM16 bytes."""
    # MEETING AUDIO - DO NOT LOG.
    end = min(end, audio.frames)
    if end <= start:
        return b""
    mix = np.zeros(end - start, dtype=np.float32)
    for channel in CHANNELS:
        mix += audio.read(channel, start, end)
    return (np.round(np.clip(mix, -1.0, 1.0) * 32767.0)).astype("<i2").tobytes()


def wav_size(audio: MeetingAudio) -> int:
    return WAV_HEADER_BYTES + audio.frames * _BYTES_PER_FRAME


def iter_wav_bytes(
    audio: MeetingAudio, first: int, last: int, *, chunk_frames: int = SAMPLE_RATE * 30
) -> Iterator[bytes]:
    """Yield bytes ``first..last`` (inclusive) of the mixed WAV, in chunks."""
    # MEETING AUDIO - DO NOT LOG.
    header = wav_header(audio.frames)
    position = first
    if position < WAV_HEADER_BYTES:
        yield header[position : min(last + 1, WAV_HEADER_BYTES)]
        position = WAV_HEADER_BYTES
    while position <= last:
        data_offset = position - WAV_HEADER_BYTES
        frame = data_offset // _BYTES_PER_FRAME
        frame_end = min(audio.frames, frame + chunk_frames)
        if frame_end <= frame:
            return
        block = mixed_pcm16(audio, frame, frame_end)
        skip = data_offset - frame * _BYTES_PER_FRAME
        take = min(len(block) - skip, last + 1 - position)
        yield block[skip : skip + take]
        position += take


def write_channel_wav(audio: MeetingAudio, handle: Any, channel: str, mask: Any = None) -> int:
    """Write one channel of the recording as a 16 kHz mono PCM16 WAV.

    ``mask`` (an ``echo_cancel.EchoMask``) silences microphone echo frames.
    """
    # MEETING AUDIO - DO NOT LOG.
    index = CHANNELS.index(channel)
    handle.write(wav_header(audio.frames))
    written = 0
    for segment in audio.iter_segments():
        if segment.info.start > written:
            handle.write(bytes((segment.info.start - written) * _BYTES_PER_FRAME))
            written = segment.info.start
        data = segment.data[index]
        if mask is not None:
            data = mask.apply(data, segment.info.start)
        data = data.astype("<i2")
        handle.write(data.tobytes())
        written += data.size
    if written < audio.frames:
        handle.write(bytes((audio.frames - written) * _BYTES_PER_FRAME))
    return audio.frames


# --------------------------------------------------------------------------- #
# Markdown export
# --------------------------------------------------------------------------- #


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


# Drafted section headings, matching the Notes view.
SECTION_HEADINGS = {
    "summary": "Summary", "topics": "Topics", "decisions": "Decisions", "action_items": "Action items",
}


def _item_suffix(item: dict[str, Any], names: dict[str, str]) -> str:
    # MEETING DATA - DO NOT LOG (names).
    parts = []
    owner = item.get("owner_speaker_id")
    if isinstance(owner, str) and owner in names:
        parts.append(names[owner])
    at = item.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        parts.append(_clock(at))
    return f" ({', '.join(parts)})" if parts else ""


def _section_lines(value: Any, names: dict[str, str] | None = None) -> list[str]:
    # MEETING DATA - DO NOT LOG.
    names = names or {}
    if isinstance(value, str):
        value = render_note_text(value, names)
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        lines: list[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                lines.append(f"- {render_note_text(item.strip(), names)}")
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content") or ""
                if not isinstance(text, str) or not text.strip():
                    continue
                text = render_note_text(text, names)
                if item.get("heading") is True:
                    # A topic title inside the Topics section.
                    if lines:
                        lines.append("")
                    lines.append(f"### {text.strip()}{_item_suffix(item, names)}")
                    lines.append("")
                    continue
                changed = " (changed later)" if item.get("changed") is True else ""
                lines.append(f"- {text.strip()}{_item_suffix(item, names)}{changed}")
        return lines
    return []


def export_markdown(record: dict[str, Any]) -> str:
    """The meeting as Markdown: title, notes, drafted sections, transcript."""
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    payload = payload_from_record(record, provisional=record.get("state") != "ready")
    names = speaker_names(payload.speakers)
    note_names = notes_speaker_names(record)
    title = (record.get("title") or "").strip() or "Meeting"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(record["created_at"]) / 1000))
    lines = [f"# {title}", "", f"{when}, {_clock((record.get('duration_ms') or 0) / 1000)}", ""]
    notes = (record.get("notes") or "").strip()
    if notes:
        lines += ["## Notes", "", notes, ""]
    for section in record.get("sections") or []:
        if not isinstance(section, dict):
            continue
        heading = section.get("title") or SECTION_HEADINGS.get(section.get("id"))
        body = _section_lines(section.get("items", section.get("content")), note_names)
        if isinstance(heading, str) and heading.strip() and body:
            lines += [f"## {heading.strip()}", "", *body, ""]
    lines += ["## Transcript", ""]
    for turn in payload.turns:
        text = turn.text.strip()
        if not text:
            continue
        lines += [f"**{names.get(turn.speaker_id, turn.speaker_id)}** [{_clock(turn.start)}]", text, ""]
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "WAV_HEADER_BYTES", "export_markdown", "has_speech", "iter_wav_bytes", "live_payload", "merge_record",
    "mixed_pcm16", "notes_speaker_names", "payload_from_record", "public_meeting", "split_stored_speakers",
    "is_merge_record", "is_retired_record", "retired_record", "speaker_from_retired",
    "stored_speakers", "undo_from_record", "wav_header", "wav_size", "write_channel_wav",
]
