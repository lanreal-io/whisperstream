"""Meeting speaker operations: rename, merge/undo, reassignment, carry-over, You."""

from __future__ import annotations

import pytest

from whisperstream.meetings.model import MeetingPayload, Speaker, TimedWord, Turn
from whisperstream.meetings.speakers import (
    YOU_LABEL,
    apply_you_label,
    align_text,
    assign_words,
    carry_over_names,
    edit_turn_text,
    merge_speakers,
    next_speaker_id,
    reassign_turn,
    replace_words,
    rename_speaker,
    suggest_names,
    undo_merge,
    words_at,
)


def turn(speaker_id: str, start: float, end: float, channel: str = "mic") -> Turn:
    word = TimedWord(text="word", start=start, end=end, channel=channel)
    return Turn(speaker_id=speaker_id, start=start, end=end, words=(word,))


def payload(speakers, turns) -> MeetingPayload:
    return MeetingPayload(speakers=tuple(speakers), turns=tuple(turns))


def names(p: MeetingPayload) -> dict[str, str | None]:
    return {s.id: s.display_name for s in p.speakers}


# ---------------------------------------------------------------- rename


def test_rename_is_global_and_allowed_while_provisional():
    p = payload(
        [Speaker("mic", None, provisional=True), Speaker("computer", None, provisional=True)],
        [turn("mic", 0, 1), turn("computer", 1, 2), turn("mic", 2, 3)],
    )

    renamed = rename_speaker(p, "mic", "  Faraz  ")

    assert names(renamed) == {"mic": "Faraz", "computer": None}
    assert renamed.speaker("mic").provisional is True
    assert renamed.turns == p.turns


def test_blank_rename_clears_the_name():
    p = payload([Speaker("A", "Alice")], [turn("A", 0, 1)])
    assert names(rename_speaker(p, "A", "   ")) == {"A": None}


def test_rename_unknown_speaker_raises():
    p = payload([Speaker("A")], [turn("A", 0, 1)])
    with pytest.raises(KeyError):
        rename_speaker(p, "Z", "Zed")


# ---------------------------------------------------------------- merge


def test_merge_relabels_turns_removes_source_and_undo_restores():
    p = payload(
        [Speaker("A", "Alice"), Speaker("B", None), Speaker("C", "Cara")],
        [turn("A", 0, 1), turn("B", 1, 2), turn("C", 2, 3), turn("B", 3, 4)],
    )

    merged, undo = merge_speakers(p, source_id="B", target_id="A")

    assert [s.id for s in merged.speakers] == ["A", "C"]
    assert [t.speaker_id for t in merged.turns] == ["A", "A", "C", "A"]
    assert names(merged)["A"] == "Alice"
    assert undo_merge(merged, undo) == p


def test_merge_into_unnamed_target_adopts_source_name_and_undo_reverts_it():
    p = payload(
        [Speaker("A", None), Speaker("B", "Bob")],
        [turn("A", 0, 1), turn("B", 1, 2)],
    )

    merged, undo = merge_speakers(p, source_id="B", target_id="A")

    assert names(merged) == {"A": "Bob"}
    assert undo_merge(merged, undo) == p


def test_undo_survives_later_rename_of_target():
    p = payload(
        [Speaker("A", "Alice"), Speaker("B", None)],
        [turn("A", 0, 1), turn("B", 1, 2)],
    )
    merged, undo = merge_speakers(p, source_id="B", target_id="A")
    renamed = rename_speaker(merged, "A", "Alicia")

    restored = undo_merge(renamed, undo)

    assert [t.speaker_id for t in restored.turns] == ["A", "B"]
    assert names(restored) == {"A": "Alicia", "B": None}


def test_undo_after_conflicting_edit_raises():
    p = payload(
        [Speaker("A"), Speaker("B"), Speaker("C")],
        [turn("A", 0, 1), turn("B", 1, 2)],
    )
    merged, undo = merge_speakers(p, source_id="B", target_id="A")
    moved = reassign_turn(merged, 1, "C")

    with pytest.raises(ValueError):
        undo_merge(moved, undo)


def test_merge_into_self_or_unknown_raises():
    p = payload([Speaker("A"), Speaker("B")], [turn("A", 0, 1)])
    with pytest.raises(ValueError):
        merge_speakers(p, source_id="A", target_id="A")
    with pytest.raises(KeyError):
        merge_speakers(p, source_id="A", target_id="Z")


# ---------------------------------------------------------------- reassign


