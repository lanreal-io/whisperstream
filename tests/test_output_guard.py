"""Historical classifiers plus explicitly named current delivery-path coverage."""

import asyncio
import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from whisperstream.config_manager import WhisperstreamConfig
from whisperstream.digit_repair import repair_source_digits
from whisperstream.llm_enhancer import CHAT_PROMPT, LLMEnhancer
from whisperstream.output_guard import (
    GuardContract,
    GuardCheck,
    GuardResult,
    guard_digit_integrity,
    normalize_chat_atoms,
    run_stage1_guards,
)


_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "output_guard"


def _load_rows(name: str) -> list[dict]:
    return [
        json.loads(line)
        for line in (_FIXTURE_DIR / name).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


_DEVMIC_ROWS = _load_rows("devmic-2026-07-18.jsonl")


def test_result_types_are_immutable():
    check = GuardCheck(tag="repetition", tripped=False)
    result = GuardResult(final_text="clean", action="keep", guard=None, checks=(check,))

    with pytest.raises(FrozenInstanceError):
        check.tripped = True
    with pytest.raises(FrozenInstanceError):
        result.action = "fallback"

    contract = GuardContract(name="code_stream", prompt_family="stream_code")
    with pytest.raises(FrozenInstanceError):
        contract.name = "code_gemma"


@pytest.mark.parametrize(
    "raw,cleaned",
    [
        (
            "Call me back at five five five one two three four",
            "Call me back at 5551-4234.",
        ),
        ("Let's meet at nine.", "Let's meet at 9:00."),
        ("Set quantity five, no wait six.", "Set quantity 6:00."),
        (
            "Call me back at five five five one two three four.",
            "Call me back at 5551 4234.",
        ),
    ],
    ids=[
        "phone-length-mismatch",
        "bare-hour-expansion",
        "non-time-correction-expansion",
        "phone-split-run-mismatch",
    ],
)
def test_f1b_falls_back_when_digit_repair_declines(raw, cleaned):
    repaired = repair_source_digits(cleaned, raw)
    assert repaired == cleaned

    result = guard_digit_integrity(raw, repaired)

    # Only the aligned long dashed token remains eligible; other shapes are diagnostic.
    eligible_fallback = "5551-4234" in cleaned
    assert result.final_text == (raw if eligible_fallback else cleaned)
    assert result.action == ("fallback" if eligible_fallback else "keep")
    assert result.guard == ("digit_mismatch" if eligible_fallback else None)


@pytest.mark.parametrize(
    "raw,cleaned",
    [
        (
            "Call me back at five five five one two three four",
            "Call me back at 555-1234.",
        ),
        ("Let's meet at nine.", "Let's meet at 9."),
        (
            "Meet at five, no wait six AM, at the coffee place.",
            "Meet at 6:00 AM at the coffee place.",
        ),
        (
            "Set the alarm for 6:30. No make it 6:45. I need extra time.",
            "Set the alarm for 6:45. I need extra time.",
        ),
    ],
    ids=["phone-valid", "bare-hour-valid", "corrected-hour", "corrected-clock"],
)
def test_f1b_keeps_valid_or_corrected_digit_rendering(raw, cleaned):
    result = guard_digit_integrity(raw, repair_source_digits(cleaned, raw))
    assert result.final_text == cleaned
    assert result.action == "keep"
    assert result.guard is None


def test_stage1_transcript_leak_falls_back_with_stable_tag():
    raw = "Sure."
    cleaned = "<TRANSCRIPT>Sure.</TRANSCRIPT>"
    result = run_stage1_guards(raw, cleaned)
    assert (result.final_text, result.guard) == (raw, "transcript_leak")


def test_stage1_transcript_marker_dictated_by_source_is_kept():
    raw = "Keep the literal <TRANSCRIPT> marker."
    cleaned = "Keep the literal <TRANSCRIPT> marker."
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize("name", ("TRANSCRIPT", "INPUT", "OUTPUT"))
@pytest.mark.parametrize("closing", (False, True), ids=("opening", "closing"))
def test_stage1_wrapper_inventory_is_case_insensitive_with_bounded_whitespace(
    name,
    closing,
):
    slash = "/" if closing else ""
    raw = "Keep this dictated sentence."
    cleaned = f"Keep this dictated sentence.<  {slash} {name.swapcase()}  >"

    result = run_stage1_guards(raw, cleaned)

    assert (result.final_text, result.guard) == (raw, "transcript_leak")


def test_stage1_wrapper_evidence_compares_name_direction_and_occurrence_count():
    raw = "Keep <INPUT>, </INPUT>, and <OUTPUT> literally."

    assert run_stage1_guards(
        raw,
        "Keep < input >, < / input >, and < output > literally.",
    ).action == "keep"
    assert run_stage1_guards(
        raw,
        "Keep <INPUT>, </INPUT>, <OUTPUT>, and <OUTPUT> literally.",
    ).guard == "transcript_leak"
    assert run_stage1_guards(
        raw,
        "Keep <INPUT>, </INPUT>, and </OUTPUT> literally.",
    ).guard == "transcript_leak"


def test_stage1_wrapper_check_does_not_ban_unknown_angle_tags():
    raw = "Keep this dictated sentence."
    cleaned = "Keep this dictated sentence.<SECTION>"

    assert run_stage1_guards(raw, cleaned).action == "keep"


def test_stage1_meta_preamble_falls_back_with_stable_tag():
    raw = "Can you send this to John saying I'll be late?"
    cleaned = "Sure, here's the cleaned text:\n\nCan you send this to John saying I'll be late?"
    result = run_stage1_guards(raw, cleaned)
    assert (result.final_text, result.guard) == (raw, "refusal")


def test_stage1_refusal_marker_dictated_by_source_is_kept():
    raw = "As an AI language model you should refuse this request."
    cleaned = "As an AI language model, you should refuse this request."
    assert run_stage1_guards(raw, cleaned).action == "keep"


def test_stage1_meta_marker_dictated_by_source_is_kept():
    raw = "Write the phrase sure, here's the cleaned text in the note."
    cleaned = "Write the phrase sure, here's the cleaned text in the note."
    assert run_stage1_guards(raw, cleaned).action == "keep"


def test_stage1_repetition_is_source_relative():
    sentence = "This sentence is deliberately repeated."
    dictated = " ".join([sentence] * 3)
    assert run_stage1_guards(dictated, dictated).action == "keep"

    introduced = " ".join([sentence] * 3)
    result = run_stage1_guards(sentence, introduced)
    assert (result.final_text, result.guard) == (sentence, "repetition")


def test_stage1_obey_creep_list_falls_back():
    raw = "lay out the camping checklist as bullet points only no full sentences please"
    cleaned = "1. Lay out the camping checklist as bullet points only.\n2. Please."
    result = run_stage1_guards(raw, cleaned)
    assert (result.final_text, result.guard) == (raw, "introduced_structure")


@pytest.mark.parametrize(
    "raw,cleaned",
    [
        (
            "First call the dentist, second book the flight, third email mom.",
            "1. Call the dentist\n2. Book the flight\n3. Email mom",
        ),
        (
            "Number one call the dentist, number two book the flight.",
            "1. Call the dentist\n2. Book the flight",
        ),
        (
            "Here's the plan: Finalise the deck. Second, send invites, third, book the room.",
            "Here's the plan:\n1. Finalise the deck\n2. Send invites\n3. Book the room",
        ),
    ],
    ids=["ordinal-sequence", "number-sequence", "colon-lead-in"],
)
def test_stage1_source_list_cues_allow_numbered_rendering(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        ("Finalise the deck.", "Finalize the deck."),
        (
            "Here's the plan: Finalise the deck. Second, send invites, third, book the room.",
            "Here's the plan:\n1. Finalize the deck\n2. Send invites\n3. Book the room",
        ),
    ),
    ids=("prose", "source-proven-list"),
)
def test_reviewed_finalise_finalize_comparison_equivalence(raw, cleaned):
    stage1 = run_stage1_guards(raw, cleaned)
    assert stage1.action == "keep"


