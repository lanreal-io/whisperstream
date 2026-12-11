import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { MeetingDetectionState, MeetingStateSnapshot } from "../lib/api/meetings";
import { parseMeetingIndicatorRequest } from "../lib/meetingIndicator";
import { parseAppSocketEvent } from "../lib/socket/events";
import { MeetingIndicatorPill } from "./MeetingIndicatorWindow";
import {
  EMPTY_MEMORY,
  SAVED_VISIBLE_MS,
  anchorFromWindow,
  boundsFor,
  formatElapsed,
  indicatorView,
  readAnchor,
  recordingLabel,
  rememberMeeting,
  saveAnchor,
  type DisplayRect,
} from "./meetingIndicator/model";

afterEach(cleanup);

const ID = "a".repeat(32);

function snapshot(phase: MeetingStateSnapshot["phase"], extra: Partial<MeetingStateSnapshot> = {}): MeetingStateSnapshot {
  return {
    available: true,
    unavailable_reason: null,
    computer_audio_available: true,
    phase,
    meeting_id: phase === "recording" ? ID : null,
    elapsed_s: phase === "recording" ? 42 : null,
    mic: null,
    computer: null,
    processing: phase === "processing" ? { meeting_id: ID, step: "transcribing", progress: null, queued: 0 } : null,
    ...extra,
  };
}

const IDLE: MeetingDetectionState = { state: "idle", app: null };
const DETECTED: MeetingDetectionState = { state: "detected", app: "Zoom" };

describe("indicatorView", () => {
  it("offers to record a detected call only while no meeting records", () => {
    expect(indicatorView(snapshot("idle"), DETECTED, EMPTY_MEMORY, 0)).toEqual({ kind: "detected", app: "Zoom" });
    expect(indicatorView(snapshot("recording"), DETECTED, EMPTY_MEMORY, 0)).toEqual({ kind: "recording" });
    expect(indicatorView(snapshot("idle", { available: false }), DETECTED, EMPTY_MEMORY, 0)).toEqual({ kind: "hidden" });
  });

  it("shows recording, auto start and the call-ended suggestion", () => {
    expect(indicatorView(snapshot("recording"), IDLE, EMPTY_MEMORY, 0).kind).toBe("recording");
    expect(indicatorView(snapshot("recording"), { state: "auto_started", app: "Teams" }, EMPTY_MEMORY, 0)).toEqual({
      kind: "autostart",
      app: "Teams",
    });
    expect(indicatorView(snapshot("recording"), { state: "ended", app: "Zoom" }, EMPTY_MEMORY, 0).kind).toBe("ended");
  });

  it("follows the watched meeting through saving to saved, then hides", () => {
    let memory = rememberMeeting(EMPTY_MEMORY, snapshot("recording"), 0);
    memory = rememberMeeting(memory, snapshot("processing"), 1_000);
    expect(indicatorView(snapshot("processing"), IDLE, memory, 1_000).kind).toBe("saving");
    memory = rememberMeeting(memory, snapshot("idle"), 5_000);
    expect(indicatorView(snapshot("idle"), IDLE, memory, 5_000)).toEqual({ kind: "saved", meetingId: ID });
    expect(indicatorView(snapshot("idle"), IDLE, memory, 5_000 + SAVED_VISIBLE_MS).kind).toBe("hidden");
  });

  it("stays hidden for processing it never watched record", () => {
    expect(indicatorView(snapshot("processing"), IDLE, EMPTY_MEMORY, 0).kind).toBe("hidden");
    expect(indicatorView(snapshot("idle"), IDLE, EMPTY_MEMORY, 0).kind).toBe("hidden");
  });
});

describe("formatting", () => {
  it("formats the clock and its spoken name", () => {
    expect(formatElapsed(42)).toBe("0:42");
    expect(formatElapsed(725)).toBe("12:05");
    expect(formatElapsed(3729)).toBe("1:02:09");
    expect(recordingLabel(61)).toBe("Recording meeting, 1 minute. End meeting");
    expect(recordingLabel(600)).toBe("Recording meeting, 10 minutes. End meeting");
  });
});

