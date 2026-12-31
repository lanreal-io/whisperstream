"""Timed words from decoded windows, seam resolution and speaker alignment.

Pure logic with no I/O. Meeting audio is decoded in committed overlapping
windows (see ``chunking.CHUNK_DURATION_SECONDS``). Each window's token
timestamps are relative to the window, so they are offset by the window start,
grouped into words at ``▁`` subword markers, and validated; a window whose
alignment is missing or invalid falls back to evenly spaced words. Where two
windows of the same channel overlap, each word is kept only from the window
whose centre is nearest it. Finally, each word is assigned to the diarization
turn it overlaps most (or the nearest turn), and the words of all channels are
grouped into turns in conversation order (``group_turns_across_channels``).

These functions carry transcript content: never log their text.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from whisperstream.meetings.model import COMPUTER, MIC, SpeakerSpan, TimedWord, Turn
from whisperstream.stt_contracts import DetailedTranscriptionResult

WORD_MARKER = "▁"
# Upper bound for the last token's length when the engine supplies no
# durations, so a final word never stretches across trailing silence.
MAX_FALLBACK_TOKEN_SECONDS = 0.6


@dataclass(frozen=True, slots=True)
class DecodedWindow:
    """Absolute-time words decoded from one window of one channel."""

    start: float
    end: float
    channel: str
    words: tuple[TimedWord, ...]

    @property
    def centre(self) -> float:
        return (self.start + self.end) / 2

    def covers(self, t: float) -> bool:
        return self.start <= t <= self.end


# ---------------------------------------------------------------- timed words


def _alignment_is_valid(result: DetailedTranscriptionResult, duration: float) -> bool:
    tokens, times, durations = result.tokens, result.timestamps, result.durations
    if not tokens or times is None or len(tokens) != len(times):
        return False
    if durations is not None and len(durations) != len(times):
        return False
    if not all(math.isfinite(t) and 0 <= t < duration for t in times):
        return False
    if any(a > b for a, b in zip(times, times[1:])):
        return False
    if durations is not None and not all(
        math.isfinite(d) and d >= 0 and t + d <= duration for t, d in zip(times, durations)
    ):
        return False
    joined = " ".join("".join(tokens).replace(WORD_MARKER, " ").split())
    return joined == " ".join(result.text.split())


def _even_words(text: str, start: float, duration: float, channel: str) -> tuple[TimedWord, ...]:
    parts = text.split()
    if not parts:
        return ()
    step = duration / len(parts)
    return tuple(
        TimedWord(part, start + i * step, start + (i + 1) * step, channel)
        for i, part in enumerate(parts)
    )


def timed_words_from_result(
    result: DetailedTranscriptionResult,
    *,
    window_start: float,
    window_duration: float,
    channel: str,
) -> tuple[TimedWord, ...]:
    """Build absolute-time words from one window's decode.

    Falls back to even spacing over the window when token alignment is absent
    or fails validation (the same checks as the supervised STT manager).
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    if not result.text.strip():
        return ()
    if not _alignment_is_valid(result, window_duration):
        return _even_words(result.text, window_start, window_duration, channel)

    tokens = result.tokens or ()
    times = result.timestamps or ()
    durations = result.durations

    # Group token indices into words.
    groups: list[list[int]] = []
    for i, token in enumerate(tokens):
        starts_word = token.startswith(WORD_MARKER) or token.startswith(" ")
        if starts_word or not groups:
            if token.strip(WORD_MARKER + " ") == "" and not groups:
                continue
            groups.append([i])
        else:
            groups[-1].append(i)

    words: list[TimedWord] = []
    for g, indices in enumerate(groups):
        text = "".join(tokens[i] for i in indices).replace(WORD_MARKER, " ").strip()
        if not text:
            continue
        first, last = indices[0], indices[-1]
        start = times[first]
        if durations is not None:
            end = max(times[i] + durations[i] for i in indices)
        elif last + 1 < len(times):
            end = times[last + 1]
        else:
            end = min(window_duration, times[last] + MAX_FALLBACK_TOKEN_SECONDS)
        end = max(end, start)
        words.append(TimedWord(text, window_start + start, window_start + end, channel))
    return tuple(words)


# ---------------------------------------------------------------- seams


