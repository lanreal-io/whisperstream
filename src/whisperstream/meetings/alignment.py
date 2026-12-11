"""Timed words from decoded windows, seam resolution and speaker alignment.

Pure logic with no I/O. Meeting audio is decoded in committed overlapping
windows (see ``chunking.CHUNK_DURATION_SECONDS``). Each window's token
timestamps are relative to the window, so they are offset by the window start,
grouped into words at ``▁`` subword markers, and validated; a window whose
alignment is missing or invalid falls back to evenly spaced words. Where two
windows of the same channel overlap, each word is kept only from the window
whose centre is nearest it. Finally, each word is assigned to the diarization
turn it overlaps most (or the nearest turn) and consecutive words with one
speaker are grouped into turns.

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
    ("not identified yet"). As in the final transcript, turns are grouped
    within each channel and then ordered by time: grouping across channels
    would split interleaved microphone and computer words (crosstalk,
    loudspeaker bleed) into one-word turns. Without spans this is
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

    by_word_channel: dict[str, list[TimedWord]] = {}
    for word in words:
        by_word_channel.setdefault(word.channel, []).append(word)
    turns = [turn for items in by_word_channel.values() for turn in _group_by(items, speaker)]
    return tuple(sorted(turns, key=lambda turn: (turn.start, turn.end)))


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