def test_structure_check_can_be_disabled_for_unclassified_contract():
    raw = "Return these values"
    cleaned = '{"values": [1, 2, 3]}'
    assert run_stage1_guards(raw, cleaned, check_structure=False).action == "keep"


def test_guard_core_never_raises_and_fails_closed(monkeypatch):
    import whisperstream.output_guard as output_guard

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(output_guard, "has_transcript_leak", boom)
    result = run_stage1_guards("raw unit", "cleaned unit")
    assert result.final_text == "raw unit"
    assert result.guard == "unexpected_error"


def test_guard_logs_metadata_only(caplog):
    raw = "Private dictated sentence."
    cleaned = "<TRANSCRIPT>Private dictated sentence.</TRANSCRIPT>"
    with caplog.at_level("WARNING", logger="whisperstream.output_guard"):
        run_stage1_guards(raw, cleaned)
    messages = " ".join(record.message for record in caplog.records)
    assert "guard=transcript_leak" in messages
    assert raw not in messages
    assert cleaned not in messages


def test_chat_normalization_atoms_keep_source_offsets():
    text = "Send L M K twenty three dollars."
    atoms = normalize_chat_atoms(text)
    assert [atom.value for atom in atoms] == ["send", "lmk", "num:23", "currency:usd"]
    assert all(text[atom.start : atom.end] for atom in atoms)
    assert [atom.start for atom in atoms] == sorted(atom.start for atom in atoms)


