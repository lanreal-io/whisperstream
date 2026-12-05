"""Speaker operations on a meeting payload.

Every operation is pure and returns a new ``MeetingPayload``. Speaker ids are
stable; names live only on ``Speaker.display_name``.

- Rename is global and allowed while labels are provisional.
- Merge relabels the source's turns to the target and returns an undo record.
- Reassignment moves a single turn.
- Name carry-over gives each live name to the final speaker it overlaps most;
  when several names claim one final speaker, the one with most overlap wins.
- "You" labels the microphone speaker only when one diarized speaker dominates
  the microphone channel's speech.

Display names are user content: never log them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from whisperstream.meetings.model import MIC, MeetingPayload, Speaker, Turn

YOU_LABEL = "You"
# Share of microphone speech one speaker must hold to be labelled You. Below
# it the microphone is treated as shared (several people in the room).
YOU_DOMINANCE = 0.8


@dataclass(frozen=True, slots=True)
class MergeUndo:
    """Everything needed to reverse one merge."""

    source: Speaker
    source_index: int
    target_id: str
    target_name_before: str | None
    target_name_after: str | None
    turn_indices: tuple[int, ...]


def _clean_name(name: str | None) -> str | None:
    if name is None:
        return None
    cleaned = " ".join(name.split())
    return cleaned or None


def _replace_speaker(payload: MeetingPayload, speaker: Speaker) -> MeetingPayload:
    return replace(
        payload,
        speakers=tuple(speaker if s.id == speaker.id else s for s in payload.speakers),
    )


def rename_speaker(payload: MeetingPayload, speaker_id: str, name: str | None) -> MeetingPayload:
    """Rename a speaker everywhere; a blank name clears it."""
    current = payload.speaker(speaker_id)
    return _replace_speaker(payload, replace(current, display_name=_clean_name(name)))


def merge_speakers(
    payload: MeetingPayload, *, source_id: str, target_id: str
) -> tuple[MeetingPayload, MergeUndo]:
    """Fold ``source_id`` into ``target_id``. An unnamed target adopts the source name."""
    if source_id == target_id:
        raise ValueError("cannot merge a speaker into itself")
    source = payload.speaker(source_id)
    target = payload.speaker(target_id)
    source_index = next(i for i, s in enumerate(payload.speakers) if s.id == source_id)
    moved = tuple(i for i, t in enumerate(payload.turns) if t.speaker_id == source_id)
    new_name = target.display_name or source.display_name
    speakers = tuple(
        replace(s, display_name=new_name) if s.id == target_id else s
        for s in payload.speakers
        if s.id != source_id
    )
    turns = tuple(
        replace(t, speaker_id=target_id) if i in moved else t
        for i, t in enumerate(payload.turns)
    )
    undo = MergeUndo(
        source=source,
        source_index=source_index,
        target_id=target_id,
        target_name_before=target.display_name,
        target_name_after=new_name,
        turn_indices=moved,
    )
    return MeetingPayload(speakers=speakers, turns=turns), undo


def undo_merge(payload: MeetingPayload, undo: MergeUndo) -> MeetingPayload:
    """Reverse a merge. Raises ``ValueError`` if later edits make that unsafe."""
    if payload.has_speaker(undo.source.id):
        raise ValueError("merged speaker already exists")
    target = payload.speaker(undo.target_id)
    for i in undo.turn_indices:
        if i >= len(payload.turns) or payload.turns[i].speaker_id != undo.target_id:
            raise ValueError("turns changed since the merge")
    # Revert an adopted name only if the user has not renamed the target since.
    target_name = (
        undo.target_name_before
        if target.display_name == undo.target_name_after
        else target.display_name
    )
    speakers = [
        replace(s, display_name=target_name) if s.id == undo.target_id else s
        for s in payload.speakers
    ]
    speakers.insert(min(undo.source_index, len(speakers)), undo.source)
    moved = set(undo.turn_indices)
    turns = tuple(
        replace(t, speaker_id=undo.source.id) if i in moved else t
        for i, t in enumerate(payload.turns)
    )
    return MeetingPayload(speakers=tuple(speakers), turns=turns)


def reassign_turn(payload: MeetingPayload, turn_index: int, speaker_id: str) -> MeetingPayload:
    """Move one turn to another existing speaker."""
    if not 0 <= turn_index < len(payload.turns):
        raise IndexError(turn_index)
    payload.speaker(speaker_id)
    turns = list(payload.turns)
    turns[turn_index] = replace(turns[turn_index], speaker_id=speaker_id)
    return replace(payload, turns=tuple(turns))


# ---------------------------------------------------------------- final pass


def _overlap(a: Iterable[Turn], b: Iterable[Turn]) -> float:
    b = list(b)
    total = 0.0
    for x in a:
        for y in b:
            total += max(0.0, min(x.end, y.end) - max(x.start, y.start))
    return total


def carry_over_names(live: MeetingPayload, final: MeetingPayload) -> MeetingPayload:
    """Move live names onto final speakers by greatest overlapping speech.

    Final speakers are no longer provisional. A live name whose best final
    speaker is claimed by a name with more overlap is dropped, not moved.
    """
    by_speaker: dict[str, list[Turn]] = {}
    for turn in final.turns:
        by_speaker.setdefault(turn.speaker_id, []).append(turn)

    claims: dict[str, tuple[float, int, str]] = {}
    for order, speaker in enumerate(live.speakers):
        if not speaker.display_name:
            continue
        live_turns = [t for t in live.turns if t.speaker_id == speaker.id]
        best_id, best_overlap = None, 0.0
        for final_speaker in final.speakers:
            overlap = _overlap(live_turns, by_speaker.get(final_speaker.id, ()))
            if overlap > best_overlap:
                best_id, best_overlap = final_speaker.id, overlap
        if best_id is None:
            continue
        claim = (best_overlap, -order, speaker.display_name)
        if best_id not in claims or claim > claims[best_id]:
            claims[best_id] = claim

    speakers = tuple(
        replace(
            s,
            display_name=claims[s.id][2] if s.id in claims else s.display_name,
            provisional=False,
        )
        for s in final.speakers
    )
    return replace(final, speakers=speakers)


def apply_you_label(
    payload: MeetingPayload, *, dominance: float = YOU_DOMINANCE, label: str = YOU_LABEL
) -> MeetingPayload:
    """Label the dominant microphone speaker You, if exactly one dominates.

    Microphone speech is measured from word durations on the mic channel.
    A speaker who already has a name is left alone.
    """
    mic_seconds: dict[str, float] = {}
    for turn in payload.turns:
        for word in turn.words:
            if word.channel == MIC:
                mic_seconds[turn.speaker_id] = mic_seconds.get(turn.speaker_id, 0.0) + max(
                    0.0, word.end - word.start
                )
    total = sum(mic_seconds.values())
    if total <= 0:
        return payload
    dominant = [sid for sid, seconds in mic_seconds.items() if seconds / total >= dominance]
    if len(dominant) != 1 or not payload.has_speaker(dominant[0]):
        return payload
    speaker = payload.speaker(dominant[0])
    if speaker.display_name:
        return payload
    return _replace_speaker(payload, replace(speaker, display_name=label))


# ---------------------------------------------------------------- suggestions


def suggest_names(
    query: str,
    past_names: Sequence[str],
    *,
    exclude: Iterable[str] = (),
    limit: int = 5,
) -> list[str]:
    """Suggest names from past meetings, most recent first.

    ``past_names`` is ordered most recent first. Matching is case-insensitive;
    prefix matches (of the name or any of its words) rank before substring
    matches. Duplicates, excluded names and the You label are skipped.
    """
    needle = query.strip().casefold()
    skip = {name.strip().casefold() for name in exclude} | {YOU_LABEL.casefold()}
    seen: set[str] = set()
    prefix: list[str] = []
    contains: list[str] = []
    for raw in past_names:
        name = _clean_name(raw)
        if not name:
            continue
        key = name.casefold()
        if key in seen or key in skip:
            continue
        seen.add(key)
        if not needle or any(part.startswith(needle) for part in [key, *key.split()]):
            prefix.append(name)
        elif needle in key:
            contains.append(name)
    return (prefix + contains)[: max(0, limit)]
