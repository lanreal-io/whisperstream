import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { HoverTooltip } from "../../components/HoverTooltip";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import { errorType } from "../../lib/logCapture";
import {
  listMeetings,
  type MeetingStateSnapshot,
  type MeetingSummary,
  type MeetingsAvailability,
} from "../../lib/api/meetings";
import type { AppEvent } from "../../lib/socket/events";
import { TITLE_BAR_CLEARANCE } from "../../lib/windowChrome";
import { GearGlyph, MicGlyph, PeopleGlyph, SearchGlyph, ShieldGlyph, SpeakerGlyph, StopGlyph } from "./icons";
import {
  firstSummary,
  formatClock,
  formatMeetingLength,
  formatMeetingWhen,
  meetingTitle,
  speakerNames,
  speakerTint,
} from "./meetingFormat";
import { Banner, MiniSpeakerChip, RecDot, inputSurface, smallButton, tileSurface } from "./ui";

// Meetings tab home: header, recording banner, search and meeting cards.
// Titles, names, summaries and the search query are content: never log them.

const PAGE_SIZE = 50;

export function failureText(reason: string | null): string {
  switch (reason) {
    case "no_audio":
      return "No audio was recorded.";
    case "transcription_failed":
      return "Couldn't transcribe this meeting.";
    case "diarization_models_unavailable":
    case "diarization_failed":
      return "Couldn't work out who spoke. The transcript is saved.";
    default:
      return "Couldn't finish this meeting.";
  }
}

export function sourcesText(state: MeetingStateSnapshot): string {
  const mic = state.mic !== null && state.mic !== "disabled";
  const computer = state.computer !== null && state.computer !== "disabled";
  if (mic && computer) return "Microphone and computer audio";
  if (computer) return "Computer audio only";
  return "Microphone only";
}

interface MeetingsListProps {
  state: MeetingStateSnapshot | null;
  /** Live elapsed seconds of the recording meeting. */
  elapsed: number;
  recordingTitle: string;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onStart: () => void;
  onOpen: (id: string) => void;
  onEnd: () => void;
  onOpenSettings: () => void;
  onOpenTranscripts: () => void;
  /** The first-visit setup, shown in place of the empty state until it is
   *  finished or skipped. */
  setup?: ReactNode;
}

