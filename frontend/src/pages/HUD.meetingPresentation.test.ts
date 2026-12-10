// @vitest-environment node

/**
 * The live meeting sits where the dictation pill appears (owner decision
 * 2026-12-10). Dictation and agent surfaces take the spot while they need it
 * and hand it back; the idle recording control waits until the meeting ends.
 * Its window is centered on the same pill anchor, so the meeting and a
 * dictation are one pill in one window.
 */

import { describe, expect, it } from "vitest";

import { dictationReducer, INITIAL_DICTATION_MODEL, type DictationModel } from "./hud/dictationState";
import {
  MEETING_CARD_MAX_W,
  MODE_GEOMETRY,
  hudWindowRegionForMode,
  pillAnchorFromWindowPosition,
  windowPositionFromPillAnchor,
} from "./hud/geometry";
import { derivePresentation } from "./hud/presentation";
import { isLiveMeetingView, isMeetingPromptView } from "./meetingIndicator/useLiveMeeting";

function recording(): DictationModel {
  return dictationReducer(INITIAL_DICTATION_MODEL, {
    type: "lifecycle",
    event: {
      type: "dictation.state",
      version: 1,
      recording_id: 1,
      phase: "recording",
      origin: "push_to_talk",
      hud_enabled: true,
      preview_enabled: false,
      screen_reader_detected: false,
    },
  });
}

function present(
  dictation: DictationModel,
  { meetingLive = true, hasCompletion = false, persistentControlVisible = false } = {},
) {
  return derivePresentation({
    dictation,
    transient: null,
    claudeAttention: null,
    activeQuestion: null,
    questionExpanded: false,
    hasCompletion,
    persistentControlVisible,
    persistentControlExpanded: false,
    idleScreenReaderDetected: false,
    startCommandPending: false,
    finishVisualHold: false,
    meetingLive,
  });
}

describe("live meeting presentation", () => {
  it("shows the meeting at the dictation spot when nothing else is up", () => {
    expect(present(INITIAL_DICTATION_MODEL)).toEqual({ mode: "meeting" });
  });

  it("lets a dictation take the spot, then hands it back", () => {
    expect(present(recording())).toEqual({ mode: "pill", state: "recording" });
    expect(present(INITIAL_DICTATION_MODEL)).toEqual({ mode: "meeting" });
  });

  it("yields to a waiting agent completion", () => {
    expect(present(INITIAL_DICTATION_MODEL, { hasCompletion: true })).toEqual({ mode: "panel" });
  });

  it("keeps the idle recording control off until the meeting ends", () => {
    expect(present(INITIAL_DICTATION_MODEL, { persistentControlVisible: true })).toEqual({ mode: "meeting" });
    expect(present(INITIAL_DICTATION_MODEL, { meetingLive: false, persistentControlVisible: true }).mode).toBe(
      "control",
    );
  });

  it("hides when no meeting is live", () => {
    expect(present(INITIAL_DICTATION_MODEL, { meetingLive: false })).toEqual({ mode: "hidden" });
  });
});

describe("meeting geometry", () => {
  it("is the pill's height with room for the widest meeting state", () => {
    const g = MODE_GEOMETRY.meeting;
    expect(g.windowH).toBe(MODE_GEOMETRY.pill.windowH);
    expect(g.cardH).toBe(MODE_GEOMETRY.pill.cardH);
    expect(g.padY).toBe(MODE_GEOMETRY.pill.padY);
    expect(g.cardW).toBe(MEETING_CARD_MAX_W);
    expect(g.windowW).toBe(g.cardW + g.padX * 2);
  });

  it("is centered on the dictation pill and round-trips its anchor", () => {
    const anchor = { x: 900, y: 1300 };
    const pill = windowPositionFromPillAnchor("pill", anchor);
    const meeting = windowPositionFromPillAnchor("meeting", anchor);
    const pillCenter = pill.x + MODE_GEOMETRY.pill.windowW / 2;
    const meetingCenter = meeting.x + MODE_GEOMETRY.meeting.windowW / 2;
    expect(meetingCenter).toBeCloseTo(pillCenter);
    expect(meeting.y).toBe(pill.y);
    expect(pillAnchorFromWindowPosition("meeting", meeting)).toEqual(anchor);
  });

  it("uses no native region (clean Tauri family)", () => {
    expect(hudWindowRegionForMode("meeting")).toBeNull();
  });
});

describe("which window shows which meeting view", () => {
  it("keeps the offer and automatic start at the top", () => {
    expect(isMeetingPromptView({ kind: "detected", app: "Zoom" })).toBe(true);
    expect(isMeetingPromptView({ kind: "autostart", app: "Zoom" })).toBe(true);
    expect(isMeetingPromptView({ kind: "recording" })).toBe(false);
  });

  it("puts recording, ended, saving and saved in the HUD", () => {
    for (const view of [
      { kind: "recording" },
      { kind: "ended" },
      { kind: "saving" },
      { kind: "saved", meetingId: "0".repeat(32) },
    ] as const) {
      expect(isLiveMeetingView(view)).toBe(true);
      expect(isMeetingPromptView(view)).toBe(false);
    }
    expect(isLiveMeetingView({ kind: "hidden" })).toBe(false);
  });
});
