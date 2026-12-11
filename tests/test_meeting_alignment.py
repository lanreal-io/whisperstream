"""Meeting word timing, seam resolution and speaker alignment (pure logic)."""

from __future__ import annotations

import pytest

from whisperstream.meetings.alignment import (
    DecodedWindow,
    align_words_to_speakers,
    group_words_into_turns,
    live_view_turns,
    merge_window_words,
    provisional_turns_by_channel,
    timed_words_from_result,
)
from whisperstream.meetings.controller import aligned_turns
from whisperstream.meetings.model import SpeakerSpan, TimedWord
from whisperstream.stt_contracts import DetailedTranscriptionResult


def w(text: str, start: float, end: float, channel: str = "mic") -> TimedWord:
    return TimedWord(text=text, start=start, end=end, channel=channel)


def texts(words) -> list[str]:
    return [word.text for word in words]


# ---------------------------------------------------------------- timed words


def test_tokens_group_into_words_offset_by_window_start():
    result = DetailedTranscriptionResult(
        text="Hello there, friend.",
        tokens=("▁Hel", "lo", "▁there", ",", "▁friend", "."),
        timestamps=(0.5, 0.7, 1.2, 1.5, 2.0, 2.4),
        durations=(0.2, 0.2, 0.3, 0.1, 0.4, 0.1),
    )

    words = timed_words_from_result(
        result, window_start=19.0, window_duration=20.0, channel="computer"
    )

    assert texts(words) == ["Hello", "there,", "friend."]
    assert [w.channel for w in words] == ["computer"] * 3
    assert words[0].start == pytest.approx(19.5)
    assert words[0].end == pytest.approx(19.9)
    assert words[1].start == pytest.approx(20.2)
    assert words[1].end == pytest.approx(20.6)
    assert words[2].start == pytest.approx(21.0)
    assert words[2].end == pytest.approx(21.5)


def test_tokens_without_durations_end_at_next_word_and_stay_in_window():
    result = DetailedTranscriptionResult(
        text="one two",
        tokens=("▁one", "▁two"),
        timestamps=(1.0, 2.0),
    )

    words = timed_words_from_result(
        result, window_start=0.0, window_duration=2.2, channel="mic"
    )

    assert texts(words) == ["one", "two"]
    assert words[0].end == pytest.approx(2.0)
    assert words[1].start == pytest.approx(2.0)
    assert 2.0 < words[1].end <= 2.2


def test_first_token_without_word_marker_still_starts_a_word():
    result = DetailedTranscriptionResult(
        text="ok then", tokens=("ok", "▁then"), timestamps=(0.1, 0.5)
    )

    words = timed_words_from_result(
        result, window_start=0.0, window_duration=1.0, channel="mic"
    )

    assert texts(words) == ["ok", "then"]


def test_missing_alignment_falls_back_to_even_spacing():
    result = DetailedTranscriptionResult(text="alpha beta gamma delta")

    words = timed_words_from_result(
        result, window_start=10.0, window_duration=8.0, channel="mic"
    )

    assert texts(words) == ["alpha", "beta", "gamma", "delta"]
    assert [(w.start, w.end) for w in words] == [
        (10.0, 12.0),
        (12.0, 14.0),
        (14.0, 16.0),
        (16.0, 18.0),
    ]


@pytest.mark.parametrize(
    "tokens,timestamps,durations",
    [
        (("▁a", "▁b"), (1.0, 0.5), None),  # not monotonic
        (("▁a", "▁b"), (1.0, 5.0), None),  # outside window
        (("▁a", "▁c"), (0.1, 0.2), None),  # tokens disagree with text
        (("▁a",), (0.1, 0.2), None),  # length mismatch
        (("▁a", "▁b"), (0.1, float("nan")), None),  # non-finite
        (("▁a", "▁b"), (0.1, 0.2), (0.1, 9.0)),  # duration past window
    ],
)
def test_invalid_alignment_falls_back_to_even_spacing(tokens, timestamps, durations):
    result = DetailedTranscriptionResult(
        text="a b", tokens=tokens, timestamps=timestamps, durations=durations
    )

    words = timed_words_from_result(
        result, window_start=0.0, window_duration=2.0, channel="mic"
    )

    assert [(w.text, w.start, w.end) for w in words] == [
        ("a", 0.0, 1.0),
        ("b", 1.0, 2.0),
    ]


def test_empty_text_yields_no_words():
    result = DetailedTranscriptionResult(text="  ")
    assert timed_words_from_result(
        result, window_start=0.0, window_duration=20.0, channel="mic"
    ) == ()


# ---------------------------------------------------------------- seams


