import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { AppConfig } from "../../lib/api/config";
import { inputDevicePatch, inputDeviceValue } from "../../lib/inputDeviceSelection";
import { errorType } from "../../lib/logCapture";
import {
  computerAudioPermissionAction,
  getMeeting,
  patchMeeting,
  renameSpeaker,
  switchMeetingMicrophone,
  type LiveSpeakers,
  type MeetingRecord,
  type MeetingStateSnapshot,
  type MeetingTurn,
} from "../../lib/api/meetings";
import type { AppEvent } from "../../lib/socket/events";
import { parseLiveSpeakers } from "../../lib/socket/meetingEvents";
import { TITLE_BAR_CLEARANCE } from "../../lib/windowChrome";
import { NoteGlyph, StopGlyph } from "./icons";
import {
  formatClock,
  isChannelSpeaker,
  liveSpeakerTurns,
  mergeTurns,
  micSpeakerIds,
  orderedSpeakers,
  speakerNames,
  speakersWithTurns,
  speakerTint,
  turnCount,
} from "./meetingFormat";
import { SourcesLine, sourceDescription, sourceInfo, type MicSwitch } from "./LiveSources";
import { SpeakerCard, SpeakerFilterPill, SpeakerRow } from "./SpeakerRename";
import { EditableTitle } from "./EditableTitle";
import { TranscriptTurns } from "./TranscriptTurns";
import { Banner, RecDot, smallButton, type ToastState } from "./ui";
import { useFollowLatest } from "./useFollowLatest";

// Live view while a meeting records: clock, capture status, provisional
// speakers (renamable), the live transcript and a note dock. Transcript text,
// names, notes and the title are content: never log them.
//
// Speakers: while the streaming diarizer runs, words its turns have reached
// show the streamed speaker; the newest stretch of each channel shows "Not
// identified yet". Without a stream the channels are the speakers, as before.
// The You label is applied only at Stop (it needs the whole meeting).
//
// Layout: the page fills the content card's height. The header stays put, the
// transcript scrolls in its own region and the note composer sits below it,
// so the composer never covers transcript lines.

/** Source names of the channels, for the "Not identified yet" headings. */
const CHANNEL_SOURCES: Record<string, string> = { mic: "Microphone", computer: "Computer audio" };

const LABELS_PROVISIONAL =
  "The transcript appears about 20 seconds behind the conversation. Whisperstream works out who said what when the meeting ends.";
const LABELS_STREAMING =
  "The transcript appears about 20 seconds behind the conversation, and speakers are named about 30 seconds behind. You can name people as they appear.";
// The speaker model a first meeting may still be waiting for. These stay up
// while lines arrive: they are the only explanation of the missing speakers.
const SPEAKER_MODEL_DOWNLOADING =
  "Downloading the speaker model. Speakers are named once it finishes.";
const SPEAKER_MODEL_UNAVAILABLE =
  "Couldn't download the speaker model, so speakers won't be named during this meeting. Whisperstream tries again when the meeting ends.";

interface LiveMeetingProps {
  meetingId: string;
  state: MeetingStateSnapshot;
  elapsed: number;
  micLabel: string;
  /** The app's microphone setting, switchable mid-meeting (one shared mic). */
  mic?: {
    value: string;
    selectionMode: AppConfig["audio_input_device_selection_mode"];
    /** Saves the app's microphone setting after the meeting switched. */
    onSaved: (patch: Partial<AppConfig>) => Promise<void>;
  };
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onEnd: () => void;
  onToast: (toast: Omit<ToastState, "id">) => void;
}