def test_reassign_moves_only_that_turn():
    p = payload(
        [Speaker("A"), Speaker("B")],
        [turn("A", 0, 1), turn("A", 1, 2), turn("B", 2, 3)],
    )

    moved = reassign_turn(p, 1, "B")

    assert [t.speaker_id for t in moved.turns] == ["A", "B", "B"]
    assert moved.speakers == p.speakers


def words_turn(speaker_id: str, texts: list[str], start: float = 0.0) -> Turn:
    words = tuple(
        TimedWord(text=t, start=start + i, end=start + i + 0.5, channel="mic")
        for i, t in enumerate(texts)
    )
    return Turn(speaker_id=speaker_id, start=start, end=start + len(texts), words=words)


def texts(p: MeetingPayload) -> list[tuple[str, str]]:
    return [(t.speaker_id, t.text) for t in p.turns]


def test_assign_words_splits_a_turn_and_undo_restores_it():
    original = words_turn("A", ["a", "b", "c", "d", "e"])
    p = payload([Speaker("A"), Speaker("B")], [original, words_turn("B", ["x"], start=10)])

    moved, where = assign_words(p, 0, 1, 2, "B")

    assert texts(moved) == [("A", "a"), ("B", "b c"), ("A", "d e"), ("B", "x")]
    assert (where.turn_index, where.first_word, where.last_word) == (1, 0, 1)
    assert (moved.turns[1].start, moved.turns[1].end) == (1.0, 2.5)
    assert (moved.turns[0].start, moved.turns[2].end) == (0.0, 5.0)

    restored, back = assign_words(moved, where.turn_index, where.first_word, where.last_word, "A")
    assert restored.turns == p.turns
    assert (back.turn_index, back.first_word, back.last_word) == (0, 1, 2)


def test_assign_words_joins_an_adjacent_turn_of_the_same_speaker():
    p = payload(
        [Speaker("A"), Speaker("B")],
        [words_turn("A", ["a", "b", "c"]), words_turn("B", ["x", "y"], start=3)],
    )

    moved, where = assign_words(p, 0, 1, 2, "B")

    assert texts(moved) == [("A", "a"), ("B", "b c x y")]
    assert (where.turn_index, where.first_word, where.last_word) == (1, 0, 1)
    assert moved.turns[1].end == p.turns[1].end

    tail, where = assign_words(p, 1, 0, 0, "A")
    assert texts(tail) == [("A", "a b c x"), ("B", "y")]
    assert (where.turn_index, where.first_word, where.last_word) == (0, 3, 3)


def test_assign_words_keeps_overlapping_rows_apart_so_words_stay_in_time_order():
    # A mic turn and a computer reply that overlap in time sit next to each
    # other. Giving the reply to the mic speaker must not splice the reply's
    # words after the mic turn's later words.
    mic = words_turn("A", ["a", "b", "c", "d", "e"])
    reply = Turn("B", 1.2, 3.0, (
        TimedWord("x", 1.2, 1.6, "computer"), TimedWord("y", 2.2, 3.0, "computer"),
    ))
    p = payload([Speaker("A"), Speaker("B")], [mic, reply])

    moved, where = assign_words(p, 1, 0, 1, "A")

    for t in moved.turns:
        starts = [w.start for w in t.words]
        assert starts == sorted(starts)
        assert t.end >= max(w.end for w in t.words)
    assert texts(moved) == [("A", "a b c d e"), ("A", "x y")]
    assert (where.turn_index, where.first_word, where.last_word) == (1, 0, 1)

    restored, _ = assign_words(moved, where.turn_index, where.first_word, where.last_word, "B")
    assert restored.turns == p.turns


def test_assign_words_validates_range_and_speaker():
    p = payload([Speaker("A")], [words_turn("A", ["a", "b"])])
    for args in [(1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 2)]:
        with pytest.raises(IndexError):
            assign_words(p, *args, "A")
    with pytest.raises(KeyError):
        assign_words(p, 0, 0, 0, "Z")


def test_next_speaker_id_is_above_every_used_final_id():
    assert next_speaker_id(["s1", "s4", "mic", "computer"]) == "s5"
    assert next_speaker_id(["mic"]) == "s1"


def test_reassign_validates_turn_and_speaker():
    p = payload([Speaker("A")], [turn("A", 0, 1)])
    with pytest.raises(IndexError):
        reassign_turn(p, 3, "A")
    with pytest.raises(KeyError):
        reassign_turn(p, 0, "Z")


# ---------------------------------------------------------------- carry-over