def test_seam_keeps_each_overlap_word_from_the_window_nearest_its_centre():
    # Windows [0, 20] and [19, 39]: overlap 19-20, centres 10 and 29.
    first = DecodedWindow(
        start=0.0,
        end=20.0,
        channel="mic",
        words=(w("before", 18.0, 18.5), w("seam", 19.2, 19.5), w("cut", 19.7, 19.95)),
    )
    second = DecodedWindow(
        start=19.0,
        end=39.0,
        channel="mic",
        words=(w("seem", 19.25, 19.5), w("cut", 19.7, 20.0), w("after", 20.5, 21.0)),
    )

    merged = merge_window_words([second, first])

    # Equal-length windows split the overlap at its midpoint (19.5): words
    # centred before it come from the first window, after it from the second.
    assert texts(merged) == ["before", "seam", "cut", "after"]


def test_seam_resolution_is_per_channel():
    mic = DecodedWindow(
        start=0.0, end=20.0, channel="mic", words=(w("mine", 19.6, 19.9, "mic"),)
    )
    computer = DecodedWindow(
        start=19.0,
        end=39.0,
        channel="computer",
        words=(w("theirs", 19.6, 19.9, "computer"),),
    )

    merged = merge_window_words([mic, computer])

    assert sorted(texts(merged)) == ["mine", "theirs"]


def test_short_tail_window_wins_words_near_its_centre():
    full = DecodedWindow(
        start=19.0, end=39.0, channel="mic", words=(w("x", 38.4, 38.6),)
    )
    tail = DecodedWindow(
        start=38.0, end=41.0, channel="mic", words=(w("y", 38.4, 38.6),)
    )

    assert texts(merge_window_words([full, tail])) == ["y"]


# ---------------------------------------------------------------- alignment


def test_word_goes_to_turn_with_greatest_overlap():
    turns = [SpeakerSpan("A", 0.0, 1.2), SpeakerSpan("B", 1.2, 3.0)]
    words = [w("hi", 0.0, 0.5), w("straddle", 1.0, 1.6), w("yo", 2.0, 2.5)]

    result = align_words_to_speakers(words, turns)

    assert [(t.speaker_id, texts(t.words)) for t in result] == [
        ("A", ["hi"]),
        ("B", ["straddle", "yo"]),
    ]


def test_overlap_tie_goes_to_earlier_turn():
    turns = [SpeakerSpan("B", 1.0, 3.0), SpeakerSpan("A", 0.0, 1.0)]
    words = [w("even", 0.5, 1.5)]

    result = align_words_to_speakers(words, turns)

    assert [t.speaker_id for t in result] == ["A"]


def test_overlapping_diarization_turns_pick_greatest_overlap():
    turns = [SpeakerSpan("A", 0.0, 2.0), SpeakerSpan("B", 1.5, 4.0)]
    words = [w("late", 1.6, 2.4)]

    assert [t.speaker_id for t in align_words_to_speakers(words, turns)] == ["B"]


def test_word_without_overlap_goes_to_nearest_turn():
    turns = [SpeakerSpan("A", 0.0, 1.0), SpeakerSpan("B", 3.0, 4.0)]
    words = [w("near-a", 1.2, 1.4), w("near-b", 2.6, 2.8)]

    result = align_words_to_speakers(words, turns)

    assert [(t.speaker_id, texts(t.words)) for t in result] == [
        ("A", ["near-a"]),
        ("B", ["near-b"]),
    ]


def test_zero_length_word_inside_a_turn_is_assigned_to_it():
    turns = [SpeakerSpan("A", 0.0, 1.0), SpeakerSpan("B", 1.0, 2.0)]
    words = [w("blip", 1.5, 1.5)]

    assert [t.speaker_id for t in align_words_to_speakers(words, turns)] == ["B"]


def test_consecutive_words_group_and_unsorted_input_is_ordered():
    turns = [
        SpeakerSpan("A", 0.0, 2.0),
        SpeakerSpan("B", 2.0, 4.0),
        SpeakerSpan("A", 4.0, 6.0),
    ]
    words = [
        w("c", 2.5, 2.9),
        w("a", 0.1, 0.5),
        w("e", 4.5, 5.0),
        w("b", 1.0, 1.5),
        w("d", 3.0, 3.5),
    ]

    result = align_words_to_speakers(words, turns)

    assert [(t.speaker_id, texts(t.words), t.start, t.end) for t in result] == [
        ("A", ["a", "b"], 0.1, 1.5),
        ("B", ["c", "d"], 2.5, 3.5),
        ("A", ["e"], 4.5, 5.0),
    ]


def test_no_diarization_turns_falls_back_to_channel_speakers():
    words = [w("me", 0.0, 0.5, "mic"), w("them", 1.0, 1.5, "computer")]

    result = align_words_to_speakers(words, [])

    assert [t.speaker_id for t in result] == ["mic", "computer"]


