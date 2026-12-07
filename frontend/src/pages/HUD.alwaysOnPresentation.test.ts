// @vitest-environment node

/**
 * Always-on listens for hours. Agent completions and notices keep their place
 * above its recording presence (owner decision 2026-12-07), while ordinary
 * push-to-talk keeps outranking them. Each always-on segment arrives as a new
 * recording id, so Live Preview starts fresh per segment.
 */

import { describe, expect, it } from "vitest";

import {
  dictationReducer,
  INITIAL_DICTATION_MODEL,
  type DictationModel,
} from "./hud/dictationState";
import { derivePresentation } from "./hud/presentation";
import type { DictationStateEvent } from "../lib/socket/dictationEvents";

function lifecycle(
  recording_id: number,
  phase: DictationStateEvent["phase"],
  origin: DictationStateEvent["origin"],
  preview_enabled = false,
) {
  return {
    type: "lifecycle" as const,
    event: {
      type: "dictation.state" as const,
      version: 1 as const,
      recording_id,
      phase,
      origin,
      hud_enabled: true,
      preview_enabled,
      screen_reader_detected: false,
    },
  };
}

function present(dictation: DictationModel, hasCompletion: boolean) {
  return derivePresentation({
    dictation,
    transient: null,
    claudeAttention: null,
    activeQuestion: null,
    questionExpanded: false,
    hasCompletion,
    persistentControlVisible: false,
    persistentControlExpanded: false,
    idleScreenReaderDetected: false,
    startCommandPending: false,
    finishVisualHold: false,
  });
}

describe("always-on presentation", () => {
  it("accepts the always_on origin", () => {
    const state = dictationReducer(INITIAL_DICTATION_MODEL, lifecycle(1, "recording", "always_on"));
    expect(state.origin).toBe("always_on");
    expect(present(state, false)).toEqual({ mode: "pill", state: "recording" });
  });

  it("yields to a waiting agent completion", () => {
    const state = dictationReducer(INITIAL_DICTATION_MODEL, lifecycle(1, "recording", "always_on"));
    expect(present(state, true)).toEqual({ mode: "panel" });
  });

  it("keeps push-to-talk above the completion panel", () => {
    const state = dictationReducer(INITIAL_DICTATION_MODEL, lifecycle(1, "recording", "push_to_talk"));
    expect(present(state, true)).toEqual({ mode: "pill", state: "recording" });
  });

  it("starts each segment's preview fresh and ignores the old segment's idle", () => {
    let state = dictationReducer(INITIAL_DICTATION_MODEL, lifecycle(1, "recording", "always_on", true));
    state = dictationReducer(state, {
      type: "preview",
      event: {
        type: "transcription.preview",
        recording_id: 1,
        revision: 1,
        text: "first segment",
        stable_char_count: 5,
        presentation_version: 1,
        mutable_start_char_count: 5,
        freeze: false,
      },
    });
    expect(state.preview).not.toBeNull();
    state = dictationReducer(state, lifecycle(2, "recording", "always_on", true));
    expect(state.preview).toBeNull();
    state = dictationReducer(state, lifecycle(1, "idle", "always_on", true));
    expect(state.recordingId).toBe(2);
    expect(state.phase).toBe("recording");
  });
});