def test_name_follows_final_speaker_with_most_overlap_on_split():
    live = payload(
        [Speaker("mic", "Faraz", provisional=True), Speaker("computer", None, provisional=True)],
        [turn("mic", 0, 10), turn("computer", 10, 20, "computer")],
    )
    # The final pass split the live mic speaker into S1 (7 s) and S2 (3 s).
    final = payload(
        [Speaker("S1"), Speaker("S2"), Speaker("S3")],
        [turn("S1", 0, 7), turn("S2", 7, 10), turn("S3", 10, 20, "computer")],
    )

    result = carry_over_names(live, final)

    assert names(result) == {"S1": "Faraz", "S2": None, "S3": None}
    assert all(not s.provisional for s in result.speakers)
    assert result.turns == final.turns


def test_merged_speakers_keep_the_name_with_most_overlap():
    live = payload(
        [Speaker("L1", "Alice", True), Speaker("L2", "Bob", True)],
        [turn("L1", 0, 4), turn("L2", 4, 10)],
    )
    final = payload([Speaker("S1"), Speaker("S2")], [turn("S1", 0, 10), turn("S2", 10, 12)])

    result = carry_over_names(live, final)

    # Bob's best final speaker is S1, which Bob wins; Alice's name is dropped
    # rather than moved to S2, which she never overlapped.
    assert names(result) == {"S1": "Bob", "S2": None}


def test_unnamed_live_speakers_and_no_overlap_carry_nothing():
    live = payload([Speaker("L1", None, True), Speaker("L2", "Ann", True)],
                   [turn("L1", 0, 5), turn("L2", 20, 25)])
    final = payload([Speaker("S1")], [turn("S1", 0, 5)])

    assert names(carry_over_names(live, final)) == {"S1": None}


# ---------------------------------------------------------------- You


def test_headset_single_mic_voice_becomes_you():
    p = payload(
        [Speaker("S1"), Speaker("S2"), Speaker("S3")],
        [
            turn("S1", 0, 5, "mic"),
            turn("S2", 5, 9, "computer"),
            turn("S1", 9, 12, "mic"),
            turn("S3", 12, 20, "computer"),
        ],
    )

    assert names(apply_you_label(p)) == {"S1": YOU_LABEL, "S2": None, "S3": None}


def test_shared_mic_with_several_voices_gets_no_you():
    p = payload(
        [Speaker("S1"), Speaker("S2")],
        [turn("S1", 0, 6, "mic"), turn("S2", 6, 10, "mic")],
    )

    assert names(apply_you_label(p)) == {"S1": None, "S2": None}


def test_small_bleed_on_mic_still_allows_you():
    p = payload(
        [Speaker("S1"), Speaker("S2")],
        [turn("S1", 0, 19, "mic"), turn("S2", 19, 20, "mic"), turn("S2", 20, 40, "computer")],
    )

    assert names(apply_you_label(p))["S1"] == YOU_LABEL


def test_you_does_not_override_a_carried_name_or_apply_without_mic_speech():
    named = payload([Speaker("S1", "Faraz")], [turn("S1", 0, 5, "mic")])
    assert names(apply_you_label(named)) == {"S1": "Faraz"}

    computer_only = payload([Speaker("S1")], [turn("S1", 0, 5, "computer")])
    assert names(apply_you_label(computer_only)) == {"S1": None}


# ---------------------------------------------------------------- suggestions


def test_suggestions_prefer_prefix_matches_dedupe_and_exclude():
    past = ["Priya", "maria", "Mark", "Maria", "Omar", "You", "Priya"]

    assert suggest_names("ma", past) == ["maria", "Mark", "Omar"]
    assert suggest_names("", past, exclude=["Priya"]) == ["maria", "Mark", "Omar"]
    assert suggest_names("", past, limit=2) == ["Priya", "maria"]
    assert suggest_names("zz", past) == []


def test_payload_round_trips_through_dict():
    p = payload(
        [Speaker("S1", "You"), Speaker("S2", None, provisional=True)],
        [turn("S1", 0, 1, "mic"), turn("S2", 1, 2, "computer")],
    )
    assert MeetingPayload.from_dict(p.to_dict()) == p


# ---------------------------------------------------------------- labels


def test_unnamed_speaker_label_comes_from_its_id_not_its_position():
    from whisperstream.meetings.model import speaker_label, speaker_names

    assert speaker_label("s3", 0) == "Speaker 3"
    assert speaker_label("s12", 4) == "Speaker 12"
    # Live channel speakers keep their positional label.
    assert speaker_label("mic", 0) == "Speaker 1"
    assert speaker_label("computer", 1) == "Speaker 2"
    names = speaker_names((Speaker("s3"), Speaker("s1", "  Priya "), Speaker("s4", "")))
    assert names == {"s3": "Speaker 3", "s1": "Priya", "s4": "Speaker 4"}