def test_provisional_turns_follow_channel():
    words = [
        w("a", 0.0, 0.5, "mic"),
        w("b", 0.6, 0.9, "mic"),
        w("c", 1.0, 1.5, "computer"),
        w("d", 2.0, 2.5, "mic"),
    ]

    result = provisional_turns_by_channel(words)

    assert [(t.speaker_id, texts(t.words)) for t in result] == [
        ("mic", ["a", "b"]),
        ("computer", ["c"]),
        ("mic", ["d"]),
    ]


def test_group_words_requires_one_speaker_per_word():
    with pytest.raises(ValueError):
        group_words_into_turns([w("a", 0, 1)], ["A", "B"])


def test_empty_words_produce_no_turns():
    assert align_words_to_speakers([], [SpeakerSpan("A", 0.0, 1.0)]) == ()


def test_drop_bleed_words_removes_delayed_mic_copies_only():
    from whisperstream.meetings.alignment import drop_bleed_words

    computer = [TimedWord("Hello,", 1.0, 1.3, "computer"), TimedWord("world", 1.4, 1.7, "computer")]
    mic = [
        TimedWord("hello", 1.16, 1.46, "mic"),   # bleed, 160 ms later
        TimedWord("world", 3.0, 3.3, "mic"),     # same word, far later: real speech
        TimedWord("again", 1.5, 1.8, "mic"),     # different word: real speech
    ]
    kept = drop_bleed_words(computer + mic)
    assert [(w.text, w.channel) for w in kept] == [
        ("Hello,", "computer"), ("world", "computer"), ("again", "mic"), ("world", "mic"),
    ]



# ---------------------------------------------------------------- live view


def test_live_view_labels_words_streamed_turns_reached_and_keeps_the_rest_on_the_channel():
    words = [
        w("one", 0.1, 0.4), w("two", 1.1, 1.4), w("three", 2.1, 2.4),
        w("hi", 0.5, 0.8, "computer"), w("four", 3.1, 3.4), w("five", 4.1, 4.4),
    ]
    spans = {"mic": [SpeakerSpan("s1", 0.0, 1.0), SpeakerSpan("s2", 1.0, 3.0)]}
    turns = live_view_turns(words, spans)
    assert [(t.speaker_id, texts(t.words)) for t in turns] == [
        ("s1", ["one"]), ("computer", ["hi"]), ("s2", ["two", "three"]), ("mic", ["four", "five"]),
    ]


def test_live_view_without_streamed_turns_is_the_channel_view():
    words = [w("a", 0.0, 0.5), w("b", 0.6, 0.9, "computer"), w("c", 1.0, 1.5), w("d", 1.6, 2.0)]
    assert live_view_turns(words, {}) == provisional_turns_by_channel(words)
    assert live_view_turns(words, {"mic": []}) == provisional_turns_by_channel(words)


def test_live_view_matches_the_final_alignment_where_turns_reached():
    words = [w("a", 0.0, 0.5), w("b", 0.9, 1.2), w("c", 1.9, 2.2), w("d", 2.6, 2.9)]
    spans = [SpeakerSpan("s1", 0.0, 1.0), SpeakerSpan("s2", 1.0, 3.0)]
    assert live_view_turns(words, {"mic": spans}) == align_words_to_speakers(words, spans)


def test_live_view_groups_each_channel_on_its_own_when_the_channels_interleave():
    # Computer audio on loudspeakers: the microphone hears some words a moment later.
    words = [
        w("welcome", 0.0, 0.4, "computer"), w("back", 0.5, 0.9, "computer"),
        w("today", 1.0, 1.4, "computer"), w("we", 1.5, 1.9, "computer"),
        w("welcome", 0.16, 0.56), w("today", 1.16, 1.56), w("we", 1.66, 2.06),
    ]
    spans = {"computer": [SpeakerSpan("s1", 0.0, 2.0)], "mic": [SpeakerSpan("s2", 0.0, 1.2)]}
    turns = live_view_turns(words, spans)
    assert [(t.speaker_id, texts(t.words)) for t in turns] == [
        ("s1", ["welcome", "back", "today", "we"]), ("s2", ["welcome"]), ("mic", ["today", "we"]),
    ]


def test_live_view_matches_the_final_two_channel_alignment_where_turns_reached():
    words = [
        w("a", 0.0, 0.4, "computer"), w("b", 0.5, 0.9, "computer"), w("c", 1.0, 1.4, "computer"),
        w("x", 0.2, 0.6), w("y", 0.7, 1.1), w("z", 1.2, 1.5),
    ]
    spans = {"computer": [SpeakerSpan("s1", 0.0, 0.95), SpeakerSpan("s2", 0.95, 2.0)], "mic": [SpeakerSpan("s3", 0.0, 2.0)]}
    assert live_view_turns(words, spans) == aligned_turns(words, spans)