describe("placement", () => {
  const display: DisplayRect = { key: "A|1920x1080", x: 1920, y: 0, width: 1920, height: 1080 };

  beforeEach(() => localStorage.clear());

  it("defaults to top center and keeps the window on the display", () => {
    expect(boundsFor(display, readAnchor(display), 200, 52)).toEqual({ x: 1920 + 860, y: 32, width: 200, height: 52 });
    expect(boundsFor(display, { centerX: -50, top: 5000 }, 200, 52)).toEqual({ x: 1920, y: 1028, width: 200, height: 52 });
  });

  it("stays below the menu bar and above the Dock", () => {
    // A 33px menu bar (with the camera notch) and a 70px Dock.
    const notched: DisplayRect = {
      key: "N|1470x956", x: 0, y: 0, width: 1470, height: 956,
      work: { x: 0, y: 33, width: 1470, height: 853 },
    };
    expect(boundsFor(notched, { centerX: 735, top: 10 }, 375, 66)).toEqual({ x: 547.5, y: 33, width: 375, height: 66 });
    expect(boundsFor(notched, { centerX: 735, top: 5000 }, 375, 66)).toEqual({ x: 547.5, y: 820, width: 375, height: 66 });
    expect(boundsFor(notched, readAnchor(notched), 375, 66).y).toBe(33);
  });

  it("remembers a dragged spot per display", () => {
    const anchor = anchorFromWindow(display, 1920 + 100, 300, 200, 52);
    expect(anchor).toEqual({ centerX: 200, top: 300 });
    saveAnchor(display, anchor);
    expect(readAnchor(display)).toEqual(anchor);
    const other: DisplayRect = { key: "B|2560x1440", x: 0, y: 0, width: 2560, height: 1440 };
    expect(readAnchor(other)).toEqual({ centerX: 1280, top: 32 });
  });
});

describe("MeetingIndicatorPill", () => {
  it("detected: Record and Not now", () => {
    const onRecord = vi.fn();
    const onNotNow = vi.fn();
    render(<MeetingIndicatorPill view={{ kind: "detected", app: "Google Meet" }} elapsedS={0} revealed={false} onRecord={onRecord} onNotNow={onNotNow} />);
    // Two lines: what is happening, then which call app.
    expect(screen.getByText("Meeting detected")).toBeInTheDocument();
    expect(screen.getByText("Google Meet")).toBeInTheDocument();
    // The prompt names its sender, not the call app's icon.
    expect(screen.getByRole("img", { name: "Whisperstream" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Record this Google Meet meeting" }));
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(onRecord).toHaveBeenCalledOnce();
    expect(onNotNow).toHaveBeenCalledOnce();
  });

  it("recording: clock, End meeting reachable only when revealed", () => {
    const onEnd = vi.fn();
    const { rerender } = render(<MeetingIndicatorPill view={{ kind: "recording" }} elapsedS={125} revealed={false} onEnd={onEnd} />);
    expect(screen.getByText("2:05")).toBeInTheDocument();
    const end = screen.getByRole("button", { name: "Recording meeting, 2 minutes. End meeting" });
    expect(end).toHaveAttribute("tabindex", "-1");
    rerender(<MeetingIndicatorPill view={{ kind: "recording" }} elapsedS={125} revealed onEnd={onEnd} />);
    expect(end).toHaveAttribute("tabindex", "0");
    fireEvent.click(end);
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it("call ended: suggests ending, never ends by itself", () => {
    const onEnd = vi.fn();
    const onKeep = vi.fn();
    render(<MeetingIndicatorPill view={{ kind: "ended" }} elapsedS={60} revealed={false} onEnd={onEnd} onKeep={onKeep} />);
    expect(screen.getByText("Looks like the call ended")).toBeInTheDocument();
    expect(onEnd).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Keep recording" }));
    fireEvent.click(screen.getByRole("button", { name: "End meeting" }));
    expect(onKeep).toHaveBeenCalledOnce();
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it("auto start, saving and saved", () => {
    const onOpen = vi.fn();
    const { rerender } = render(<MeetingIndicatorPill view={{ kind: "autostart", app: "Zoom" }} elapsedS={0} revealed={false} />);
    expect(screen.getByText("Recording meeting")).toBeInTheDocument();
    expect(screen.getByText("Zoom")).toBeInTheDocument();
    rerender(<MeetingIndicatorPill view={{ kind: "saving" }} elapsedS={0} revealed={false} />);
    expect(screen.getByText("Saving meeting…")).toBeInTheDocument();
    rerender(<MeetingIndicatorPill view={{ kind: "saved", meetingId: ID }} elapsedS={0} revealed={false} onOpen={onOpen} />);
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it("renders nothing when hidden", () => {
    const { container } = render(<MeetingIndicatorPill view={{ kind: "hidden" }} elapsedS={0} revealed={false} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("events", () => {
  it("parses detection events", () => {
    expect(parseAppSocketEvent({ type: "meeting.detection", state: "detected", app: "Zoom" })).toEqual({
      type: "meeting.detection",
      state: "detected",
      app: "Zoom",
    });
    expect(parseAppSocketEvent({ type: "meeting.detection", state: "bogus" })).toBeNull();
  });

  it("accepts only well-formed indicator requests", () => {
    expect(parseMeetingIndicatorRequest({ kind: "start" })).toEqual({ kind: "start" });
    expect(parseMeetingIndicatorRequest({ kind: "open", meeting_id: ID })).toEqual({ kind: "open", meeting_id: ID });
    expect(parseMeetingIndicatorRequest({ kind: "open", meeting_id: "../x" })).toBeNull();
  });
});
