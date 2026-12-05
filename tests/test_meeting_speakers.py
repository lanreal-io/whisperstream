"""Meeting speaker operations: rename, merge/undo, reassignment, carry-over, You."""

from __future__ import annotations

import pytest

from whisperstream.meetings.model import MeetingPayload, Speaker, TimedWord, Turn
from whisperstream.meetings.speakers import (
    YOU_LABEL,
    apply_you_label,
    carry_over_names,
    merge_speakers,
    reassign_turn,
    rename_speaker,
    suggest_names,
    undo_merge,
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