def merge_window_words(windows: Iterable[DecodedWindow]) -> list[TimedWord]:
    """Drop overlap duplicates, keeping each word from its nearest-centred window.

    Only windows of the same channel compete. Ties go to the earlier window.
    Returns words from every channel ordered by start time.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    ordered = sorted(windows, key=lambda win: (win.channel, win.start, win.end))
    kept: list[TimedWord] = []
    for i, window in enumerate(ordered):
        rivals = [
            (j, other)
            for j, other in enumerate(ordered)
            if j != i and other.channel == window.channel
        ]
        for word in window.words:
            m = word.midpoint
            own = abs(m - window.centre)
            beaten = False
            for j, other in rivals:
                if not other.covers(m):
                    continue
                theirs = abs(m - other.centre)
                if theirs < own or (theirs == own and j < i):
                    beaten = True
                    break
            if not beaten:
                kept.append(word)
    kept.sort(key=lambda word: (word.start, word.end))
    return kept


# ---------------------------------------------------------------- alignment


def _speaker_for_word(word: TimedWord, turns: Sequence[SpeakerSpan]) -> str:
    best: tuple[float, float, float] | None = None
    best_id = turns[0].speaker_id
    m = word.midpoint
    for turn in turns:
        overlap = max(0.0, min(word.end, turn.end) - max(word.start, turn.start))
        if m < turn.start:
            distance = turn.start - m
        elif m > turn.end:
            distance = m - turn.end
        else:
            distance = 0.0
        # Greatest overlap, then nearest, then earliest turn.
        key = (-overlap, distance, turn.start)
        if best is None or key < best:
            best = key
            best_id = turn.speaker_id
    return best_id


def group_words_into_turns(
    words: Sequence[TimedWord], speaker_ids: Sequence[str]
) -> tuple[Turn, ...]:
    """Group consecutive words sharing a speaker into turns (words in order)."""
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    if len(words) != len(speaker_ids):
        raise ValueError("one speaker id is required per word")
    turns: list[Turn] = []
    current_id: str | None = None
    current: list[TimedWord] = []

    def flush() -> None:
        if current and current_id is not None:
            turns.append(
                Turn(current_id, current[0].start, max(w.end for w in current), tuple(current))
            )

    for word, speaker_id in zip(words, speaker_ids):
        if speaker_id != current_id:
            flush()
            current_id, current = speaker_id, []
        current.append(word)
    flush()
    return tuple(turns)


def _sorted(words: Iterable[TimedWord]) -> list[TimedWord]:
    return sorted(words, key=lambda word: (word.start, word.end))


def _group_by(words: Iterable[TimedWord], key: Callable[[TimedWord], str]) -> tuple[Turn, ...]:
    ordered = _sorted(words)
    return group_words_into_turns(ordered, [key(word) for word in ordered])


# A channel's turn also ends when that channel fell silent for at least
# TURN_GAP_S and the other channels spoke for at least TURN_FLOOR_S of that
# silence: the floor passed to someone else and came back. See
# group_turns_across_channels.
TURN_GAP_S = 1.0
TURN_FLOOR_S = 0.5


def _word_order(word: TimedWord) -> tuple[float, float, str]:
    return (word.start, word.end, word.channel)


def group_turns_across_channels(
    words: Iterable[TimedWord], speaker: Callable[[TimedWord], str]
) -> tuple[Turn, ...]:
    """Group a meeting's words into turns in conversation order.

    Each channel keeps one open turn. A word starts a new turn on its channel
    when its speaker differs from the open turn's, or when its channel was
    silent for at least ``TURN_GAP_S`` since the open turn's latest end and
    the other channels' words cover at least ``TURN_FLOOR_S`` of that silence.
    Interleaved words without such a hand-over (crosstalk, a short reply over
    a long turn) keep each channel's turn whole. Turns are then ordered by
    their first word, and adjacent turns with the same speaker are joined, so
    scattered loudspeaker bleed on the microphone stays one turn. The frontend
    applies the same rule (``groupTurnsAcrossChannels`` in meetingFormat.ts);
    tests/fixtures/meeting_turn_grouping.json holds the shared cases.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    ordered = sorted(words, key=_word_order)
    # Per channel: the other channels' speech as disjoint (start, end)
    # intervals in time order, and a pointer to the first one that can still
    # overlap a silence. A channel's silence start only grows, so the pointer
    # only moves forward and the whole pass stays linear.
    others: dict[str, list[tuple[float, float]]] = {}
    for channel in {word.channel for word in ordered}:
        merged: list[tuple[float, float]] = []
        for word in ordered:
            if word.channel == channel or word.end <= word.start:
                continue
            if merged and word.start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], word.end))
            else:
                merged.append((word.start, word.end))
        others[channel] = merged
    first_live = dict.fromkeys(others, 0)

    def others_cover(channel: str, lo: float, hi: float) -> float:
        """Time in [lo, hi] when another channel was speaking."""
        spans, i = others[channel], first_live[channel]
        while i < len(spans) and spans[i][1] <= lo:
            i += 1
        first_live[channel] = i
        covered = 0.0
        while i < len(spans) and spans[i][0] < hi:
            covered += min(spans[i][1], hi) - max(spans[i][0], lo)
            i += 1
        return covered

    turns: list[list] = []          # [speaker_id, words, end]
    open_turn: dict[str, list] = {}
    for word in ordered:
        speaker_id = speaker(word)
        current = open_turn.get(word.channel)
        if (
            current is None
            or current[0] != speaker_id
            or (
                word.start - current[2] >= TURN_GAP_S
                and others_cover(word.channel, current[2], word.start) >= TURN_FLOOR_S
            )
        ):
            current = [speaker_id, [], word.end]
            open_turn[word.channel] = current
            turns.append(current)
        current[1].append(word)
        current[2] = max(current[2], word.end)

    joined: list[list] = []
    for turn in turns:
        if joined and joined[-1][0] == turn[0]:
            joined[-1][1].extend(turn[1])
            joined[-1][2] = max(joined[-1][2], turn[2])
        else:
            joined.append(turn)
    result = []
    for speaker_id, items, end in joined:
        items.sort(key=_word_order)  # once per turn, not once per join
        result.append(Turn(speaker_id, items[0].start, end, tuple(items)))
    return tuple(result)