def test_replace_words_shares_the_replaced_span_and_undo_restores_it():
    original = words_turn("A", ["we", "gonna", "ship"])
    p = payload([Speaker("A")], [original])

    edited, where, old = replace_words(p, 0, 1, 1, text="going to")

    assert texts(edited) == [("A", "we going to ship")]
    assert (where.first_word, where.last_word) == (1, 2)
    new = edited.turns[0].words[1:3]
    # "going" (5 chars) and "to" (2 chars) split gonna's 1.0-1.5 span by length.
    assert (new[0].start, new[1].end) == (1.0, 1.5)
    assert new[0].end == pytest.approx(1.0 + 0.5 * 5 / 7, abs=1e-3)
    assert [w.text for w in old] == ["gonna"]

    restored, _, _ = replace_words(edited, 0, where.first_word, where.last_word, words=old)
    assert restored.turns == p.turns


def test_replace_words_merges_deletes_and_reinserts():
    p = payload([Speaker("A")], [words_turn("A", ["eighty", "five", "people"])])

    merged, where, _ = replace_words(p, 0, 0, 1, text="85")
    assert texts(merged) == [("A", "85 people")]
    assert (merged.turns[0].words[0].start, merged.turns[0].words[0].end) == (0.0, 1.5)

    deleted, gone, old = replace_words(p, 0, 2, 2, text="  ")
    assert texts(deleted) == [("A", "eighty five")]
    assert (gone.first_word, gone.last_word) == (2, 1)
    # Undo of a deletion inserts the exact words back.
    back, _, _ = replace_words(deleted, 0, gone.first_word, gone.last_word, words=old)
    assert back.turns == p.turns


def test_replace_words_refuses_an_empty_turn_and_bad_ranges():
    p = payload([Speaker("A")], [words_turn("A", ["one", "two"])])
    with pytest.raises(ValueError):
        replace_words(p, 0, 0, 1, text="")
    with pytest.raises(IndexError):
        replace_words(p, 0, 1, 5, text="x")
    with pytest.raises(IndexError):
        replace_words(p, 3, 0, 0, text="x")


def test_align_text_keeps_matching_word_times_and_shares_changed_spans():
    original = words_turn("A", ["we", "gonna", "ship", "it"])

    words = align_text(original, "We're going to ship it today")

    assert [w.text for w in words] == ["We're", "going", "to", "ship", "it", "today"]
    # Matching words keep their exact times.
    assert words[3:5] == original.words[2:4]
    # "We're going to" replaces "we gonna" (0.0-1.5), shared by length.
    assert (words[0].start, words[2].end) == (0.0, 1.5)
    assert [w.start for w in words] == sorted(w.start for w in words)
    # "today" is inserted after the last word, inside the turn's end.
    assert (words[5].start, words[5].end) == (3.5, 4.0)


def test_align_text_inserts_at_the_start_and_deletes():
    original = words_turn("A", ["b", "c", "d"], start=1.0)
    original = Turn("A", 0.5, original.end, original.words)

    words = align_text(original, "a b d")

    assert [w.text for w in words] == ["a", "b", "d"]
    assert (words[0].start, words[0].end) == (0.5, 1.0)
    assert words[1:] == (original.words[0], original.words[2])


def test_edit_turn_text_keeps_turn_bounds_and_refuses_empty():
    p = payload([Speaker("A")], [words_turn("A", ["a", "b"], start=2.0)])

    edited, old = edit_turn_text(p, 0, "  a   b c\n")

    assert texts(edited) == [("A", "a b c")]
    assert (edited.turns[0].start, edited.turns[0].end) == (2.0, 4.0)
    assert old == p.turns[0].words
    with pytest.raises(ValueError):
        edit_turn_text(p, 0, " \n ")
    with pytest.raises(IndexError):
        edit_turn_text(p, 1, "x")


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (0, 0, (0, 2)),      # cursor at the start moves the whole turn
        (4, 4, (1, 2)),      # cursor in the space before "two"
        (5, 5, (1, 2)),      # cursor inside "two" moves "two" too
        (8, 8, (2, 2)),
        (5, 9, (1, 2)),      # selection touching two words
        (9, 5, (1, 2)),      # backwards selection
        (4, 7, (1, 1)),
    ],
)
def test_words_at_maps_cursor_and_selection_to_words(start, end, expected):
    assert words_at("one two three", start, end) == expected


def test_words_at_refuses_nothing_to_move():
    with pytest.raises(ValueError):
        words_at("one two", 7, 7)
    with pytest.raises(ValueError):
        words_at("one  two", 3, 5)
