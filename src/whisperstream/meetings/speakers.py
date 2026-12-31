"""Speaker operations on a meeting payload.

Every operation is pure and returns a new ``MeetingPayload``. Speaker ids are
stable; names live only on ``Speaker.display_name``.

- Rename is global and allowed while labels are provisional.
- Merge relabels the source's turns to the target and returns an undo record.
- Reassignment moves a single turn; word assignment moves a range of words
  inside one turn, splitting it.
- A turn's text can be edited freely: words that still match keep their
  times, changed words share the span they replace by length, and the turn
  keeps its start and end.
- Name carry-over gives each live name to the final speaker it overlaps most;
  when several names claim one final speaker, the one with most overlap wins.
- "You" labels the microphone speaker only when one diarized speaker dominates
  the microphone channel's speech.

Display names are user content: never log them.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from whisperstream.meetings.model import MIC, MeetingPayload, Speaker, TimedWord, Turn

YOU_LABEL = "You"
_TOKEN = re.compile(r"\S+")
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


@dataclass(frozen=True, slots=True)
class WordRange:
    """Where a range of words sits after an edit: a turn and inclusive word offsets."""

    turn_index: int
    first_word: int
    last_word: int


def _span(speaker_id: str, words: Sequence, start: float | None = None,
          end: float | None = None) -> Turn:
    return Turn(
        speaker_id=speaker_id,
        start=words[0].start if start is None else start,
        end=words[-1].end if end is None else end,
        words=tuple(words),
    )


def _word_key(word: TimedWord) -> tuple[float, float, str]:
    return (word.start, word.end, word.channel)


def _joinable(first: Turn, second: Turn, speaker_id: str) -> bool:
    """Whether two neighbouring rows can become one row of ``speaker_id``.

    Rows from different channels can overlap in time. Joining those would put
    the second row's words after later words of the first, so they stay apart
    (two rows with the same speaker) to keep each row in time order.
    """
    return (
        first.speaker_id == speaker_id == second.speaker_id
        and _word_key(first.words[-1]) <= _word_key(second.words[0])
    )


def _joined(first: Turn, second: Turn) -> Turn:
    return Turn(first.speaker_id, first.start, max(first.end, second.end), first.words + second.words)


def assign_words(
    payload: MeetingPayload, turn_index: int, first_word: int, last_word: int, speaker_id: str
) -> tuple[MeetingPayload, WordRange]:
    """Give words ``first_word..last_word`` of one turn to ``speaker_id``.

    The turn splits into up to three turns (before, moved, after). The moved
    words then join an adjacent turn of the same speaker, so giving them back
    to the original speaker restores the original turn. Returns the new payload
    and where the moved words now sit, which is what an Undo sends back.
    """
    # MEETING DATA - DO NOT LOG.
    if not 0 <= turn_index < len(payload.turns):
        raise IndexError(turn_index)
    payload.speaker(speaker_id)
    turn = payload.turns[turn_index]
    if not 0 <= first_word <= last_word < len(turn.words):
        raise IndexError(first_word)
    before = turn.words[:first_word]
    moved = turn.words[first_word:last_word + 1]
    after = turn.words[last_word + 1:]
    pieces: list[Turn] = []
    if before:
        pieces.append(_span(turn.speaker_id, before, start=turn.start))
    moved_at = turn_index + len(pieces)
    pieces.append(_span(
        speaker_id, moved,
        start=turn.start if not before else None,
        end=turn.end if not after else None,
    ))
    if after:
        pieces.append(_span(turn.speaker_id, after, end=turn.end))
    turns = [*payload.turns[:turn_index], *pieces, *payload.turns[turn_index + 1:]]

    offset = 0
    if moved_at > 0 and _joinable(turns[moved_at - 1], turns[moved_at], speaker_id):
        prev = turns[moved_at - 1]
        offset = len(prev.words)
        turns[moved_at - 1:moved_at + 1] = [_joined(prev, turns[moved_at])]
        moved_at -= 1
    if moved_at + 1 < len(turns) and _joinable(turns[moved_at], turns[moved_at + 1], speaker_id):
        turns[moved_at:moved_at + 2] = [_joined(turns[moved_at], turns[moved_at + 1])]
    where = WordRange(moved_at, offset, offset + len(moved) - 1)
    return replace(payload, turns=tuple(turns)), where


def replace_words(
    payload: MeetingPayload,
    turn_index: int,
    first_word: int,
    last_word: int,
    text: str | None = None,
    words: Sequence[TimedWord] | None = None,
) -> tuple[MeetingPayload, WordRange, tuple[TimedWord, ...]]:
    """Replace words ``first_word..last_word`` of one turn.

    Give either ``text`` or exact ``words``. Typed text is split on whitespace
    and the new words share the replaced range's time span, sliced by length,
    so one word can become two and two can become one. ``last_word`` may be
    ``first_word - 1`` to insert at ``first_word`` (how Undo restores deleted
    words). Empty text deletes the range. A turn can't lose all its words.
    Returns the new payload, where the new words sit, and the replaced words,
    which an Undo sends back as ``words``.
    """
    # MEETING DATA - DO NOT LOG.
    if not 0 <= turn_index < len(payload.turns):
        raise IndexError(turn_index)
    turn = payload.turns[turn_index]
    if not (0 <= first_word <= len(turn.words) and first_word - 1 <= last_word < len(turn.words)):
        raise IndexError(first_word)
    old = turn.words[first_word:last_word + 1]
    if words is None:
        tokens = (text or "").split()
        if old:
            start, end, channel = old[0].start, old[-1].end, old[0].channel
        else:
            neighbour = turn.words[first_word - 1] if first_word > 0 else turn.words[first_word]
            at = neighbour.end if first_word > 0 else neighbour.start
            start, end, channel = at, at, neighbour.channel
        new = _shared_span(tokens, start, end, channel)
    else:
        new = list(words)
    kept = (*turn.words[:first_word], *new, *turn.words[last_word + 1:])
    if not kept:
        raise ValueError("empty_turn")
    edited = Turn(turn.speaker_id, turn.start, turn.end, kept)
    turns = (*payload.turns[:turn_index], edited, *payload.turns[turn_index + 1:])
    where = WordRange(turn_index, first_word, first_word + len(new) - 1)
    return replace(payload, turns=turns), where, tuple(old)


def _shared_span(tokens: Sequence[str], start: float, end: float, channel: str) -> list[TimedWord]:
    """Words for ``tokens`` sharing ``start..end`` by character length."""
    weights = [max(len(t), 1) for t in tokens]
    total = sum(weights) or 1
    new: list[TimedWord] = []
    cursor = start
    for token, weight in zip(tokens, weights):
        nxt = cursor + (end - start) * weight / total
        new.append(TimedWord(token, round(cursor, 3), round(nxt, 3), channel))
        cursor = nxt
    if new:
        new[-1] = replace(new[-1], end=end)
    return new


def align_text(turn: Turn, text: str) -> tuple[TimedWord, ...]:
    """Timed words for a turn whose text was edited to ``text``.

    The text is split on whitespace and compared with the turn's words. Words
    that still match keep their exact times. A run of changed words shares
    the time of the words it replaces by length; inserted words share the gap
    between their neighbours. Words stay in time order.
    """
    # MEETING DATA - DO NOT LOG.
    tokens = text.split()
    old = turn.words
    matcher = difflib.SequenceMatcher(None, [w.text for w in old], tokens, autojunk=False)
    new: list[TimedWord] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            new.extend(old[i1:i2])
        elif tag in ("replace", "insert"):
            if i2 > i1:
                start, end, channel = old[i1].start, old[i2 - 1].end, old[i1].channel
            else:
                before = new[-1] if new else None
                after = old[i1] if i1 < len(old) else None
                start = before.end if before else min(turn.start, after.start) if after else turn.start
                end = max(after.start if after else turn.end, start)
                channel = (before or after).channel if (before or after) else "mic"
            new.extend(_shared_span(tokens[j1:j2], start, end, channel))
    return tuple(new)


def edit_turn_text(
    payload: MeetingPayload, turn_index: int, text: str
) -> tuple[MeetingPayload, tuple[TimedWord, ...]]:
    """Replace one turn's text, keeping its start, end and matching word times.

    Returns the new payload and the turn's previous words, which an Undo sends
    back. A turn can't lose all its words.
    """
    # MEETING DATA - DO NOT LOG.
    if not 0 <= turn_index < len(payload.turns):
        raise IndexError(turn_index)
    turn = payload.turns[turn_index]
    words = align_text(turn, text)
    if not words:
        raise ValueError("empty_turn")
    edited = Turn(turn.speaker_id, turn.start, turn.end, words)
    turns = (*payload.turns[:turn_index], edited, *payload.turns[turn_index + 1:])
    return replace(payload, turns=turns), turn.words


def words_at(text: str, start: int, end: int) -> tuple[int, int]:
    """Inclusive word indices of ``text`` that a split at ``start..end`` moves.

    Words are ``text`` split on whitespace. A selection (``end > start``)
    moves the words it touches. A cursor (``end == start``) moves the words
    from the cursor to the end; a cursor inside a word moves that word too.
    """
    spans = [(m.start(), m.end()) for m in _TOKEN.finditer(text)]
    lo, hi = min(start, end), max(start, end)
    if lo == hi:
        first = next((i for i, (_s, e) in enumerate(spans) if e > lo), None)
        if first is None:
            raise ValueError("nothing_to_split")
        return first, len(spans) - 1
    hit = [i for i, (s, e) in enumerate(spans) if s < hi and e > lo]
    if not hit:
        raise ValueError("nothing_to_split")
    return hit[0], hit[-1]


def next_speaker_id(used_ids: Iterable[str]) -> str:
    """A fresh final speaker id (``sN``) above every id already used."""
    highest = 0
    for speaker_id in used_ids:
        if len(speaker_id) > 1 and speaker_id[0] == "s" and speaker_id[1:].isdigit():
            highest = max(highest, int(speaker_id[1:]))
    return f"s{highest + 1}"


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