def provisional_turns_by_channel(words: Iterable[TimedWord]) -> tuple[Turn, ...]:
    """Live turns before the speaker pass: the speaker id is the channel."""
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    return _group_by(words, lambda word: word.channel)


def live_view_turns(
    words: Iterable[TimedWord], spans: dict[str, Sequence[SpeakerSpan]]
) -> tuple[Turn, ...]:
    """The live view's turns while speakers stream in during recording.

    A word the channel's streamed turns have reached (midpoint at or before
    the end of its latest turn) takes the speaker it overlaps most, as in the
    final alignment; newer words keep the channel as a provisional speaker
    ("not identified yet"). Turns follow the conversation as in the final
    transcript (``group_turns_across_channels``). Without spans this is
    ``provisional_turns_by_channel``. The frontend applies the same rule
    (``liveSpeakerTurns``).
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    by_channel = {
        channel: sorted(items, key=lambda span: (span.start, span.end))
        for channel, items in spans.items() if items
    }
    if not by_channel:
        return provisional_turns_by_channel(words)
    until = {channel: max(span.end for span in items) for channel, items in by_channel.items()}

    def speaker(word: TimedWord) -> str:
        if word.channel in until and word.midpoint <= until[word.channel]:
            return _speaker_for_word(word, by_channel[word.channel])
        return word.channel

    return group_turns_across_channels(words, speaker)


def align_words_to_speakers(
    words: Iterable[TimedWord], diarization: Sequence[SpeakerSpan]
) -> tuple[Turn, ...]:
    """Attribute words to diarized speakers and group them into turns.

    With no diarization turns, falls back to channel speakers.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    if not diarization:
        return provisional_turns_by_channel(words)
    turns = sorted(diarization, key=lambda turn: (turn.start, turn.end))
    return _group_by(words, lambda word: _speaker_for_word(word, turns))


# ---------------------------------------------------------------- bleed


def _bleed_key(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def drop_bleed_words(
    words: Iterable[TimedWord], *, max_lag: float = 0.6, lead: float = 0.15
) -> list[TimedWord]:
    """Drop microphone words that are speaker bleed of computer audio.

    With loudspeakers, the microphone hears the computer audio a little later
    (about 160 ms on the owner's setup), so both channels transcribe the same
    word. A microphone word is bleed when a computer word with the same text
    starts between ``lead`` seconds after and ``max_lag`` seconds before it.
    Returns the remaining words ordered by time.
    """
    # ============================================================================
    # TRANSCRIPT DATA - DO NOT LOG
    # MAKE SURE you do not log transcript data anywhere. If you add a new function
    # that receives, returns, or passes transcript text, COPY this banner to it.
    # ============================================================================
    ordered = _sorted(words)
    computer = [w for w in ordered if w.channel == COMPUTER]
    starts = [w.start for w in computer]
    kept: list[TimedWord] = []
    for word in ordered:
        if word.channel == MIC:
            key = _bleed_key(word.text)
            lo = bisect.bisect_left(starts, word.start - max_lag)
            hi = bisect.bisect_right(starts, word.start + lead)
            if key and any(_bleed_key(c.text) == key for c in computer[lo:hi]):
                continue
        kept.append(word)
    return kept