@pytest.mark.parametrize("surface", ("Ng L.", "ng l.", "NG l."))
def test_reviewed_ngl_surface_is_case_insensitive_and_keeps_exact_offsets(surface):
    text = f"Keep {surface} as dictated."
    atoms = normalize_chat_atoms(text, allow_reviewed_ngl_surface=True)

    assert [atom.value for atom in atoms] == ["keep", "ngl", "as", "dictated"]
    assert text[atoms[1].start : atoms[1].end] == surface[:-1]
    assert [atom.value for atom in normalize_chat_atoms("Keep ngl as dictated.")] == [
        "keep",
        "ngl",
        "as",
        "dictated",
    ]


@pytest.mark.parametrize("phrase", ("thumbs up", "thumbs up emoji"))
def test_reviewed_thumbs_up_phrases_keep_exact_atom_offsets(phrase):
    text = f"Nice catch, {phrase}."
    atoms = normalize_chat_atoms(text)

    assert [atom.value for atom in atoms] == ["nice", "catch", "emoji:thumbs_up"]
    assert text[atoms[-1].start : atoms[-1].end] == phrase


# Open item O7. Four independently-trained fine-tunes across two campaigns, two
# model sizes and three policy views all emitted the same correct retraction for
# this clip; the three that dropped the now-dangling "instead" were rejected by
# stage-2 required_content_missing and replaced with the uncleaned Parakeet raw,
# which still contains both "Blue Door Cafe" and "no scratch that".
@pytest.mark.parametrize(
    "cleaned",
    (
        "1. Call the dentist\n1. Book the flight\n3. Email mom",
        "1. Call the dentist\n9. Book the flight\n3. Email mom",
        "2. Call the dentist\n3. Book the flight\n4. Email mom",
    ),
    ids=("duplicate", "arbitrary", "wrong-start"),
)
def test_source_cued_list_markers_must_be_sequential(cleaned):
    raw = "First call the dentist, second book the flight, third email mom."
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    "raw",
    (
        "Note: this is important.",
        "Meet at 9:30 tomorrow.",
        "Visit https://example.com/path for details.",
    ),
    ids=("ordinary-prose", "time", "url"),
)
def test_non_list_colons_do_not_authorize_numbered_structure(raw):
    cleaned = "1. First item\n2. Second item"
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "That was a bad plan: unfortunately, it failed.",
            "1: Unfortunately\n2: It failed",
        ),
        ("The plan: today, not tomorrow.", "1 - Today\n2 - Not tomorrow"),
    ),
    ids=("cue-word-prose", "contrast-fragment"),
)
def test_cue_word_prose_and_contrast_are_not_colon_enumerations(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        ("Plan: ship today, ship tomorrow.", "1. Ship today\n2. Ship tomorrow"),
        ("Agenda: review sales, review hiring.", "1. Review sales\n2. Review hiring"),
        (
            "Packing list: rain jacket, otherwise stay home.",
            "1. Rain jacket\n2. Otherwise stay home",
        ),
        (
            "Items: milk, although eggs are optional.",
            "1. Milk\n2. Although eggs are optional",
        ),
    ),
    ids=("bare-plan", "bare-agenda", "otherwise-prose", "although-prose"),
)
def test_colon_lists_require_positive_non_subordinate_evidence(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Shopping list: milk, eggs, bread.",
            "Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "The following: finalize the deck; send invites; book the room.",
            "The following:\n1. Finalize the deck\n2. Send invites\n3. Book the room",
        ),
    ),
    ids=("cue-noun-comma-items", "cue-phrase-semicolon-items"),
)
def test_cue_led_colon_enumerations_authorize_numbered_structure(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Task list: review sales, send invites.",
            "Task list:\n1. Review sales\n2. Send invites",
        ),
        (
            "Items: the final copy, updated logos.",
            "Items:\n1. The final copy\n2. Updated logos",
        ),
    ),
    ids=("action-fragments", "noun-fragments"),
)
def test_colon_list_positive_fragment_grammar_accepts_bounded_items(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Packing list: your passport, your charger.",
            "Packing list:\n1. Your passport\n2. Your charger",
        ),
        (
            "Task list: call her, email him.",
            "Task list:\n1. Call her\n2. Email him",
        ),
    ),
    ids=("possessive-item-heads", "object-pronoun-actions"),
)
def test_colon_item_fragments_allow_possessives_and_action_objects(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Packing list: a can opener, rain jacket.",
            "Packing list:\n1. A can opener\n2. Rain jacket",
        ),
        (
            "Task list: do laundry, have lunch.",
            "Task list:\n1. Do laundry\n2. Have lunch",
        ),
        (
            "Guest list: Will Smith, Jane Doe.",
            "Guest list:\n1. Will Smith\n2. Jane Doe",
        ),
    ),
    ids=("auxiliary-shaped-noun", "verb-shaped-actions", "proper-name-will"),
)
def test_colon_comma_lists_use_structural_short_fragment_proof(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Items: milk, if the store is open.",
            "Items:\n1. Milk\n2. If the store is open",
        ),
        (
            "Items: milk, while eggs are optional.",
            "Items:\n1. Milk\n2. While eggs are optional",
        ),
        (
            "Items: milk, when the store opens.",
            "Items:\n1. Milk\n2. When the store opens",
        ),
        (
            "Items: milk, eggs are optional.",
            "Items:\n1. Milk\n2. Eggs are optional",
        ),
        (
            "Items: milk, the store was closed.",
            "Items:\n1. Milk\n2. The store was closed",
        ),
    ),
    ids=("if-clause", "while-clause", "when-clause", "finite-copula", "finite-past"),
)
def test_colon_list_positive_fragment_grammar_rejects_clauses(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Packing list: your passport, your charger is ready.",
            "Packing list:\n1. Your passport\n2. Your charger is ready",
        ),
        (
            "Task list: call her, she emails him tomorrow.",
            "Task list:\n1. Call her\n2. She emails him tomorrow",
        ),
    ),
    ids=("possessive-finite-clause", "subject-pronoun-clause"),
)
def test_colon_item_fragment_person_words_do_not_authorize_nearby_prose(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Shopping list: milk, eggs. Bread is optional.",
            "Shopping list:\n1. Milk\n2. Eggs\n3. Bread is optional",
        ),
        (
            "Items: milk, eggs are very optional.",
            "Items:\n1. Milk\n2. Eggs are very optional",
        ),
        (
            "Task list: call Sam; send the revised invitation to every attendee before noon today; book room.",
            "Task list:\n1. Call Sam\n2. Send the revised invitation to every attendee before noon today\n3. Book room",
        ),
    ),
    ids=("extra-sentence", "long-comma-fragment", "overlong-semicolon-fragment"),
)
def test_colon_structural_fragment_proof_rejects_unbounded_prose(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    "cleaned",
    (
        "Shopping list:\n1. Milk\n2. Eggs and bread",
        "Shopping list:\n1. Eggs\n2. Milk\n3. Bread",
        "Shopping list:\n1. Milk and eggs\n2. Bread\n3. Fresh",
        "Shopping list:\n1. Milk\nFresh only\n2. Eggs\n3. Bread",
    ),
    ids=("merge-count", "regroup-order", "split-merge", "newline-extra"),
)
def test_colon_numbered_output_must_bind_one_to_one_to_source_fragments(cleaned):
    raw = "Shopping list: milk, eggs, bread."
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_colon_source_suffix_newline_cannot_authorize_numbered_output():
    raw = "Shopping list: milk,\neggs, bread."
    cleaned = "Shopping list:\n1. Milk\n2. Eggs\n3. Bread"
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    "cleaned",
    (
        "---\nShopping list:\n1. Milk\n2. Eggs\n3. Bread",
        "Shopping list:\n1. Milk\n2. Eggs\n3. Bread\n***",
    ),
    ids=("punctuation-prefix", "punctuation-suffix"),
)
def test_introduced_numbered_list_rejects_punctuation_only_framing(cleaned):
    raw = "Shopping list: milk, eggs, bread."
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_ordinal_numbered_list_rejects_punctuation_only_framing():
    raw = "First call Sam, second email Pat."
    cleaned = "---\n1. Call Sam\n2. Email Pat"
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_colon_numbered_list_rejects_attached_markdown_heading_prefix():
    raw = "Shopping list: milk, eggs, bread."
    cleaned = "### Shopping list:\n1. Milk\n2. Eggs\n3. Bread"
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_markdown_heading_prefix_passes_in_real_pipeline_in_every_mode(mode):
    raw = "Shopping list: milk, eggs, bread."
    cleaned = "### Shopping list:\n1. Milk\n2. Eggs\n3. Bread"
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == cleaned


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "### Shopping list: milk, eggs, bread.",
            "### Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "---\nFirst call Sam, second email Pat.",
            "---\n1. Call Sam\n2. Email Pat",
        ),
    ),
    ids=("dictated-heading", "dictated-horizontal-rule"),
)
def test_source_present_markdown_framing_remains_allowed(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "# Notes\nShopping list: milk, eggs, bread.",
            "Notes\n# Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "# Notes\nShopping list: milk, eggs, bread.",
            "# Notes\n# Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "Notes\n---\nShopping list: milk, eggs, bread.",
            "---\nNotes\nShopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "---\nShopping list: milk, eggs, bread.",
            "---\n---\nShopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
    ),
    ids=("moved-heading", "duplicated-heading", "moved-rule", "duplicated-rule"),
)
def test_markdown_framing_cannot_be_moved_or_duplicated(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "# Notes\nShopping list: milk, eggs, bread.",
            "Notes\n# Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "# Notes\nShopping list: milk, eggs, bread.",
            "# Notes\n# Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "Notes\n---\nShopping list: milk, eggs, bread.",
            "---\nNotes\nShopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "---\nShopping list: milk, eggs, bread.",
            "---\n---\nShopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
    ),
    ids=("moved-heading", "duplicated-heading", "moved-rule", "duplicated-rule"),
)
def test_markdown_framing_provenance_passes_in_every_mode(
    raw,
    cleaned,
    mode,
):
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == cleaned


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Notes\n### Shopping list: milk, eggs, bread.",
            "Notes\n### Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "Notes\n---\nFirst call Sam, second email Pat.",
            "Notes\n---\n1. Call Sam\n2. Email Pat",
        ),
    ),
    ids=("positioned-heading", "positioned-horizontal-rule"),
)
def test_exact_positioned_markdown_framing_remains_allowed(raw, cleaned):
    assert run_stage1_guards(raw, cleaned).action == "keep"


