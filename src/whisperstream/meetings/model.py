"""Meeting domain values: timed words, speaker turns, speakers and the payload.

Pure, immutable values. Speaker identity (``Speaker.id``) is stable and stored
separately from the display name so renames and merges never rewrite turns'
identity semantics. Times are seconds from the start of the meeting recording.

These values carry transcript content: never log their text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

Channel = Literal["mic", "computer"]
MIC: Channel = "mic"
COMPUTER: Channel = "computer"


@dataclass(frozen=True, slots=True)
class TimedWord:
    """One recognized word with its time span and source channel."""

    text: str
    start: float
    end: float
    channel: str

    @property
    def midpoint(self) -> float:
        return (self.start + self.end) / 2


@dataclass(frozen=True, slots=True)
class SpeakerSpan:
    """A diarization span: who spoke when, without words.

    Speaker ids are strings here; callers convert the diarizer's integer
    labels (``diarization.SpeakerTurn.speaker``) when building spans.
    """

    speaker_id: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class Turn:
    """Consecutive words attributed to one speaker."""

    speaker_id: str
    start: float
    end: float
    words: tuple[TimedWord, ...] = ()

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)


@dataclass(frozen=True, slots=True)
class Speaker:
    """A meeting speaker. ``display_name`` is ``None`` until named."""

    id: str
    display_name: str | None = None
    provisional: bool = False


@dataclass(frozen=True, slots=True)
class MeetingPayload:
    """The speaker-labelled transcript of one meeting."""

    speakers: tuple[Speaker, ...] = ()
    turns: tuple[Turn, ...] = field(default_factory=tuple)

    def speaker(self, speaker_id: str) -> Speaker:
        for speaker in self.speakers:
            if speaker.id == speaker_id:
                return speaker
        raise KeyError(speaker_id)

    def has_speaker(self, speaker_id: str) -> bool:
        return any(speaker.id == speaker_id for speaker in self.speakers)

    def to_dict(self) -> dict[str, Any]:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        return {
            "speakers": [
                {"id": s.id, "display_name": s.display_name, "provisional": s.provisional}
                for s in self.speakers
            ],
            "turns": [
                {
                    "speaker_id": t.speaker_id,
                    "start": t.start,
                    "end": t.end,
                    "words": [
                        {"text": w.text, "start": w.start, "end": w.end, "channel": w.channel}
                        for w in t.words
                    ],
                }
                for t in self.turns
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MeetingPayload:
        # ============================================================================
        # TRANSCRIPT DATA - DO NOT LOG
        # MAKE SURE you do not log transcript data anywhere. If you add a new function
        # that receives, returns, or passes transcript text, COPY this banner to it.
        # ============================================================================
        speakers = tuple(
            Speaker(
                id=str(s["id"]),
                display_name=s.get("display_name"),
                provisional=bool(s.get("provisional", False)),
            )
            for s in data.get("speakers", ())
        )
        turns = tuple(
            Turn(
                speaker_id=str(t["speaker_id"]),
                start=float(t["start"]),
                end=float(t["end"]),
                words=tuple(
                    TimedWord(
                        text=str(w["text"]),
                        start=float(w["start"]),
                        end=float(w["end"]),
                        channel=str(w["channel"]),
                    )
                    for w in t.get("words", ())
                ),
            )
            for t in data.get("turns", ())
        )
        return cls(speakers=speakers, turns=turns)


_FINAL_ID = re.compile(r"^s(\d+)$")


def speaker_label(speaker_id: str, position: int) -> str:
    """Fallback label of an unnamed speaker.

    A final speaker's label comes from its id (``s3`` -> "Speaker 3"), never
    its position, so naming, merging or emptying one speaker never renumbers
    another. Other ids (the live channel speakers) keep their positional label
    (``position`` is zero-based). The frontend applies the same rule.
    """
    match = _FINAL_ID.match(speaker_id)
    return f"Speaker {int(match.group(1)) if match else position + 1}"


def speaker_names(speakers: tuple[Speaker, ...] | list[Speaker]) -> dict[str, str]:
    """Display names by speaker id; unnamed speakers get ``speaker_label``."""
    # MEETING DATA - DO NOT LOG (names).
    return {
        speaker.id: (speaker.display_name or "").strip() or speaker_label(speaker.id, position)
        for position, speaker in enumerate(speakers)
    }


# Drafted note text refers to people only through placeholders: the speaker
# id in braces ("{s2} will send the pricing table"). Storage keeps them; every
# surface renders them with the speaker's current name, so renames and merges
# made after drafting still show. The frontend applies the same rule.
SPEAKER_REF_RE = re.compile(r"\{([A-Za-z][A-Za-z0-9_-]{0,31})\}")


def note_speaker_names(stored: Any, extra_ids: Any = ()) -> dict[str, str]:
    """Names for rendering note placeholders, from a meeting's stored speakers.

    Active speakers get their display name or unnamed label (as the
    transcript shows them); ``extra_ids`` are speakers known only from turns
    (unnamed, after the stored ones). A merged-away speaker renders as the
    speaker it was merged into. Retired speakers are left to the label
    fallback of ``render_note_text``.
    """
    # MEETING DATA - DO NOT LOG (names).
    active: list[Speaker] = []
    merges: dict[str, str] = {}
    for item in stored or ():
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        if isinstance(item.get("merged_into"), str):
            merges[item["id"]] = item["merged_into"]
            continue
        if isinstance(item.get("retired"), dict):
            continue
        name = item.get("display_name")
        active.append(Speaker(item["id"], name if isinstance(name, str) else None))
    known = {s.id for s in active}
    for speaker_id in extra_ids:
        if speaker_id not in known and speaker_id not in merges:
            known.add(speaker_id)
            active.append(Speaker(speaker_id))
    names = speaker_names(active)
    for source in merges:
        target, seen = source, set()
        while target in merges and target not in seen:
            seen.add(target)
            target = merges[target]
        if target in names:
            names[source] = names[target]
    return names


def render_note_text(text: str, names: dict[str, str]) -> str:
    """Note text with each ``{id}`` placeholder replaced by the speaker's name.

    An id that is not a current speaker renders as its unnamed label when it
    has the final-speaker form (``s3`` -> "Speaker 3"); any other braced text
    is left as typed.
    """
    # MEETING DATA - DO NOT LOG.
    if "{" not in text:
        return text

    def name(match: re.Match[str]) -> str:
        speaker_id = match.group(1)
        if speaker_id in names:
            return names[speaker_id]
        return speaker_label(speaker_id, 0) if _FINAL_ID.match(speaker_id) else match.group(0)

    return SPEAKER_REF_RE.sub(name, text)


def speakers_for_turns(turns: tuple[Turn, ...] | list[Turn], *, provisional: bool) -> tuple[Speaker, ...]:
    """Unnamed speakers in order of first appearance in ``turns``."""
    seen: dict[str, Speaker] = {}
    for turn in turns:
        if turn.speaker_id not in seen:
            seen[turn.speaker_id] = Speaker(turn.speaker_id, None, provisional)
    return tuple(seen.values())
