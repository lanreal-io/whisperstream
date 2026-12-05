import { useMemo } from "react";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { MeetingRecord, MeetingStateSnapshot, ProcessingStep } from "../../lib/api/meetings";
import { BackGlyph, CheckGlyph } from "./icons";
import { formatMeetingLength, formatMeetingWhen, meetingTitle, orderedSpeakers, speakerNames, speakerTint } from "./meetingFormat";
import { TranscriptTurns } from "./TranscriptTurns";
import { Banner, smallButton, tileSurface } from "./ui";

// "Finishing your meeting": the speaker pass after a meeting ends. Steps come
// from the content-free meeting.state processing snapshot.

type StepState = "done" | "run" | "wait";

const ORDER: ProcessingStep[] = ["finishing", "transcribing", "downloading_models", "diarizing", "saving"];

interface ProcessingViewProps {
  record: MeetingRecord | null;
  state: MeetingStateSnapshot | null;
  /** "Meeting notes · Local" when notes will be drafted automatically ("" while
   *  the profile loads); null hides the step. */
  notesLabel: string | null;
  onBack: () => void;
}

export function ProcessingView({ record, state, notesLabel, onBack }: ProcessingViewProps) {
  const processing = state?.processing?.meeting_id === record?.id ? state?.processing ?? null : null;
  const step = processing?.step ?? null;
  const idx = step ? ORDER.indexOf(step) : -1;
  const progress = processing?.progress ?? null;
  const pct = progress && progress.total > 0 ? Math.round((100 * progress.done) / progress.total) : null;

  const saveState: StepState = idx > 1 ? "done" : step === "finishing" || step === "transcribing" ? "run" : "wait";
  const saveLabel =
    step === "transcribing" ? "Transcribing the recording" : saveState === "done" ? "Transcript and audio saved" : "Saving transcript and audio";
  const checkState: StepState = idx > 3 ? "done" : step === "diarizing" || step === "downloading_models" ? "run" : "wait";
  const checkLabel = step === "downloading_models" ? "Downloading the speaker model" : "Checking who spoke when";
  const labelState: StepState = step === "saving" ? "run" : "wait";

  const turns = record?.turns ?? [];
  const allSpeakers = useMemo(() => orderedSpeakers(record?.speakers ?? [], turns, true), [record, turns]);
  const names = useMemo(() => speakerNames(allSpeakers), [allSpeakers]);
  const tints = useMemo(() => Object.fromEntries(allSpeakers.map((s, i) => [s.id, speakerTint(s.id, i)])), [allSpeakers]);

  return (
    <div className="space-y-4">
      <BackLink onClick={onBack} />
      <div className="-mt-1">
        <h2 className="text-[18px] font-medium text-slate mb-[3px]">{record ? meetingTitle(record) : ""}</h2>
        {record && (
          <div className="text-[11px]" style={{ color: "color-mix(in srgb, var(--color-steel) 75%, transparent)" }}>
            {formatMeetingWhen(record.created_at)}
            {record.duration_ms != null && ` · ${formatMeetingLength(record.duration_ms)}`} · Recording ended
          </div>
        )}
      </div>

      <div className="px-[18px] py-4" style={tileSurface} aria-live="polite">
        <div className="flex items-center justify-between mb-2">
          <div className="text-[14px] font-medium text-slate">Finishing your meeting</div>
        </div>
        <Step state={saveState} label={saveLabel} aside={saveState === "done" && record?.duration_ms != null ? formatMeetingLength(record.duration_ms) : undefined} />
        <Step state={checkState} label={checkLabel} aside={checkState === "run" && pct != null ? `${pct}%` : undefined} />
        {checkState === "run" && pct != null && (
          <div className="h-1 rounded overflow-hidden mt-1 ml-7" style={{ background: "var(--tab-rule)" }}>
            <div className="h-full" style={{ width: `${pct}%`, background: "var(--accent-fill)" }} />
          </div>
        )}
        <Step state={labelState} label="Updating speaker labels" />
        {notesLabel !== null && <Step state="wait" label="Drafting notes" aside={notesLabel || undefined} />}
        <div className="flex items-center gap-2 mt-3">
          <SecondaryButton type="button" onClick={onBack} className={smallButton}>
            Keep working
          </SecondaryButton>
          <span className="text-[11px]" style={{ color: "color-mix(in srgb, var(--color-steel) 75%, transparent)" }}>
            It'll appear in Meetings when it's ready.
          </span>
        </div>
      </div>

      {turns.length > 0 && (
        <>
          <Banner>You can read the live transcript now. Speaker labels may change when this finishes.</Banner>
          <TranscriptTurns turns={turns} names={names} tints={tints} provisional dim />
        </>
      )}
    </div>
  );
}

function Step({ state, label, aside }: { state: StepState; label: string; aside?: string }) {
  return (
    <div className={`flex items-center gap-2.5 text-[13px] py-[5px] ${state === "wait" ? "text-steel" : "text-slate"}`}>
      <span
        className={`w-[18px] h-[18px] rounded-full flex items-center justify-center shrink-0 ${state === "run" ? "animate-spin" : ""}`}
        style={
          state === "done"
            ? { background: "color-mix(in srgb, var(--color-mint) 18%, transparent)", color: "var(--color-mint)" }
            : state === "run"
              ? { border: "2px solid color-mix(in srgb, var(--color-frost) 30%, transparent)", borderTopColor: "var(--color-frost)" }
              : { border: "1.5px dashed color-mix(in srgb, var(--color-steel) 45%, transparent)" }
        }
      >
        {state === "done" && <CheckGlyph size={10} />}
      </span>
      {label}
      {aside && <span className="ml-auto text-[11px] text-steel">{aside}</span>}
    </div>
  );
}

export function BackLink({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className="inline-flex items-center gap-1 text-[12px] text-steel hover:text-slate cursor-pointer">
      <BackGlyph size={12} />
      Meetings
    </button>
  );
}