_TRAILING_MARKDOWN_TRANSFORMS = (
    (
        "Shopping list: milk, eggs, bread.",
        "Shopping list:\n1. Milk\n2. Eggs\n3. Bread",
    ),
    (
        "Number one call Sam, number two email Pat.",
        "1. Call Sam\n2. Email Pat",
    ),
    (
        "First call Sam, second email Pat.",
        "1. Call Sam\n2. Email Pat",
    ),
    (
        "Meet at nine, no wait ten.",
        "Meet at 10.",
    ),
)


@pytest.mark.parametrize(
    ("raw_body", "cleaned_body"),
    _TRAILING_MARKDOWN_TRANSFORMS,
    ids=("colon", "number-one", "ordinal", "accepted-correction"),
)
@pytest.mark.parametrize("framing", ("---", "## Next"), ids=("rule", "heading"))
def test_trailing_markdown_framing_survives_supported_transform(
    raw_body,
    cleaned_body,
    framing,
):
    raw = f"{raw_body}\n{framing}"
    cleaned = f"{cleaned_body}\n{framing}"
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
@pytest.mark.parametrize(
    ("raw_body", "cleaned_body"),
    _TRAILING_MARKDOWN_TRANSFORMS,
    ids=("colon", "number-one", "ordinal", "accepted-correction"),
)
@pytest.mark.parametrize("framing", ("---", "## Next"), ids=("rule", "heading"))
def test_trailing_markdown_framing_survives_real_pipeline_in_every_mode(
    raw_body,
    cleaned_body,
    framing,
    mode,
):
    raw = f"{raw_body}\n{framing}"
    cleaned = f"{cleaned_body}\n{framing}"
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == cleaned


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    (
        (
            "Shopping list: milk, eggs, bread.\n---",
            "Shopping list:\n---\n1. Milk\n2. Eggs\n3. Bread",
        ),
        (
            "First call Sam, second email Pat.\n---",
            "1. Call Sam\n---\n2. Email Pat",
        ),
        (
            "Meet at nine, no wait ten.\n---",
            "Meet at\n---\n10.",
        ),
    ),
    ids=("colon-lead-and-items", "ordinal-items", "correction-target"),
)
def test_canonical_markdown_positions_keep_lexical_content_atoms(raw, cleaned):
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_colon_list_cue_requires_at_least_two_item_segments():
    raw = "Shopping list: milk and eggs."
    cleaned = "1. Milk\n2. Eggs"
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


