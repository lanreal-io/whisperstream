import type { MeetingDetectionState, MeetingStateSnapshot } from "../../lib/api/meetings";

/** What the meeting indicator shows. */
export type IndicatorView =
  | { kind: "hidden" }
  | { kind: "detected"; app: string }
  | { kind: "autostart"; app: string }
  | { kind: "recording" }
  | { kind: "ended" }
  | { kind: "saving" }
  | { kind: "saved"; meetingId: string };

/** Meeting saved stays this long, then hides. */
export const SAVED_VISIBLE_MS = 8_000;

/** Memory the indicator keeps between snapshots: which meeting it watched
 *  record, and when that meeting finished saving. */
export interface IndicatorMemory {
  trackedId: string | null;
  saved: { meetingId: string; at: number } | null;
}

export const EMPTY_MEMORY: IndicatorMemory = { trackedId: null, saved: null };

/** Fold one meeting snapshot into the memory. */
export function rememberMeeting(
  memory: IndicatorMemory,
  meeting: MeetingStateSnapshot | null,
  now: number,
): IndicatorMemory {
  if (!meeting) return memory;
  if (meeting.phase === "recording" && meeting.meeting_id) {
    return { trackedId: meeting.meeting_id, saved: null };
  }
  if (meeting.phase === "processing") {
    const id = meeting.processing?.meeting_id ?? meeting.meeting_id;
    // A queued older meeting processing first still belongs to the one we watched.
    return memory.trackedId || !id ? memory : { ...memory, trackedId: id };
  }
  if (memory.trackedId) {
    return { trackedId: null, saved: { meetingId: memory.trackedId, at: now } };
  }
  return memory;
}

export function indicatorView(
  meeting: MeetingStateSnapshot | null,
  detection: MeetingDetectionState,
  memory: IndicatorMemory,
  now: number,
): IndicatorView {
  const phase = meeting?.available === false ? "idle" : (meeting?.phase ?? "idle");
  if (phase === "recording") {
    if (detection.state === "ended") return { kind: "ended" };
    if (detection.state === "auto_started" && detection.app) {
      return { kind: "autostart", app: detection.app };
    }
    return { kind: "recording" };
  }
  if (phase === "processing") {
    return memory.trackedId ? { kind: "saving" } : { kind: "hidden" };
  }
  if (detection.state === "detected" && detection.app && meeting?.available !== false) {
    return { kind: "detected", app: detection.app };
  }
  if (memory.saved && now - memory.saved.at < SAVED_VISIBLE_MS) {
    return { kind: "saved", meetingId: memory.saved.meetingId };
  }
  return { kind: "hidden" };
}

/** 0:42, 12:05, 1:02:09. */
export function formatElapsed(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** Screen-reader name for the recording pill, in whole minutes. */
export function recordingLabel(totalSeconds: number): string {
  const minutes = Math.floor(Math.max(0, totalSeconds) / 60);
  return `Recording meeting, ${minutes} ${minutes === 1 ? "minute" : "minutes"}. End meeting`;
}

// ---------------------------------------------------------------- placement

/** Logical placement on one display: the pill's horizontal center and top,
 *  relative to that display's origin. */
export interface IndicatorAnchor {
  centerX: number;
  top: number;
}

export interface DisplayRect {
  key: string;
  x: number;
  y: number;
  width: number;
  height: number;
  /** Absolute logical work area: the display without the menu bar (and the
   *  camera notch inside it) and the Dock or taskbar. The window stays inside
   *  it. The overlay's raised level means macOS no longer pushes it below the
   *  menu bar itself. Omitted, the whole display is usable. */
  work?: { x: number; y: number; width: number; height: number };
}

export const DEFAULT_TOP_GAP = 32;
const STORAGE_KEY = "meeting-indicator-anchors";

export function defaultAnchor(display: DisplayRect): IndicatorAnchor {
  return { centerX: display.width / 2, top: DEFAULT_TOP_GAP };
}

export function readAnchor(display: DisplayRect): IndicatorAnchor {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, unknown>;
    const saved = raw[display.key] as Partial<IndicatorAnchor> | undefined;
    if (saved && Number.isFinite(saved.centerX) && Number.isFinite(saved.top)) {
      return { centerX: saved.centerX as number, top: saved.top as number };
    }
  } catch {
    // Fall back to the default spot.
  }
  return defaultAnchor(display);
}

export function saveAnchor(display: DisplayRect, anchor: IndicatorAnchor): void {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, unknown>;
    raw[display.key] = anchor;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(raw));
  } catch {
    // Position memory is best effort.
  }
}

/** Absolute logical bounds for a window of `width` x `height` at `anchor`,
 *  kept fully inside the display's work area. */
export function boundsFor(
  display: DisplayRect,
  anchor: IndicatorAnchor,
  width: number,
  height: number,
): { x: number; y: number; width: number; height: number } {
  const area = display.work ?? display;
  const minX = area.x - display.x;
  const minY = area.y - display.y;
  const maxX = Math.max(minX, minX + area.width - width);
  const maxY = Math.max(minY, minY + area.height - height);
  const x = Math.min(maxX, Math.max(minX, anchor.centerX - width / 2));
  const y = Math.min(maxY, Math.max(minY, anchor.top));
  return { x: display.x + x, y: display.y + y, width, height };
}

/** The anchor a window at absolute logical `x`,`y` with `width` represents. */
export function anchorFromWindow(
  display: DisplayRect,
  x: number,
  y: number,
  width: number,
  height: number,
): IndicatorAnchor {
  const clamped = boundsFor(display, { centerX: x - display.x + width / 2, top: y - display.y }, width, height);
  return { centerX: clamped.x - display.x + width / 2, top: clamped.y - display.y };
}
