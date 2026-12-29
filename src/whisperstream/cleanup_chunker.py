"""Sentence-aligned chunking for incremental LLM cleanup.

Long dictations are cleaned chunk-by-chunk so each cleaned block can be pasted
as it completes (see ``main._enhance_then_inject``). Splitting happens ONLY on
sentence/paragraph boundaries, accumulating whole sentences up to a word target,
so a self-correction or list almost always stays inside one chunk and the cleanup
prompt's non-local decisions survive (validated in the round-03 spike). A small
trailing remainder folds into the previous chunk rather than becoming its own
tiny paste.

No external dependency: a regex on ``.!?`` / newlines plus word-count accumulation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

# ============================================================================
# TRANSCRIPT DATA — DO NOT LOG
# MAKE SURE you do not log transcript data anywhere. If you add a new function
# that receives, returns, or passes transcript text, COPY this banner to it.
# Use `log_transcription_event()` from whisperstream.logger for metadata only
# (char count, word count, duration, stage name). Never pass `text`,
# `transcription`, `transcript`, `processed`, or `chunk` as a logging arg.
# ============================================================================

# Split after sentence-ending punctuation followed by whitespace, or on any run
# of newlines. Keeps the punctuation attached to the sentence it ends.
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")

@dataclass(frozen=True, slots=True)
class ChunkPlan:
    """Target chunk size, whether the first chunk is capped short, and the
    length up to which a dictation is cleaned in one request."""

    target_words: int
    limit_first_chunk: bool
    # Dictations up to this many words go in one request; 0 means the chunk
    # target is also the point where splitting starts.
    whole_up_to_words: int = 0

    @property
    def split_above_words(self) -> int:
        """Word count above which a dictation is cleaned in chunks."""
        return max(self.target_words, self.whole_up_to_words)


# Production cleanup plans. Keep these values here, beside the sentence
# planner, so live dictation and development evaluators cannot silently drift
# onto different chunk boundaries. The active model selects one through
# enhancement_models.cleanup_chunk_plan until the user sets their own values.
# Standard: round 03's plan, chosen from the GPU spike, for cloud and general
# models. Fine-tuned: 150-word chunks for models trained on Whisperstream's
# cleanup task (owner decision, December 2026 chunk-size sweep: level with 300
# on quality, and Stream-1's largest chunk fits the 5 s timeout on Apple M5).
STANDARD_CHUNK_PLAN = ChunkPlan(target_words=120, limit_first_chunk=True)
# Gemini, OpenAI and Anthropic: dictations up to 300 words go in one request,
# longer ones split with the standard plan (owner decision, December 2026: one
# request was no worse on quality, finished sooner, and the first text came
# 0.15 s later on Flash-Lite and 0.5 s later on GPT-6 Luna; 99% of the owner's
# dictations are under 300 words).
CLOUD_CHUNK_PLAN = ChunkPlan(
    target_words=120, limit_first_chunk=True, whole_up_to_words=300
)
FINETUNED_CHUNK_PLAN = ChunkPlan(target_words=150, limit_first_chunk=False)
# Size of the optional shorter first chunk (enhancement_limit_first_chunk).
PRODUCTION_FIRST_TARGET_WORDS = 60


def _split_sentences(text: str) -> List[str]:
    # See TRANSCRIPT DATA banner above.
    return [part.strip() for part in _SENTENCE_BOUNDARY.split(text) if part.strip()]


def chunk_for_cleanup(
    text: str,
    *,
    target_words: int = STANDARD_CHUNK_PLAN.target_words,
    first_target_words: Optional[int] = None,
    min_tail_words: Optional[int] = None,
) -> List[str]:
    """Split *text* into sentence-aligned chunks of ~``target_words`` words.

    - Accumulates whole sentences; cuts a chunk once the running word count
      reaches the active target. Never splits mid-sentence (a single sentence
      longer than the target becomes its own chunk).
    - ``first_target_words`` (default = ``target_words``) sizes the FIRST chunk
      smaller so the first cleaned paragraph paints fast (the perceived-latency
      moment); every chunk after it uses ``target_words``.
    - A final remainder shorter than ``min_tail_words`` is appended to the
      previous chunk instead of emitted standalone. When omitted, the tail
      threshold is one third of ``target_words``.
    - Returns ``[]`` for empty/whitespace-only input, and ``[text.strip()]``
      for input with a single sentence (or no sentence boundaries).

    Re-joining the result with spaces preserves every sentence in order.
    """
    # See TRANSCRIPT DATA banner above.
    sentences = _split_sentences(text)
    if not sentences:
        return []

    first_target = first_target_words if first_target_words is not None else target_words
    # Keep the one-third tail rule (120 -> 40, 150 -> 50) while scaling with a user's
    # target. A fixed 40-word tail would otherwise swallow an entire extra
    # chunk when the configured target is small.
    tail_target = (
        min_tail_words
        if min_tail_words is not None
        else max(1, target_words // 3)
    )

    chunks: List[str] = []
    current: List[str] = []
    current_words = 0

    for sentence in sentences:
        current.append(sentence)
        current_words += len(sentence.split())
        # The first chunk cuts at first_target (small, for a fast first paint);
        # every chunk after uses the full target.
        active_target = first_target if not chunks else target_words
        if current_words >= active_target:
            chunks.append(" ".join(current))
            current = []
            current_words = 0

    if current:
        tail = " ".join(current)
        if chunks and current_words < tail_target:
            chunks[-1] = f"{chunks[-1]} {tail}"
        else:
            chunks.append(tail)

    return chunks


def production_cleanup_chunks(
    text: str,
    *,
    target_words: int = STANDARD_CHUNK_PLAN.target_words,
    limit_first_chunk: bool = STANDARD_CHUNK_PLAN.limit_first_chunk,
) -> List[str]:
    """Return the configured sentence-aligned plan used by live cleanup.

    This plans chunks only. The live pipeline separately decides whether a
    transcript is long enough to activate incremental cleanup; evaluators may
    call this for any saved transcript, where a short input correctly produces
    one chunk.
    """
    # See TRANSCRIPT DATA banner above.
    return chunk_for_cleanup(
        text,
        target_words=target_words,
        first_target_words=(
            min(PRODUCTION_FIRST_TARGET_WORDS, target_words)
            if limit_first_chunk
            else target_words
        ),
        min_tail_words=max(1, target_words // 3),
    )


_LIST_ITEM = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*\u2022])\s")


def chunk_separator(previous: str, following: str) -> str:
    """Return the text that goes between two cleaned chunks.

    Chunks are cut at sentence boundaries, so most joins continue a paragraph
    with a space. A numbered or bulleted list can cross a boundary: the next
    item goes on its own line, and prose after a list's last item starts a new
    paragraph. Text that already ends or starts with a line break is joined
    as is.
    """
    # TRANSCRIPT DATA - DO NOT LOG.
    if not previous or not following:
        return ""
    if previous[-1] in "\r\n" or following[0] in "\r\n":
        return ""
    if _LIST_ITEM.match(following):
        return "\n"
    last_line = previous.rstrip().rsplit("\n", 1)[-1]
    if _LIST_ITEM.match(last_line):
        return "\n\n"
    return " "


def join_cleaned_chunks(chunks: List[str]) -> str:
    """Join cleaned chunks the way chunked delivery pastes them."""
    # TRANSCRIPT DATA - DO NOT LOG.
    joined = ""
    for chunk in chunks:
        joined += chunk_separator(joined, chunk) + chunk
    return joined