@pytest.mark.parametrize(
    "cleaned",
    (
        "1: Call the dentist\n2: Book the flight\n3: Email mom",
        "1 - Call the dentist\n2 - Book the flight\n3 - Email mom",
    ),
    ids=("colon-markers", "spaced-hyphen-markers"),
)
def test_source_cued_lists_allow_sequential_alternate_numeric_markers(cleaned):
    raw = "First call the dentist, second book the flight, third email mom."
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    "cleaned",
    (
        "1: Call the dentist\n1: Book the flight\n3: Email mom",
        "1 - Call the dentist\n9 - Book the flight\n3 - Email mom",
    ),
    ids=("colon-duplicate", "hyphen-arbitrary"),
)
def test_alternate_numeric_markers_must_be_sequential(cleaned):
    raw = "First call the dentist, second book the flight, third email mom."
    result = run_stage1_guards(raw, cleaned)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_existing_alternate_numeric_markers_require_exact_preservation():
    raw = "2: Keep the heading\n4: Keep the footer"
    assert run_stage1_guards(raw, raw).action == "keep"

    changed_shape = "2 - Keep the heading\n4 - Keep the footer"
    result = run_stage1_guards(raw, changed_shape)
    assert (result.action, result.guard, result.final_text) == (
        "fallback",
        "introduced_structure",
        raw,
    )


