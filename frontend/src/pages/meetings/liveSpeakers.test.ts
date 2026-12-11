import { describe, expect, it } from "vitest";

import type { LiveSpeakerSpan, MeetingTurn, MeetingWord } from "../../lib/api/meetings";
import { parseMeetingEvent } from "../../lib/socket/meetingEvents";
import { liveSpeakerTurns } from "./meetingFormat";

// Streamed live speakers: the frontend mirror of the backend's
// `alignment.live_view_turns` (tests/test_meeting_alignment.py uses the same cases).

const w = (text: string, start: number, end: number, channel = "mic"): MeetingWord => ({ text, start, end, channel });
const span = (speaker_id: string, start: number, end: number, channel = "mic"): LiveSpeakerSpan => ({ speaker_id, channel, start, end });
const channelTurn = (words: MeetingWord[]): MeetingTurn => ({
  speaker_id: words[0].channel,
  start: words[0].start,
  end: words[words.length - 1].end,
  words,
});
const view = (turns: MeetingTurn[]) => turns.map((t) => [t.speaker_id, t.words.map((x) => x.text)]);

describe("liveSpeakerTurns", () => {
  it("labels words streamed turns reached and keeps the rest on the channel", () => {
    const turns = [
      channelTurn([w("one", 0.1, 0.4)]),
      channelTurn([w("hi", 0.5, 0.8, "computer")]),
      channelTurn([w("two", 1.1, 1.4), w("three", 2.1, 2.4), w("four", 3.1, 3.4), w("five", 4.1, 4.4)]),
    ];
    const spans = [span("s1", 0, 1), span("s2", 1, 3)];
    expect(view(liveSpeakerTurns(turns, spans))).toEqual([
      ["s1", ["one"]],
      ["computer", ["hi"]],
      ["s2", ["two", "three"]],
      ["mic", ["four", "five"]],
    ]);
  });

  it("groups each channel's words on their own when the channels interleave", () => {
    // Computer audio on loudspeakers: the microphone hears some words a moment later.
    const turns = [
      channelTurn([w("welcome", 0, 0.4, "computer"), w("back", 0.5, 0.9, "computer"), w("today", 1, 1.4, "computer"), w("we", 1.5, 1.9, "computer")]),
      channelTurn([w("welcome", 0.16, 0.56), w("today", 1.16, 1.56), w("we", 1.66, 2.06)]),
    ];
    const spans = [span("s1", 0, 2, "computer"), span("s2", 0, 1.2)];
    expect(view(liveSpeakerTurns(turns, spans))).toEqual([
      ["s1", ["welcome", "back", "today", "we"]],
      ["s2", ["welcome"]],
      ["mic", ["today", "we"]],
    ]);
  });

  it("leaves the turns alone without spans", () => {
    const turns = [channelTurn([w("a", 0, 0.5)])];
    expect(liveSpeakerTurns(turns, [])).toBe(turns);
  });

  it("picks the greatest overlap, then the nearest span, like the final alignment", () => {
    const turns = [channelTurn([w("a", 0, 0.5), w("b", 0.9, 1.2), w("gap", 5.3, 5.5), w("c", 7.1, 7.4)])];
    // b overlaps s1 by 0.1 and s2 by 0.2; "gap" overlaps nothing and is nearer s3.
    const spans = [span("s1", 0, 1), span("s2", 1, 5), span("s3", 5.6, 8)];
    expect(view(liveSpeakerTurns(turns, spans))).toEqual([
      ["s1", ["a"]],
      ["s2", ["b"]],
      ["s3", ["gap", "c"]],
    ]);
  });

  it("finds overlapping spans that started long before the word", () => {
    // s1 began 30 s earlier and overlaps "long" most; a short s2 inside it overlaps less.
    const turns = [channelTurn([w("long", 30, 30.4)])];
    const spans = [span("s1", 0, 40), span("s2", 30.3, 30.35)];
    expect(view(liveSpeakerTurns(turns, spans))).toEqual([["s1", ["long"]]]);
  });
});

describe("meeting.speakers event", () => {
  it("parses a snapshot", () => {
    const event = parseMeetingEvent({
      type: "meeting.speakers",
      meeting_id: "m1",
      streaming: true,
      version: 3,
      spans: [{ speaker_id: "s1", channel: "mic", start: 0, end: 1.8 }],
    });
    expect(event).toEqual({
      type: "meeting.speakers",
      meeting_id: "m1",
      streaming: true,
      version: 3,
      spans: [{ speaker_id: "s1", channel: "mic", start: 0, end: 1.8 }],
    });
  });

  it("carries a known speaker model state and drops an unknown one", () => {
    const base = { type: "meeting.speakers", meeting_id: "m1", streaming: true, version: 1, spans: [] };
    expect(parseMeetingEvent({ ...base, speaker_model: "downloading" })).toMatchObject({ speaker_model: "downloading" });
    expect(parseMeetingEvent({ ...base, speaker_model: "unavailable" })).toMatchObject({ speaker_model: "unavailable" });
    expect(parseMeetingEvent({ ...base, speaker_model: "ready" })).not.toHaveProperty("speaker_model");
    expect(parseMeetingEvent({ ...base, speaker_model: "later" })).not.toHaveProperty("speaker_model");
  });

  it("rejects a malformed span", () => {
    expect(
      parseMeetingEvent({ type: "meeting.speakers", meeting_id: "m1", streaming: true, version: 1, spans: [{ speaker_id: "s1" }] }),
    ).toBeNull();
  });
});
