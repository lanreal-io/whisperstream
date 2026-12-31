import { BASE, extractPath, logApiError, logApiRequest, logApiResponse } from "./client";
import { PERMISSION_ACTION_HEADERS } from "./system";

// ---------------------------------------------------------------------------
// [Meetings] REST client for /api/meetings (src/whisperstream/server/routes/
// meetings.py). Titles, names, notes, sections and transcript text are meeting
// content: never log them, nor request bodies or search queries.
// ---------------------------------------------------------------------------

export interface MeetingSpeaker {
  id: string;
  display_name: string | null;
  provisional: boolean;
}

export interface MeetingWord {
  text: string;
  start: number;
  end: number;
  channel: string;
}

export interface MeetingTurn {
  speaker_id: string;
  start: number;
  end: number;
  words: MeetingWord[];
}

export type MeetingRecordState = "recording" | "recovering" | "processing" | "ready" | "failed";

export type NotesSectionId = "summary" | "topics" | "decisions" | "action_items";

/** One drafted line. `at` is seconds from the start of the recording. `done`
 *  is the action-item checkbox, stored with the item. */
export interface NoteItem {
  text: string;
  at?: number;
  owner_speaker_id?: string;
  done?: boolean;
  /** Topics section: this line is a topic title; the lines after it are its points. */
  heading?: boolean;
  /** Decisions section: a later part of the meeting reversed or replaced this decision. */
  changed?: boolean;
}

export interface NotesSection {
  id: NotesSectionId;
  items: NoteItem[];
  edited: boolean;
}

export type NotesStatus = "none" | "drafting" | "ready" | "failed";

export interface MeetingSummary {
  id: string;
  created_at: number;
  ended_at: number | null;
  duration_ms: number | null;
  state: MeetingRecordState;
  failure_reason: string | null;
  has_audio: boolean;
  title: string;
  notes: string;
  sections: NotesSection[];
  profile_id: string | null;
  /** Provider and model of the route that drafted the notes; null (or absent)
   *  for notes drafted before it was recorded. */
  drafted_with?: { provider: string; model: string } | null;
  /** The Gemma notes warning was hidden for this meeting; a redraft clears it. */
  notes_warning_dismissed?: boolean;
  notes_status?: NotesStatus;
  speakers: MeetingSpeaker[];
  merges: { source_id: string; target_id: string }[];
}

/** One speaker turn streamed during recording, on one channel. */
export interface LiveSpeakerSpan {
  speaker_id: string;
  channel: string;
  start: number;
  end: number;
}

/** Speakers streamed while a meeting records (`meeting.speakers`). Ids never
 *  change during the recording; `version` grows with every change, so keep
 *  the highest one seen. `streaming` is false when no stream runs (the live
 *  view keeps channel labels) or after it stopped early. */
export interface LiveSpeakers {
  streaming: boolean;
  version: number;
  spans: LiveSpeakerSpan[];
  /** The speaker model a first meeting may still be waiting for: `downloading`
   *  (no speakers can be named yet) or `unavailable` (it couldn't download, so
   *  none are named until the after-meeting pass). Absent reads as `ready`. */
  speaker_model?: SpeakerModelState;
}

export type SpeakerModelState = "ready" | "downloading" | "unavailable";

export interface MeetingRecord extends MeetingSummary {
  turns: MeetingTurn[];
  /** Present only for the meeting that is recording. */
  live_speakers?: LiveSpeakers;
}

export type MeetingsAvailability =
  | "empty" | "ready" | "locked" | "unavailable" | "not-decryptable" | "key-error" | "key-missing";

export interface MeetingListResponse {
  items: MeetingSummary[];
  next_cursor: number | null;
  decryptable: boolean;
  availability: MeetingsAvailability;
}

export type MeetingPhase = "idle" | "recording" | "processing";
export type ProcessingStep = "finishing" | "transcribing" | "downloading_models" | "diarizing" | "saving";

export interface MeetingProcessing {
  meeting_id: string;
  step: ProcessingStep | null;
  progress: { done: number; total: number } | null;
  queued: number;
}