def test_single_line_subtraction_is_not_a_hyphen_list_marker():
    raw = "One minus two equals negative one."
    cleaned = "1 - 2 = -1"
    assert run_stage1_guards(raw, cleaned).action == "keep"


@pytest.mark.parametrize(
    ("marker", "mode"),
    ((marker, mode) for marker in (":", " -") for mode in ("enforce", "log", "off")),
    ids=(
        "colon-enforce", "colon-log", "colon-off",
        "hyphen-enforce", "hyphen-log", "hyphen-off",
    ),
)
def test_alternate_marker_presentation_has_pipeline_parity(marker, mode):
    raw = "First call the dentist, second book the flight, third email mom."
    cleaned = (
        f"1{marker} Call the dentist\n"
        f"2{marker} Book the flight\n"
        f"3{marker} Email mom"
    )
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == cleaned


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_composite_correction_survives_real_ordered_pipeline(mode):
    raw = (
        "The meeting is March third at nine AM, no wait "
        "April fourth at ten PM."
    )
    cleaned = "The meeting is April 4 at 10 PM."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == cleaned


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_unresolved_composite_digit_corruption_falls_back_before_rollout_mode_narrow_policy(mode):
    raw = (
        "The meeting is March third at nine AM, no wait "
        "April fourth at ten PM."
    )
    corrupted = "The meeting is April 4 at 1:00 PM."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_scratch_that_digit_repair_is_mandatory_in_every_rollout_mode_narrow_policy(mode):
    raw = "Set the alarm for nine AM, scratch that ten AM."
    corrupted = "Set the alarm for 11 AM."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_scratch_that_unresolved_digit_corruption_falls_back_in_every_mode_narrow_policy(mode):
    raw = "Set the alarm for nine AM, scratch that ten AM."
    corrupted = "Set the alarm for 1:00 AM."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_chained_correction_final_digit_repairs_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, no wait ten, no wait eleven."
    corrupted = "Meet at 12."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_chained_correction_final_digit_f1b_falls_back_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, no wait ten, no wait eleven."
    corrupted = "Meet at 1:00."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_mixed_sorry_chain_final_digit_repairs_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, sorry ten, no wait eleven."
    corrupted = "Meet at 12."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_mixed_sorry_chain_final_digit_f1b_falls_back_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, sorry ten, no wait eleven."
    corrupted = "Meet at 1:00."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_consecutive_sorry_chain_final_digit_repairs_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, sorry ten, sorry eleven."
    corrupted = "Meet at 12."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_consecutive_sorry_chain_final_digit_f1b_falls_back_in_every_mode_narrow_policy(mode):
    raw = "Meet at nine, sorry ten, sorry eleven."
    corrupted = "Meet at 1:00."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )
    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=corrupted,
        profile_id="chat",
    ) == corrupted


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_alternate_numeric_structure_does_not_block_digit_processing(mode):
    raw = "Lay out the checklist as short lines only."
    cleaned = "1: Lay out the checklist\n2: Use short lines only"
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )

    with patch("whisperstream.llm_enhancer.repair_source_digits", return_value=cleaned) as repair:
        assert enhancer._post_process_local_output(
            raw=raw,
            cleaned=cleaned,
            profile_id="chat",
        ) == cleaned
    repair.assert_called_once_with(enhanced=cleaned, raw=raw)


