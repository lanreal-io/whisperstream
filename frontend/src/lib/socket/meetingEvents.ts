import type { LiveSpeakers, LiveSpeakerSpan, MeetingDetectionState, MeetingStateSnapshot, MeetingTurn, ProcessingStep } from "../api/meetings";
import { parseMeetingDetection } from "../api/meetings";
import { isPlainRecord } from "./validation";

// Meeting socket events (src/whisperstream/meetings/controller.py and
// transcription.py). `meeting.transcript` carries meeting content: never log it.

export interface MeetingStateEvent extends MeetingStateSnapshot {
  type: "meeting.state";
}

/** Live provisional turns; the speaker id is the channel ("mic"/"computer"). */
export interface MeetingTranscriptEvent {
  type: "meeting.transcript";
  meeting_id: string;
  turns: MeetingTurn[];
}

/** Speakers streamed during recording; a full snapshot each time. Carries
 *  speech timings: never log it. */
export interface MeetingSpeakersEvent extends LiveSpeakers {
  type: "meeting.speakers";
  meeting_id: string;
}

/** A meeting was created, edited, processed or deleted. Null: refresh all. */
export interface MeetingsChangedEvent {
  type: "meetings.changed";
  meeting_id: string | null;
}

/** Content-free notes drafting progress for one meeting. */
export interface MeetingNotesEvent {
  type: "meeting.notes";
  meeting_id: string;
  phase: "drafting" | "ready" | "failed";
  progress: { done: number; total: number } | null;
  error?: string;
}

/** Meeting detection for the indicator (meetings/detection.py). Content-free
 *  apart from the meeting app's display name. */
export interface MeetingDetectionEvent extends MeetingDetectionState {
  type: "meeting.detection";
}

export type MeetingEvent =
  | MeetingDetectionEvent
  | MeetingStateEvent
  | MeetingTranscriptEvent
  | MeetingSpeakersEvent
  | MeetingsChangedEvent
  | MeetingNotesEvent;

const isStr = (v: unknown): v is string => typeof v === "string";
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const isNullableStr = (v: unknown): v is string | null => v === null || isStr(v);

function parseProgress(v: unknown): { done: number; total: number } | null | undefined {
  if (v === null || v === undefined) return null;
  if (!isPlainRecord(v) || !isNum(v.done) || !isNum(v.total)) return undefined;
  return { done: v.done, total: v.total };
}

function parseTurn(v: unknown): MeetingTurn | null {
  if (!isPlainRecord(v) || !isStr(v.speaker_id) || !isNum(v.start) || !isNum(v.end) || !Array.isArray(v.words)) {
    return null;
  }
  const words = [];
  for (const w of v.words) {
    if (!isPlainRecord(w) || !isStr(w.text) || !isNum(w.start) || !isNum(w.end) || !isStr(w.channel)) return null;
    words.push({ text: w.text, start: w.start, end: w.end, channel: w.channel });
  }
  return { speaker_id: v.speaker_id, start: v.start, end: v.end, words };
}

/** Validate streamed live speakers (event body or `live_speakers`); null when malformed. */
export function parseLiveSpeakers(v: unknown): LiveSpeakers | null {
  if (!isPlainRecord(v) || typeof v.streaming !== "boolean" || !isNum(v.version) || !Array.isArray(v.spans)) return null;
  const spans: LiveSpeakerSpan[] = [];
  for (const s of v.spans) {
    if (!isPlainRecord(s) || !isStr(s.speaker_id) || !isStr(s.channel) || !isNum(s.start) || !isNum(s.end)) return null;
    spans.push({ speaker_id: s.speaker_id, channel: s.channel, start: s.start, end: s.end });
  }
  const model = v.speaker_model;
  const live: LiveSpeakers = { streaming: v.streaming, version: v.version, spans };
  // Unknown or absent states read as ready: an older backend sends none.
  if (model === "downloading" || model === "unavailable") live.speaker_model = model;
  return live;
}

/** Validate a meeting event; null when malformed. */
export function parseMeetingEvent(value: Record<string, unknown>): MeetingEvent | null {
  switch (value.type) {
    case "meeting.state": {
      const phase = value.phase;
      if (
        typeof value.available !== "boolean" ||
        (phase !== "idle" && phase !== "recording" && phase !== "processing") ||
        !isNullableStr(value.meeting_id)
      ) {
        return null;
      }
      let processing: MeetingStateSnapshot["processing"] = null;
      if (isPlainRecord(value.processing)) {
        const p = value.processing;
        const progress = parseProgress(p.progress);
        if (!isStr(p.meeting_id) || progress === undefined) return null;
        processing = {
          meeting_id: p.meeting_id,
          step: isStr(p.step) ? (p.step as ProcessingStep) : null,
          progress,
          queued: isNum(p.queued) ? p.queued : 0,
        };
      }
      return {
        type: "meeting.state",
        available: value.available,
        unavailable_reason: isStr(value.unavailable_reason) ? value.unavailable_reason : null,
        computer_audio_available: value.computer_audio_available !== false,
        phase,
        meeting_id: value.meeting_id,
        elapsed_s: isNum(value.elapsed_s) ? value.elapsed_s : null,
        mic: isStr(value.mic) ? value.mic : null,
        computer: isStr(value.computer) ? value.computer : null,
        processing,
      };
    }
    case "meeting.transcript": {
      if (!isStr(value.meeting_id) || !Array.isArray(value.turns)) return null;
      const turns: MeetingTurn[] = [];
      for (const t of value.turns) {
        const turn = parseTurn(t);
        if (!turn) return null;
        turns.push(turn);
      }
      return { type: "meeting.transcript", meeting_id: value.meeting_id, turns };
    }
    case "meeting.speakers": {
      const live = parseLiveSpeakers(value);
      if (!isStr(value.meeting_id) || !live) return null;
      return { type: "meeting.speakers", meeting_id: value.meeting_id, ...live };
    }
    case "meeting.detection": {
      const detection = parseMeetingDetection(value);
      return detection ? { type: "meeting.detection", ...detection } : null;
    }
    case "meetings.changed":
      if (!isNullableStr(value.meeting_id ?? null)) return null;
      return { type: "meetings.changed", meeting_id: (value.meeting_id as string | null) ?? null };
    case "meeting.notes": {
      const phase = value.phase;
      const progress = parseProgress(value.progress);
      if (!isStr(value.meeting_id) || (phase !== "drafting" && phase !== "ready" && phase !== "failed") || progress === undefined) {
        return null;
      }
      return {
        type: "meeting.notes",
        meeting_id: value.meeting_id,
        phase,
        progress,
        ...(isStr(value.error) ? { error: value.error } : {}),
      };
    }
    default:
      return null;
  }
}
