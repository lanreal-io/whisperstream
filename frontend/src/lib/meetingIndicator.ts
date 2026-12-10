// Tauri events between the meeting indicator window and the main window.

/** Native pointer enter/exit for the indicator on macOS (payload: boolean). */
export const MEETING_INDICATOR_HOVER_EVENT = "meeting-indicator-hover";

/** The indicator asks the main window to take over: open a saved meeting,
 *  or start one through the Start dialog (the recording reminder has not been
 *  shown yet). */
export const MEETING_INDICATOR_REQUEST_EVENT = "meeting-indicator-request";

export type MeetingIndicatorRequest =
  | { kind: "open"; meeting_id: string }
  | { kind: "start" };

export function parseMeetingIndicatorRequest(value: unknown): MeetingIndicatorRequest | null {
  if (!value || typeof value !== "object") return null;
  const v = value as Record<string, unknown>;
  if (v.kind === "start") return { kind: "start" };
  if (v.kind === "open" && typeof v.meeting_id === "string" && /^[0-9a-f]{32}$/.test(v.meeting_id)) {
    return { kind: "open", meeting_id: v.meeting_id };
  }
  return null;
}