export function MeetingsList({
  state,
  elapsed,
  recordingTitle,
  subscribe,
  onStart,
  onOpen,
  onEnd,
  onOpenSettings,
  onOpenTranscripts,
  setup,
}: MeetingsListProps) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<MeetingSummary[] | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  const [availability, setAvailability] = useState<MeetingsAvailability>("ready");
  const [loadFailed, setLoadFailed] = useState(false);
  const generation = useRef(0);

  const load = useCallback(async (q: string) => {
    const gen = ++generation.current;
    try {
      const res = await listMeetings({ q: q.trim() || undefined, limit: PAGE_SIZE });
      if (gen !== generation.current) return;
      setItems(res.items);
      setCursor(res.next_cursor);
      setAvailability(res.availability);
      setLoadFailed(false);
    } catch (err) {
      if (gen !== generation.current) return;
      console.error(`[Meetings] list failed error_type=${errorType(err)}`);
      setLoadFailed(true);
      setItems((prev) => prev ?? []);
    }
  }, []);

  // Debounced search; immediate on first load.
  const queryRef = useRef(query);
  queryRef.current = query;
  const firstLoad = useRef(true);
  useEffect(() => {
    if (firstLoad.current) {
      firstLoad.current = false;
      void load(query);
      return;
    }
    const t = setTimeout(() => void load(query), 250);
    return () => clearTimeout(t);
  }, [query, load]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.type === "meetings.changed" || event.type === "transcripts.locked") void load(queryRef.current);
      }),
    [subscribe, load],
  );

  const loadMore = async () => {
    if (cursor == null) return;
    try {
      const res = await listMeetings({ q: query.trim() || undefined, before: cursor, limit: PAGE_SIZE });
      setItems((prev) => [...(prev ?? []), ...res.items]);
      setCursor(res.next_cursor);
    } catch (err) {
      console.error(`[Meetings] list more failed error_type=${errorType(err)}`);
    }
  };

  const recording = state?.phase === "recording";
  const recordingId = recording ? state?.meeting_id : null;
  const visible = (items ?? []).filter((m) => m.id !== recordingId);
  const searching = query.trim().length > 0;
  const unreadable = availability === "not-decryptable" || availability === "key-error";
  const historyOff = availability === "unavailable";
  const empty = items !== null && visible.length === 0 && !searching && !recording && !historyOff && !unreadable && !loadFailed;

  // While the first-visit setup shows, Done or Skip is the only way on: a
  // Start meeting button there could read as finishing setup and drop its
  // unsaved choices. It returns once setup is done.
  const showingSetup = empty && !!setup;
  const header = (
    <div className="flex items-start justify-between gap-3">
      <div>
        <h2 className="text-[18px] font-medium text-slate mb-1">Meetings</h2>
        <p className="text-[12px] text-steel leading-relaxed">Calls and in-person meetings, transcribed on this device.</p>
      </div>
      {!showingSetup && <div className={`shrink-0 ${TITLE_BAR_CLEARANCE}`}>
        {recording ? (
          <HoverTooltip content="A meeting is already recording" side="bottom-right">
            <PrimaryButton disabled className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
              <PeopleGlyph size={14} />
              Start meeting
            </PrimaryButton>
          </HoverTooltip>
        ) : (
          <PrimaryButton onClick={onStart} className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
            <PeopleGlyph size={14} />
            Start meeting
          </PrimaryButton>
        )}
      </div>}
    </div>
  );

  if (showingSetup) {
    return (
      <div className="space-y-4">
        {header}
        {setup}
      </div>
    );
  }

  if (empty) {
    return (
      <div className="space-y-4">
        {header}
        <div className="text-center pt-11 pb-2">
          <div
            className="w-[120px] h-[120px] mx-auto mb-5 flex items-center justify-center rounded-[var(--radius-card)]"
            style={{ background: "var(--surface-control)", boxShadow: "var(--shadow-glass-sm)", color: "color-mix(in srgb, var(--color-steel) 55%, transparent)" }}
          >
            <PeopleGlyph size={46} />
          </div>
          <h2 className="font-display text-[18px] font-medium text-slate mb-2">No meetings yet</h2>
          <p className="text-[12px] text-steel max-w-[380px] mx-auto mb-[18px] leading-relaxed">
            Record a call or an in-person meeting. Whisperstream transcribes it on this device, works out who said what, and drafts
            notes you can edit.
          </p>
          <PrimaryButton onClick={onStart} className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
            <PeopleGlyph size={14} />
            Start meeting
          </PrimaryButton>
          <div className="flex justify-center gap-4 mt-[18px] text-[11px] text-steel">
            <span className="inline-flex items-center gap-[5px]"><MicGlyph size={13} />Your microphone</span>
            <span className="inline-flex items-center gap-[5px]"><SpeakerGlyph size={13} />Sound from your computer</span>
            <span className="inline-flex items-center gap-[5px]"><ShieldGlyph size={13} />Stays on this device</span>
          </div>
          <button
            type="button"
            onClick={onOpenSettings}
            className="inline-flex items-center gap-1.5 mt-4 text-[12px] text-steel hover:text-slate cursor-pointer"
          >
            <GearGlyph size={13} />
            Meeting settings
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {header}

      {recording && state && (
        <div
          className="flex items-center gap-3 py-2.5 pl-3.5 pr-2.5 rounded-[var(--radius-row)]"
          style={{
            background: "color-mix(in srgb, var(--color-rose) 9%, transparent)",
            border: "1px solid color-mix(in srgb, var(--color-rose) 32%, transparent)",
          }}
        >
          <RecDot />
          <div className="flex-1 min-w-0">
            <div className="text-[13px] font-medium text-slate truncate">Recording now: {recordingTitle}</div>
            <div className="text-[11.5px] text-steel">
              <span className="font-mono tabular-nums">{formatClock(elapsed)}</span> · {sourcesText(state)}
            </div>
          </div>
          <SecondaryButton type="button" onClick={() => recordingId && onOpen(recordingId)} className={smallButton}>
            Open
          </SecondaryButton>
          <PrimaryButton onClick={onEnd} className="inline-flex items-center gap-1.5 h-7 px-2.5 text-[12px]">
            <StopGlyph size={12} />
            End meeting
          </PrimaryButton>
        </div>
      )}

      <div className="flex items-center gap-2">
        <label className="flex-1 min-w-[180px] h-9 flex items-center gap-2 px-3 frost-field-group" style={inputSurface}>
          <span className="text-steel"><SearchGlyph size={14} /></span>
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search titles and notes..."
            aria-label="Search titles and notes"
            className="flex-1 min-w-0 bg-transparent text-[13px] text-slate placeholder:text-steel/60 outline-none"
          />
        </label>
        <SecondaryButton
          type="button"
          onClick={onOpenSettings}
          aria-label="Meeting settings"
          className="w-9 h-9 rounded-full inline-flex items-center justify-center text-steel hover:text-slate"
        >
          <GearGlyph size={14} />
        </SecondaryButton>
      </div>

      {historyOff && (
        <Banner tone="warn">
          <b>Meeting history is off.</b> Turn on saving in Transcripts to record meetings.{" "}
          <button type="button" onClick={onOpenTranscripts} className="underline underline-offset-2 cursor-pointer text-slate">
            Open Transcripts
          </button>
        </Banner>
      )}
      {unreadable && <Banner tone="err">Meetings can't be read on this device right now.</Banner>}
      {loadFailed && <Banner tone="err">Couldn't load meetings. Try again in a moment.</Banner>}

      <div className="space-y-2.5">
        {visible.map((m) => (
          <MeetingCard key={m.id} meeting={m} state={state} onOpen={() => onOpen(m.id)} />
        ))}
      </div>
      {searching && items !== null && visible.length === 0 && !loadFailed && (
        <p className="text-[12px] text-steel text-center pt-2">No meetings match your search.</p>
      )}
      {cursor != null && (
        <div className="flex justify-center">
          <SecondaryButton type="button" onClick={() => void loadMore()} className={smallButton}>
            Show more
          </SecondaryButton>
        </div>
      )}
    </div>
  );
}

function MeetingCard({ meeting, state, onOpen }: { meeting: MeetingSummary; state: MeetingStateSnapshot | null; onOpen: () => void }) {
  const processing =
    meeting.state === "processing" || meeting.state === "recovering" || meeting.state === "recording" ||
    state?.processing?.meeting_id === meeting.id;
  const progress = state?.processing?.meeting_id === meeting.id ? state.processing.progress : null;
  const pct = progress && progress.total > 0 ? Math.round((100 * progress.done) / progress.total) : null;
  const names = speakerNames(meeting.speakers);
  const summary = firstSummary(meeting);
  return (
    <button
      type="button"
      onClick={onOpen}
      className="w-full text-left px-4 py-3 cursor-pointer transition-[background] duration-200 hover:[background:var(--surface-tile-hover)]"
      style={tileSurface}
    >
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[14px] font-medium text-slate truncate">{meetingTitle(meeting)}</span>
        {meeting.duration_ms != null && <span className="text-[11px] text-steel whitespace-nowrap">{formatMeetingLength(meeting.duration_ms)}</span>}
      </div>
      <div className="text-[11px] mt-0.5" style={{ color: "color-mix(in srgb, var(--color-steel) 75%, transparent)" }}>
        {formatMeetingWhen(meeting.created_at)}
      </div>
      {!processing && meeting.state === "failed" && (
        <div className="text-[12.5px] mt-[3px]" style={{ color: "var(--color-rose-text)" }}>{failureText(meeting.failure_reason)}</div>
      )}
      {!processing && summary && <div className="text-[12.5px] text-steel mt-[3px] truncate">{summary}</div>}
      <div className="flex flex-wrap gap-1 mt-[9px] items-center">
        {processing ? (
          <span className="inline-flex items-center gap-1.5 text-[11px] text-steel">
            <span className="w-16 h-[3px] rounded-[3px] overflow-hidden" style={{ background: "var(--tab-rule)" }}>
              <span className="block h-full" style={{ width: `${pct ?? 8}%`, background: "var(--color-frost)" }} />
            </span>
            Finding speakers
          </span>
        ) : (
          meeting.speakers.map((s, i) => (
            <MiniSpeakerChip key={s.id} name={names[s.id]} tint={speakerTint(s.id, i)} unnamed={!s.display_name} />
          ))
        )}
      </div>
    </button>
  );
}