/** Content-free `GET /api/meetings/state` (also the `meeting.state` event). */
export interface MeetingStateSnapshot {
  available: boolean;
  unavailable_reason: string | null;
  computer_audio_available: boolean;
  /** Passive OS permission for computer audio: macOS System Audio Recording
   *  (`not-determined`, `granted`, `denied`, `restricted`, `unknown`);
   *  `not-required` on Windows, `unsupported` without computer audio. */
  computer_audio_permission?: string;
  phase: MeetingPhase;
  meeting_id: string | null;
  elapsed_s: number | null;
  mic: string | null;
  computer: string | null;
  /** Mac: computer audio has been digital silence for about 12 s while
   *  something plays and the permission could not be confirmed. A hint only. */
  computer_audio_silent_suspect?: boolean;
  processing: MeetingProcessing | null;
}

export interface NotesProfile {
  id: string;
  name: string;
  kind: "local" | "cloud" | "off";
  provider: string;
  model: string;
  usable: boolean;
  reason?: string;
  /** "notes" when the notes model setting chose the route, "enhancement" when it follows Enhancement. */
  source?: "enhancement" | "notes";
}

export interface NotesModelOption {
  id: string;
  label: string;
  /** The catalog's model for meeting notes (at most one per provider). */
  notes_recommended?: boolean;
}

/** What choosing one notes option would draft with right now. */
export interface NotesRouteOption {
  kind: "local" | "cloud" | "off";
  provider: string;
  model: string;
  usable: boolean;
  endpoint?: string;
  reason?: string;
}

/** The notes model setting, its choices and the upgrade suggestion (content-free). */
export interface NotesModelInfo {
  /** Stored option: "model" (the notes model below), "enhancement" or "off". */
  mode?: "model" | "enhancement" | "off";
  /** Stored notes model: "" (none yet), "local", or a provider id. */
  provider: string;
  model: string;
  /** Ollama/custom endpoint for the notes model; "" uses Enhancement's. */
  endpoint?: string;
  /** What "Same as Enhancement" drafts with right now. `fine_tuned` is true
   *  when Enhancement runs Stream-1 or Stream-1 Mini, which can't draft notes. */
  enhancement: { kind: "local" | "cloud"; provider: string; model: string; local_model?: string; fine_tuned?: boolean };
  /** What each option would do; `model` is null when no notes model is stored. */
  options?: { model: NotesRouteOption | null; enhancement: NotesRouteOption };
  /** The current route is a usable cloud model without the meeting-notes
   *  consent: the canonical notice to show before it drafts. */
  meeting_consent?: { provider: string; model: string; endpoint?: string; lines: string[] } | null;
  /** The Customizable model is installed and benchmark-passed. */
  local_ready: boolean;
  lockdown: boolean;
  /** Cloud providers with a stored key, with their packaged catalog rows and
   *  `current_model`, the model the person already uses with that provider. */
  providers: { id: string; models: NotesModelOption[]; current_model?: string }[];
  /** The catalog's recommended notes model, whether or not its provider has
   *  a key (none under Lockdown). */
  recommended?: { provider: string; model: string; label: string } | null;
  /** Offered when notes draft with a model the catalog suggests upgrading from. */
  suggestion: { provider: string; model: string; label: string } | null;
}

export interface NotesProfilesResponse {
  profiles: NotesProfile[];
  default_id: string;
  notes_model?: NotesModelInfo;
}

/** A typed, content-free refusal. `code` is the backend's `error` field. */
export class MeetingApiError extends Error {
  readonly status: number | null;
  readonly code: string | null;
  readonly body: Record<string, unknown> | null;