export function LiveMeeting({ meetingId, state, elapsed, micLabel, mic, subscribe, onEnd, onToast }: LiveMeetingProps) {
  const [record, setRecord] = useState<MeetingRecord | null>(null);
  const [liveTurns, setLiveTurns] = useState<MeetingTurn[]>([]);
  const [liveSpeakers, setLiveSpeakers] = useState<LiveSpeakers | null>(null);
  const [rename, setRename] = useState<{ id: string; anchor: HTMLElement } | null>(null);
  // Transcript filter: one speaker's turns only (null shows everyone).
  const [only, setOnly] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [savingNote, setSavingNote] = useState(false);
  const recordRef = useRef<MeetingRecord | null>(null);
  recordRef.current = record;
  const scrollRef = useRef<HTMLDivElement | null>(null);

  // Snapshots arrive from the fetch and from events in any order; the
  // highest version is the newest.
  const keepNewest = useCallback((next: LiveSpeakers | null) => {
    if (next) setLiveSpeakers((prev) => (prev && prev.version > next.version ? prev : next));
  }, []);

  const refresh = useCallback(async () => {
    try {
      const r = await getMeeting(meetingId);
      setRecord(r);
      keepNewest(parseLiveSpeakers(r.live_speakers));
    } catch (err) {
      console.error(`[Meetings] live fetch failed error_type=${errorType(err)}`);
    }
  }, [meetingId, keepNewest]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.type === "meeting.transcript" && event.meeting_id === meetingId) {
          setLiveTurns((prev) => mergeTurns(prev, event.turns));
        } else if (event.type === "meeting.speakers" && event.meeting_id === meetingId) {
          keepNewest({ streaming: event.streaming, version: event.version, spans: event.spans, speaker_model: event.speaker_model });
        } else if (event.type === "meetings.changed" && (event.meeting_id === meetingId || event.meeting_id === null)) {
          void refresh();
        }
      }),
    [subscribe, meetingId, refresh, keepNewest],
  );

  // Streamed speakers are shown once a stream runs or has reported turns.
  const identifying = !!liveSpeakers && (liveSpeakers.streaming || liveSpeakers.spans.length > 0);
  const turns = useMemo(() => {
    const merged = mergeTurns(record?.turns ?? [], liveTurns);
    return identifying && liveSpeakers ? liveSpeakerTurns(merged, liveSpeakers.spans) : merged;
  }, [record, liveTurns, identifying, liveSpeakers]);
  const pending = identifying ? CHANNEL_SOURCES : undefined;
  const speakerModel = liveSpeakers?.speaker_model ?? "ready";
  const allSpeakers = useMemo(
    () => orderedSpeakers(record?.speakers ?? [], turns, true).filter((s) => !identifying || !isChannelSpeaker(s.id)),
    [record, turns, identifying],
  );
  const names = useMemo(() => speakerNames(allSpeakers), [allSpeakers]);
  const speakers = useMemo(() => speakersWithTurns(allSpeakers, turns), [allSpeakers, turns]);
  const tints = useMemo(() => Object.fromEntries(speakers.map((s, i) => [s.id, speakerTint(s.id, i)])), [speakers]);
  const micIds = useMemo(() => micSpeakerIds(turns), [turns]);
  // A filtered speaker can vanish when streamed labels replace channel
  // labels; the filter then clears.
  const shownOnly = only && speakers.some((s) => s.id === only) ? only : null;
  const followed = useMemo(() => ({ turns, shownOnly }), [turns, shownOnly]);
  const onTranscriptScroll = useFollowLatest(scrollRef, followed);

  const toggleFilter = (id: string, anchor: HTMLElement) => {
    setRename(null);
    setOnly(shownOnly === id ? null : id);
    anchor.focus();
  };

  const doRename = async (id: string, name: string) => {
    setRename(null);
    const previous = speakers.find((s) => s.id === id)?.display_name ?? null;
    try {
      await renameSpeaker(meetingId, id, name);
      const n = turnCount(turns, id);
      onToast({
        message: `Renamed to ${name} in ${n} ${n === 1 ? "turn" : "turns"}`,
        undo: () => {
          void renameSpeaker(meetingId, id, previous).then(refresh).catch(() => undefined);
        },
      });
      await refresh();
    } catch (err) {
      console.error(`[Meetings] live rename failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't save that change. Try again." });
    }
  };

  const addNote = async () => {
    const text = note.trim();
    if (!text || savingNote) return;
    setSavingNote(true);
    try {
      const latest = await getMeeting(meetingId);
      const notes = latest.notes ? `${latest.notes.replace(/\s+$/, "")}\n${text}` : text;
      await patchMeeting(meetingId, { notes });
      setNote("");
      onToast({ message: "Note added" });
    } catch (err) {
      console.error(`[Meetings] add note failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't save that change. Try again." });
    } finally {
      setSavingNote(false);
    }
  };

  // Switching moves the meeting first; only a switch that worked changes the
  // app's microphone setting (dictation follows it).
  const micSwitch: MicSwitch | undefined = mic && {
    value: mic.value,
    selectionMode: mic.selectionMode,
    onSwitch: async (device) => {
      const name = device?.name ?? "the system default microphone";
      try {
        await switchMeetingMicrophone(device ? inputDeviceValue(device, mic.selectionMode) : "");
      } catch (err) {
        console.error(`[Meetings] microphone switch failed error_type=${errorType(err)}`);
        throw err;
      }
      try {
        await mic.onSaved(inputDevicePatch(device, mic.selectionMode));
        onToast({ message: `Recording with ${name}` });
      } catch (err) {
        console.error(`[Meetings] microphone setting save failed error_type=${errorType(err)}`);
        onToast({ message: `Recording with ${name}. Couldn't save it as your microphone.` });
      }
    },
  };
  const sources = [
    sourceInfo("mic", state.mic, micLabel),
    sourceInfo("computer", state.computer, null, !!state.computer_audio_silent_suspect),
  ];
  // Screen readers hear a source problem when it starts, not every status.
  const sourceProblems = sources.filter((s) => s.tone === "bad" || s.tone === "warn").map(sourceDescription).join(". ");
  const renameSpeakerRow = rename ? speakers.find((s) => s.id === rename.id) : undefined;

  return (
    <div className="relative h-full flex flex-col">
      <div className="flex-none space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div className="flex-1 min-w-[200px]">
            <div className="flex items-center gap-3 min-w-0 text-[11px]">
              <span className="inline-flex items-center gap-[7px] shrink-0 font-medium uppercase tracking-[0.06em]" style={{ color: "var(--color-rose-text)" }}>
                <RecDot />
                Recording
              </span>
              <span aria-hidden className="w-px h-3 shrink-0" style={{ background: "var(--divider)" }} />
              <SourcesLine sources={sources} mic={micSwitch} />
            </div>
            <div className="flex items-baseline gap-3.5 mt-2 min-w-0">
              <span className="font-display font-light text-[30px] leading-none tabular-nums text-slate" aria-label="Elapsed time">
                {formatClock(elapsed)}
              </span>
              <EditableTitle meetingId={meetingId} title={record?.title ?? ""} size="live" onSaved={refresh} onError={() => onToast({ message: "Couldn't save that change. Try again." })} />
            </div>
          </div>
          <div className={`flex items-center justify-end gap-1.5 min-w-0 ${TITLE_BAR_CLEARANCE}`}>
            <PrimaryButton onClick={onEnd} className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px] shrink-0 ml-1">
              <StopGlyph size={12} />
              End meeting
            </PrimaryButton>
          </div>
        </div>
        <span className="sr-only" role="status">
          {sourceProblems}
        </span>

        {state.computer_audio_silent_suspect && <SilentComputerAudioHint />}

        {speakers.length > 0 && (
          <SpeakerRow
            label="Speakers so far"
            speakers={speakers.map((s) => ({ id: s.id, name: names[s.id], tint: tints[s.id] ?? 1, unnamed: !s.display_name }))}
            only={shownOnly}
            openId={rename?.id ?? null}
            dashed
            onOpenCard={(id, anchor) => setRename({ id, anchor })}
          />
        )}

        {shownOnly ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <SpeakerFilterPill
              name={names[shownOnly]}
              tint={tints[shownOnly] ?? 1}
              shown={turnCount(turns, shownOnly)}
              total={turns.length}
              onClear={() => setOnly(null)}
            />
            {identifying && <span className="text-[11px] text-steel">Their newest turns appear once they're identified.</span>}
          </div>
        ) : speakerModel === "downloading" ? (
          <Banner>{SPEAKER_MODEL_DOWNLOADING}</Banner>
        ) : speakerModel === "unavailable" ? (
          <Banner tone="warn">{SPEAKER_MODEL_UNAVAILABLE}</Banner>
        ) : turns.length === 0 ? (
          // Only while nothing has been transcribed: once lines arrive, the
          // "Not identified yet" headings carry the delay on their own.
          <Banner>{identifying ? LABELS_STREAMING : LABELS_PROVISIONAL}</Banner>
        ) : null}
      </div>

      {/* The transcript's own scroll region ends above the composer. Scroll
          anchoring is manual (useFollowLatest), the same in every WebView. */}
      <div
        ref={scrollRef}
        onScroll={onTranscriptScroll}
        data-testid="live-transcript-scroll"
        className="flex-1 min-h-0 overflow-y-auto mt-1 pb-3"
        style={{
          overflowAnchor: "none",
          // Lines scrolling out under the banner fade instead of being cut.
          maskImage: "linear-gradient(to bottom, transparent 0, #000 14px)",
          WebkitMaskImage: "linear-gradient(to bottom, transparent 0, #000 14px)",
        }}
      >
        <TranscriptTurns
          turns={turns}
          names={names}
          tints={tints}
          provisional
          typing
          pending={pending}
          pendingIdentifying={speakerModel !== "downloading"}
          only={shownOnly}
          onNameClick={(id, anchor) => setRename({ id, anchor })}
        />
      </div>

      <div
        data-testid="live-note-composer"
        className="flex-none flex gap-2 items-center py-1.5 pr-1.5 pl-3.5 rounded-full"
        style={{
          background: "linear-gradient(var(--surface-overlay), var(--surface-overlay)), var(--color-canvas)",
          border: "1px solid var(--border-hairline-steel)",
          boxShadow: "var(--shadow-glass-sm)",
        }}
      >
        <span className="text-steel"><NoteGlyph size={14} /></span>
        <input
          value={note}
          onChange={(e) => setNote(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void addNote();
            }
          }}
          placeholder="Type a note. It's saved with this meeting, separate from the transcript."
          aria-label="Meeting note"
          className="flex-1 min-w-0 bg-transparent text-[13px] text-slate placeholder:text-[color-mix(in_srgb,var(--color-steel)_60%,transparent)]"
        />
        <SecondaryButton type="button" disabled={!note.trim() || savingNote} onClick={() => void addNote()} className={smallButton}>
          Add note
        </SecondaryButton>
      </div>

      {rename && renameSpeakerRow && (
        <SpeakerCard
          anchor={rename.anchor}
          meetingId={meetingId}
          label={names[rename.id]}
          currentName={renameSpeakerRow.display_name ?? ""}
          tint={tints[rename.id] ?? 1}
          live
          turns={turnCount(turns, rename.id)}
          source={micIds.has(rename.id) ? "mic" : "computer"}
          usedNames={speakers.map((s) => names[s.id])}
          onRename={(name) => void doRename(rename.id, name)}
          onClose={() => setRename(null)}
          filtered={shownOnly === rename.id}
          onToggleFilter={() => toggleFilter(rename.id, rename.anchor)}
        />
      )}
    </div>
  );
}

// Mac: the tap has delivered only digital silence while something plays and
// the permission could not be confirmed. A quiet call looks the same, so this
// is a gentle hint; recording continues either way.
function SilentComputerAudioHint() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const open = async () => {
    setBusy(true);
    setError(null);
    try {
      const outcome = await computerAudioPermissionAction("open-settings");
      if (outcome.status === "failed") setError("Couldn't open System Settings. Open it from the Apple menu.");
    } catch (err) {
      console.error(`[Meetings] computer audio settings failed error_type=${errorType(err)}`);
      setError("Couldn't reach Whisperstream. Try again.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div data-testid="computer-audio-silent-hint">
      <Banner>
        <div className="flex items-center justify-between gap-3">
          <span>
            Computer audio has been silent. If you can hear the call, allow Whisperstream under System Audio Recording Only.
            {error && <span className="block" style={{ color: "var(--color-rose-text)" }}>{error}</span>}
          </span>
          <SecondaryButton type="button" disabled={busy} onClick={() => void open()} className={`${smallButton} shrink-0`}>
            Open System Settings
          </SecondaryButton>
        </div>
      </Banner>
    </div>
  );
}