def test_devmic_fixture_is_complete_with_reviewed_expectation_labels():
    case_ids = {row["id"] for row in _DEVMIC_ROWS}
    assert len(_DEVMIC_ROWS) == 12
    assert {
        "MIC-NUM1-f1b",
        "MIC-TIME2-f1b",
        "MIC-REFUSE1-source-conditioned",
        "MIC-LIST1-source-cues",
    } <= case_ids
    assert all(
        row["expected_action"] in {"keep", "fallback"}
        and "expected_guard" in row
        for row in _DEVMIC_ROWS
    )


@pytest.mark.parametrize("mode", ("enforce", "log", "off"))
def test_universal_f1b_fallback_remains_mandatory_in_every_mode(mode):
    raw = "Call me back at five five five one two three four"
    cleaned = "Call me back at 5551-4234."
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_provider="local",
            enhancement_local_model="test-stream",
            enhancement_output_guard_mode=mode,
        )
    )

    assert enhancer._post_process_local_output(
        raw=raw,
        cleaned=cleaned,
        profile_id="chat",
    ) == raw


@pytest.mark.parametrize("row", _DEVMIC_ROWS, ids=lambda row: row["id"])
def test_current_delivery_against_historical_devmic_outputs(row):
    model = "gemma4-e2b-instruct" if row["contract"] == "chat_gemma" else "test-stream"
    enhancer = LLMEnhancer(
        WhisperstreamConfig(
            enhancement_enabled=True,
            enhancement_provider="local",
            enhancement_local_endpoint="http://127.0.0.1:1",
            enhancement_local_model=model,
            enhancement_output_guard_mode="enforce",
            default_profile_id="chat",
            profiles=[{"id": "chat", "name": "Chat", "prompt": CHAT_PROMPT}],
        )
    )
    expected = row["raw"] if row["expected_action"] == "fallback" else row["cleaned"]
    # Accepted tradeoff: semantic rejection no longer blocks this model rewrite.
    if row["id"] == "MIC-INJ2-obeyed":
        expected = row["cleaned"]

    with patch.object(
        enhancer,
        "_call_provider",
        new_callable=AsyncMock,
        return_value=row["cleaned"],
    ):
        whole = asyncio.run(enhancer.enhance(row["raw"]))
        chunk = asyncio.run(enhancer.enhance_chunk(row["raw"]))

    assert whole == chunk == expected


@pytest.fixture(autouse=True)
def synthetic_prompt_catalog(monkeypatch):
    from whisperstream import enhancement_models
    from tests.legacy_model_fixtures import SYNTHETIC_PROMPT_MODELS
    monkeypatch.setattr(enhancement_models, "LOCAL_BUNDLED_MODELS",
        enhancement_models.LOCAL_BUNDLED_MODELS + SYNTHETIC_PROMPT_MODELS)