  constructor(status: number | null, code: string | null, body: Record<string, unknown> | null = null) {
    super(code ?? "meeting_request_failed");
    this.name = "MeetingApiError";
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${BASE}${path}`;
  const method = (init?.method ?? "GET").toUpperCase();
  const logPath = extractPath(url);
  const t0 = performance.now();
  logApiRequest(method, logPath);
  let res: Response;
  try {
    res = await fetch(url, init);
  } catch (err) {
    logApiError(method, logPath, "network", "NetworkError");
    throw new MeetingApiError(null, "network", null);
  }
  if (!res.ok) {
    logApiError(method, logPath, res.status, "HttpError");
    let body: Record<string, unknown> | null = null;
    try {
      const parsed: unknown = await res.json();
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) body = parsed as Record<string, unknown>;
    } catch { /* Non-JSON error. */ }
    const code = typeof body?.error === "string" ? body.error : null;
    throw new MeetingApiError(res.status, code, body);
  }
  logApiResponse(method, logPath, res.status, performance.now() - t0);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

function postJSON<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

const enc = encodeURIComponent;

export function getMeetingState(): Promise<MeetingStateSnapshot> {
  return request("/api/meetings/state");
}

/** What meeting detection shows: a call to offer recording (`detected`), a
 *  meeting it just started (`auto_started`), or a call that seems over while
 *  recording (`ended`). `app` is a display name such as "Zoom". */
export type MeetingDetectionPhase = "idle" | "detected" | "auto_started" | "ended";

export interface MeetingDetectionState {
  state: MeetingDetectionPhase;
  app: string | null;
}

export const IDLE_MEETING_DETECTION: MeetingDetectionState = { state: "idle", app: null };

export function parseMeetingDetection(value: unknown): MeetingDetectionState | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const v = value as Record<string, unknown>;
  const state = v.state;
  if (state !== "idle" && state !== "detected" && state !== "auto_started" && state !== "ended") return null;
  const app = typeof v.app === "string" && v.app ? v.app : null;
  return { state, app };
}

async function detectionRequest(path: string, method: "GET" | "POST"): Promise<MeetingDetectionState> {
  const raw = await request<unknown>(path, method === "POST" ? { method } : undefined);
  return parseMeetingDetection(raw) ?? IDLE_MEETING_DETECTION;
}

export function getMeetingDetection(): Promise<MeetingDetectionState> {
  return detectionRequest("/api/meetings/detection", "GET");
}

/** Not now: quiet this call until its app lets go of the microphone. */
export function dismissMeetingDetection(): Promise<MeetingDetectionState> {
  return detectionRequest("/api/meetings/detection/dismiss", "POST");
}

/** Keep recording: clear the call-ended suggestion. */
export function keepMeetingRecording(): Promise<MeetingDetectionState> {
  return detectionRequest("/api/meetings/detection/keep", "POST");
}

/** Explicit user action only: ask macOS for System Audio Recording, or open
 *  its Privacy & Security pane. Content-free outcome. */
export interface ComputerAudioPermissionOutcome {
  kind: "system-audio";
  action: "request" | "open-settings";
  status: "completed" | "declined" | "unchanged" | "failed" | "unsupported";
  before: string;
  after: string;
  failure: string | null;
}

export function computerAudioPermissionAction(
  action: "request" | "open-settings",
): Promise<ComputerAudioPermissionOutcome> {
  return request(`/api/meetings/computer-audio-permission/${action}`, {
    method: "POST",
    headers: PERMISSION_ACTION_HEADERS,
    body: JSON.stringify({}),
  });
}

/** `autoCloudNotes: false` ("Start without it"): no automatic cloud draft
 *  for this meeting; Draft notes still asks at draft time. */
export function startMeeting(title: string, opts: { autoCloudNotes?: boolean } = {}): Promise<MeetingStateSnapshot> {
  return postJSON("/api/meetings/start", {
    title,
    ...(opts.autoCloudNotes === false ? { auto_cloud_notes: false } : {}),
  });
}

export function endMeeting(): Promise<MeetingStateSnapshot> {
  return postJSON("/api/meetings/end");
}

/** Move the recording meeting's microphone to `device` (the app's
 *  `audio_input_device` form; "" is the system default). Throws
 *  `MeetingApiError` with `microphone_switch_failed` when the device can't
 *  open; the previous microphone keeps recording. */
export function switchMeetingMicrophone(device: string): Promise<MeetingStateSnapshot> {
  return postJSON("/api/meetings/microphone", { device });
}

export function listMeetings(params: { q?: string; before?: number | null; limit?: number } = {}): Promise<MeetingListResponse> {
  const search = new URLSearchParams();
  if (params.q) search.set("q", params.q);
  if (params.before != null) search.set("before", String(params.before));
  search.set("limit", String(params.limit ?? 50));
  return request(`/api/meetings?${search.toString()}`);
}

export function getMeeting(id: string): Promise<MeetingRecord> {
  return request(`/api/meetings/${enc(id)}`);
}

export function patchMeeting(
  id: string,
  patch: { title?: string; notes?: string; sections?: NotesSection[]; notes_warning_dismissed?: boolean },
): Promise<unknown> {
  return request(`/api/meetings/${enc(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

/** `DELETE /api/meetings/{id}`: the record, its notes and its audio. A 409
 *  `meeting_busy` throws a MeetingApiError for the caller to explain. */
export function deleteMeeting(id: string): Promise<{ deleted: boolean }> {
  return request(`/api/meetings/${enc(id)}`, { method: "DELETE" });
}

/** `DELETE /api/meetings/{id}/audio`: the meeting's audio only; its
 *  transcript and notes stay. A 409 `meeting_busy` throws a MeetingApiError. */
export function deleteMeetingAudio(id: string): Promise<{ deleted: boolean }> {
  return request(`/api/meetings/${enc(id)}/audio`, { method: "DELETE" });
}

export interface MeetingAudioStorage {
  bytes: number;
  meetings: number;
}

/** `GET /api/meetings/audio-storage`: disk used by meetings that still have audio. */
export function getMeetingAudioStorage(): Promise<MeetingAudioStorage> {
  return request("/api/meetings/audio-storage");
}

/** `DELETE /api/meetings/audio-storage`: audio of every finished meeting
 *  (recording, processing and failed meetings keep theirs). */
export function deleteAllMeetingAudio(): Promise<{ deleted: number }> {
  return request("/api/meetings/audio-storage", { method: "DELETE" });
}

export function renameSpeaker(id: string, speakerId: string, name: string | null): Promise<unknown> {
  return postJSON(`/api/meetings/${enc(id)}/speakers/rename`, { speaker_id: speakerId, name });
}

export function mergeSpeakers(id: string, sourceId: string, targetId: string): Promise<unknown> {
  return postJSON(`/api/meetings/${enc(id)}/speakers/merge`, { source_id: sourceId, target_id: targetId });
}

export function undoMerge(id: string, sourceId: string): Promise<unknown> {
  return postJSON(`/api/meetings/${enc(id)}/speakers/undo-merge`, { source_id: sourceId });
}

export function reassignTurn(id: string, turnIndex: number, speakerId: string): Promise<unknown> {
  return postJSON(`/api/meetings/${enc(id)}/speakers/reassign`, { turn_index: turnIndex, speaker_id: speakerId });
}

/** Where moved words sit after an assign-words edit, and who had them before.
 *  Sending the same range back to ``previous_speaker_id`` undoes the edit. */
export interface AssignWordsResult {
  speaker_id: string;
  previous_speaker_id: string;
  turn_index: number;
  first_word: number;
  last_word: number;
}

/** Give words ``firstWord..lastWord`` (inclusive) of one turn to a speaker,
 *  splitting the turn. ``speakerId`` null creates a new unnamed speaker. */
export function assignWords(
  id: string,
  turnIndex: number,
  firstWord: number,
  lastWord: number,
  speakerId: string | null,
): Promise<AssignWordsResult> {
  return postJSON<AssignWordsResult>(`/api/meetings/${enc(id)}/speakers/assign-words`, {
    turn_index: turnIndex,
    first_word: firstWord,
    last_word: lastWord,
    speaker_id: speakerId,
  });
}

/** Where split-off words sit after an edit, and who had them. */
export interface EditTurnSplit {
  speaker_id: string;
  previous_speaker_id: string;
  turn_index: number;
  first_word: number;
  last_word: number;
  /** How many words moved. */
  count: number;
}

/** An edited turn's previous words and, when it split, where the split-off
 *  words went. Sending it back to ``undoEditTurn`` reverses both. */
export interface EditTurnResult {
  turn_index: number;
  previous_words: MeetingWord[];
  split: EditTurnSplit | null;
}

/** Set one turn's text. With ``split``, the words at those character offsets
 *  of ``text`` (equal offsets: from the cursor to the end) go to a speaker;
 *  ``null`` makes a new one. */
export function editTurn(
  id: string,
  turnIndex: number,
  text: string,
  split?: { start: number; end: number; speakerId: string | null },
): Promise<EditTurnResult> {
  return postJSON<EditTurnResult>(`/api/meetings/${enc(id)}/turns/edit`, {
    turn_index: turnIndex,
    text,
    split: split ? { start: split.start, end: split.end, speaker_id: split.speakerId } : null,
  });
}

/** Reverse an ``editTurn``: split-off words go back, then the old words. */
export function undoEditTurn(id: string, result: EditTurnResult): Promise<unknown> {
  return postJSON(`/api/meetings/${enc(id)}/turns/undo-edit`, {
    turn_index: result.turn_index,
    previous_words: result.previous_words,
    split: result.split,
  });
}

export async function speakerSuggestions(id: string, query = ""): Promise<string[]> {
  const res = await request<{ names?: unknown }>(
    `/api/meetings/${enc(id)}/speaker-suggestions?q=${enc(query)}`,
  );
  return Array.isArray(res?.names) ? res.names.filter((n): n is string => typeof n === "string") : [];
}

export function meetingAudioUrl(id: string, download = false): string {
  return `${BASE}/api/meetings/${enc(id)}/audio${download ? "?download=1" : ""}`;
}

/** Playable URL for a meeting's audio. The packaged app's `<audio>` request
 *  reaches the backend as cross-site with no Origin, so it carries a playback
 *  token fetched here through an ordinary Origin-checked request. Never log it. */
export async function meetingPlaybackUrl(id: string): Promise<string> {
  const res = await request<{ token?: unknown }>(`/api/meetings/${enc(id)}/audio/token`);
  if (typeof res?.token !== "string") throw new MeetingApiError(null, "invalid_playback_token");
  return `${meetingAudioUrl(id)}?playback=${encodeURIComponent(res.token)}`;
}

export function meetingExportUrl(id: string): string {
  return `${BASE}/api/meetings/${enc(id)}/export.md`;
}

/** Fetch a meeting file (Markdown export or WAV) as a Blob for saving. */
export async function fetchMeetingFile(url: string): Promise<Blob> {
  const logPath = extractPath(url);
  logApiRequest("GET", logPath);
  const res = await fetch(url);
  if (!res.ok) {
    logApiError("GET", logPath, res.status, "HttpError");
    throw new MeetingApiError(res.status, null);
  }
  return res.blob();
}

// ---------------------------------------------------------------- notes

export type DraftNotesOutcome =
  | { kind: "drafting" }
  | { kind: "edited_sections"; sections: NotesSectionId[] }
  | { kind: "needs_customizable_model" }
  | { kind: "cloud_meeting_consent_required"; provider: string; model: string; lines: string[] }
  | { kind: "enhancement_unavailable" }
  | { kind: "notes_model_unavailable" }
  | { kind: "notes_off" }
  | { kind: "enhancement_cannot_draft" }
  | { kind: "insufficient_memory" }
  | { kind: "no_transcript" }
  | { kind: "meeting_busy" };

/** `POST /draft-notes`. Typed 409 refusals become outcomes; anything else throws. */
export async function draftNotes(
  id: string,
  body: { profile_id?: string; overwrite_edited?: boolean },
): Promise<DraftNotesOutcome> {
  try {
    await postJSON(`/api/meetings/${enc(id)}/draft-notes`, body);
    return { kind: "drafting" };
  } catch (err) {
    if (!(err instanceof MeetingApiError) || err.status !== 409) throw err;
    const b = err.body ?? {};
    switch (err.code) {
      case "edited_sections":
        return {
          kind: "edited_sections",
          sections: Array.isArray(b.sections) ? (b.sections.filter((s) => typeof s === "string") as NotesSectionId[]) : [],
        };
      case "needs_customizable_model":
        return { kind: "needs_customizable_model" };
      case "cloud_meeting_consent_required":
        return {
          kind: "cloud_meeting_consent_required",
          provider: typeof b.provider === "string" ? b.provider : "",
          model: typeof b.model === "string" ? b.model : "",
          // The backend's canonical notice; its hash binds the consent record,
          // so the dialog renders these lines and nothing of its own.
          lines: Array.isArray(b.lines) ? b.lines.filter((l): l is string => typeof l === "string") : [],
        };
      case "enhancement_unavailable":
        return { kind: "enhancement_unavailable" };
      case "notes_model_unavailable":
        return { kind: "notes_model_unavailable" };
      case "notes_off":
        return { kind: "notes_off" };
      case "enhancement_cannot_draft":
        return { kind: "enhancement_cannot_draft" };
      case "insufficient_memory":
        return { kind: "insufficient_memory" };
      case "no_transcript":
        return { kind: "no_transcript" };
      case "meeting_busy":
        return { kind: "meeting_busy" };
      default:
        throw err;
    }
  }
}

/** Record the meeting-notes consent for the current notes route, bound to
 *  the canonical notice the backend returned in `meeting_consent`. */
export function recordNotesConsent(provider: string, model: string): Promise<void> {
  return postJSON("/api/meetings/notes-consent", { provider, model });
}

export function getNotesProfiles(): Promise<NotesProfilesResponse> {
  return request("/api/meetings/notes-profiles");
}
