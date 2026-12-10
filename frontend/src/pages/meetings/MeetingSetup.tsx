import { useEffect, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { AppConfig } from "../../lib/api/config";
import { getEnhancementModels, startBenchmark } from "../../lib/api/enhancement";
import { getNotesProfiles, type NotesModelInfo } from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { subscribeToDownloadEvents } from "../../lib/socket/downloads";
import type { AppEvent } from "../../lib/socket/events";
import { InfoGlyph, PeopleGlyph } from "./icons";
import { NotesModelOptions, notesTarget, targetConnected, useNotesModelFlow, type NotesMode } from "./notesModel";
import { audioRetentionPatch, audioRetentionValue, DETECTION_OPTIONS, UNTIL_PROCESSED, type DetectionMode } from "./MeetingSettings";
import { frostInk, tileSurface } from "./ui";

// First visit to Meetings: what happens when a meeting starts, the notes
// model and how long to keep meeting audio, in place of the empty state until
// Done or Skip. Writes only what the person picks; Skip writes nothing but the
// finished flags (detection stays on its Ask first default).

export const GEMMA_MODEL_ID = "gemma4-e2b-instruct";

const AUDIO_CHOICES: { value: string; label: string }[] = [
  { value: "0", label: "Forever" },
  { value: "365", label: "1 year" },
  { value: "90", label: "90 days" },
  { value: "30", label: "30 days" },
  { value: UNTIL_PROCESSED, label: "Delete after processing" },
];

type GemmaState = "ready" | "missing" | "unchecked" | "downloading" | "checking" | "slow" | "error";

/** What setup preselects. A stored Model or Don't draft notes stays; else
 *  the notes model when its provider is already connected and none was saved;
 *  else Same as Enhancement, unless Enhancement can't draft notes (then
 *  nothing, so Done never saves an unpicked model). */
export function setupPreselection(config: AppConfig, info: NotesModelInfo | null): NotesMode | null {
  if (!info) return null;
  const stored = config.meeting_notes_mode ?? info.mode;
  if (info.lockdown) return stored === "off" ? "off" : "model";
  if (stored === "model" || stored === "off") return stored;
  if (!config.meeting_notes_provider && targetConnected(config, info, notesTarget(config, info).provider)) return "model";
  return info.enhancement.fine_tuned ? null : "enhancement";
}

function formatGb(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

export interface MeetingSetupProps {
  config: AppConfig;
  onCommitConfig: (patch: Partial<AppConfig>) => Promise<void>;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  /** Deterministic QA fixtures: start from this info instead of fetching. */
  initialInfo?: NotesModelInfo | null;
  initialGemma?: GemmaState;
}

export function MeetingSetup({ config, onCommitConfig, subscribe, initialInfo, initialGemma }: MeetingSetupProps) {
  const [info, setInfo] = useState<NotesModelInfo | null>(initialInfo ?? null);
  /** The person's pick; undefined until they pick (the preselection shows). */
  const [choice, setChoice] = useState<NotesMode | null | undefined>(undefined);
  const [audio, setAudio] = useState(() => audioRetentionValue(config));
  const [detection, setDetection] = useState<DetectionMode>(() => config.meeting_detection_mode ?? "ask");
  const [gemma, setGemma] = useState<GemmaState>(initialGemma ?? "ready");
  const [gemmaMb, setGemmaMb] = useState<number | null>(null);
  const [downloaded, setDownloaded] = useState<{ done: number; total: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selected = choice === undefined ? setupPreselection(config, info) : choice;
  const target = notesTarget(config, info);
  const gemmaShown = !!info && (info.lockdown || target.provider === "local");

  useEffect(() => {
    if (initialInfo !== undefined) return;
    let cancelled = false;
    getNotesProfiles()
      .then((res) => {
        if (!cancelled) setInfo(res.notes_model ?? null);
      })
      .catch((err) => console.error(`[Meetings] setup notes model fetch failed error_type=${errorType(err)}`));
    return () => {
      cancelled = true;
    };
  }, [initialInfo]);

  // Gemma's install state and size, for the in-place download.
  useEffect(() => {
    if (initialGemma !== undefined || !info) return;
    if (info.local_ready) {
      setGemma("ready");
      return;
    }
    let cancelled = false;
    getEnhancementModels("local")
      .then((res) => {
        if (cancelled) return;
        const row = res.bundled.find((m) => m.id === GEMMA_MODEL_ID);
        if (row?.disk_mb) setGemmaMb(row.disk_mb);
        const verdict = (config.enhancement_local_gpu_verdicts ?? {})[GEMMA_MODEL_ID];
        const installed = (res.installed_ids ?? []).includes(GEMMA_MODEL_ID);
        setGemma(verdict === "unviable" ? "slow" : installed ? "unchecked" : "missing");
      })
      .catch((err) => {
        console.error(`[Meetings] setup local models fetch failed error_type=${errorType(err)}`);
        if (!cancelled) setGemma("missing");
      });
    return () => {
      cancelled = true;
    };
    // The verdict cache is read once per info load; later verdicts come from the check below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [info, initialGemma]);

  const busyGemma = gemma === "downloading" || gemma === "checking";

  // The download and speed check: the manual benchmark for Gemma only. The
  // backend caches its verdict, so leaving mid-check loses nothing;
  // Enhancement's provider and model are never changed.
  useEffect(() => {
    if (!busyGemma) return;
    const offDownload = subscribeToDownloadEvents(
      subscribe,
      (event) => {
        if (event.type === "download.progress") {
          setDownloaded({ done: event.downloaded ?? 0, total: event.total ?? 0 });
        }
      },
      "local_llm",
    );
    const offBenchmark = subscribe((event) => {
      if (event.type === "benchmark.progress" && event.phase === "running") setGemma("checking");
      if (event.type !== "benchmark.result") return;
      if (event.outcome === "infrastructure_error") {
        setGemma("error");
        return;
      }
      const verdict = event.verdicts?.[GEMMA_MODEL_ID] ?? event.verdict;
      setGemma(verdict === "unviable" ? "slow" : "ready");
      getNotesProfiles()
        .then((res) => setInfo(res.notes_model ?? null))
        .catch((err) => console.error(`[Meetings] setup notes model refresh failed error_type=${errorType(err)}`));
    });
    return () => {
      offDownload();
      offBenchmark();
    };
  }, [busyGemma, subscribe]);

  const startGemma = async () => {
    setDownloaded(null);
    setGemma(gemma === "unchecked" ? "checking" : "downloading");
    try {
      await startBenchmark({ mode: "manual", modelId: GEMMA_MODEL_ID });
    } catch (err) {
      console.error(`[Meetings] setup Gemma check failed error_type=${errorType(err)}`);
      setGemma("error");
    }
  };

  const finish = async (patch: Partial<AppConfig>) => {
    setSaving(true);
    setError(null);
    try {
      await onCommitConfig({ ...patch, meeting_setup_done: true, meeting_consent_shown: true });
    } catch (err) {
      console.error(`[Meetings] setup save failed error_type=${errorType(err)}`);
      setError("Couldn't save these settings. Try again.");
      setSaving(false);
    }
  };
  const flow = useNotesModelFlow({ config, info, commit: onCommitConfig, onInfo: (res) => setInfo(res.notes_model ?? null) });

  // Done saves the notes choice first, with the connection permission a
  // remote model needs (Cancel keeps the panel open, nothing saved) and then
  // the meeting-notes notice; either answer finishes setup.
  const done = async () => {
    setSaving(true);
    setError(null);
    try {
      if (selected && info) {
        const stored = config.meeting_notes_mode ?? info.mode;
        let applied = true;
        if (info.lockdown) {
          if (selected === "off" && stored !== "off") applied = await flow.apply("off", null);
          else if (selected !== "off" && stored === "off") {
            applied = await flow.apply(config.meeting_notes_provider ? "model" : "enhancement", null);
          }
        } else {
          applied = await flow.apply(selected, selected === "model" ? target : null);
        }
        if (!applied) {
          setSaving(false);
          return;
        }
      }
      // The footer's recording reminder covers Record automatically here, so
      // setup needs no separate confirmation.
      await finish({ ...audioRetentionPatch(audio), meeting_detection_mode: detection });
    } catch (err) {
      console.error(`[Meetings] setup save failed error_type=${errorType(err)}`);
      setError("Couldn't save these settings. Try again.");
      setSaving(false);
    }
  };

  // Option 1 without its key opens the picker with the key field ready; Use
  // for notes saves that model and key, and Done selects it.
  const pick = (mode: NotesMode) => {
    if (mode === "model" && info && !info.lockdown && !targetConnected(config, info, target.provider)) {
      void changeModel();
      return;
    }
    setChoice(mode);
  };
  const changeModel = async () => {
    if (await flow.openDialog(target, { selectOnSave: false })) setChoice("model");
  };

  const sizeLabel = gemmaMb ? formatGb(gemmaMb) : null;

  const gemmaAfter = (): ReactNode => {
    if (!gemmaShown) return null;
    switch (gemma) {
      case "missing":
      case "unchecked":
        return (
          <Inset>
            <SecondaryButton type="button" onClick={() => void startGemma()} className="h-7 px-3 text-[12px] font-medium whitespace-nowrap">
              {gemma === "missing" ? `Download${sizeLabel ? ` · ${sizeLabel}` : ""}` : "Check this computer"}
            </SecondaryButton>
            <span>Notes can't be drafted until it's ready.</span>
          </Inset>
        );
      case "downloading":
        return (
          <Inset>
            <span className="whitespace-nowrap">
              {downloaded && downloaded.total > 0
                ? `Downloading Gemma · ${formatGb(downloaded.done / 1048576)} of ${formatGb(downloaded.total / 1048576)}`
                : "Downloading Gemma..."}
            </span>
            <Track fraction={downloaded && downloaded.total > 0 ? downloaded.done / downloaded.total : null} />
          </Inset>
        );
      case "checking":
        return (
          <Inset>
            <span className="whitespace-nowrap">Checking this computer can run it...</span>
            <Track fraction={null} />
          </Inset>
        );
      case "slow":
        return (
          <p className="ml-[39px] mt-1.5 text-[11.5px]" style={{ color: "var(--color-rose-text)" }}>
            This computer is too slow for Gemma. Choose another notes model.
          </p>
        );
      case "error":
        return (
          <Inset>
            <SecondaryButton type="button" onClick={() => void startGemma()} className="h-7 px-3 text-[12px] font-medium whitespace-nowrap">
              Try again
            </SecondaryButton>
            <span>Couldn't set up Gemma.</span>
          </Inset>
        );
      default:
        return null;
    }
  };

  return (
    <section className="px-[22px] pt-[18px] pb-4" style={tileSurface} aria-labelledby="meeting-setup-title" data-testid="meeting-setup">
      <div className="flex gap-3 items-start">
        <div
          className="w-9 h-9 rounded-[12px] flex items-center justify-center shrink-0"
          style={{ background: "color-mix(in srgb, var(--color-frost) 14%, transparent)", color: frostInk }}
        >
          <PeopleGlyph size={18} />
        </div>
        <div>
          <h3 id="meeting-setup-title" className="text-[15px] font-medium text-slate mb-0.5">
            Set up meetings
          </h3>
          <p className="text-[12px] text-steel">You can change these later in Meeting settings.</p>
        </div>
      </div>

      <Group id="meeting-setup-detection" title="When a meeting starts" description="Works with Zoom, Teams, Google Meet, Slack, FaceTime and Webex.">
        <ChoiceTrack
          labelledBy="meeting-setup-detection"
          value={detection}
          options={DETECTION_OPTIONS}
          onChange={(v) => setDetection(v as DetectionMode)}
        />
        {detection !== "ask" && (
          <p className="text-[11.5px] text-steel mt-2" aria-live="polite">
            {detection === "auto"
              ? "Recording starts as soon as a call begins."
              : "Start meetings yourself from the tray or your meeting shortcut."}
          </p>
        )}
      </Group>

      <Group id="meeting-setup-notes" title="Notes model" description="Drafts the summary, decisions and action items. Dictation keeps its own model.">
        <NotesModelOptions
          config={config}
          info={info}
          selected={selected}
          onSelect={pick}
          onChangeModel={() => void changeModel()}
          labelledBy="meeting-setup-notes"
          modelAfter={gemmaAfter()}
        />
      </Group>

      <Group id="meeting-setup-audio" title="Keep meeting audio" description="Used for playback and fixing speakers. Transcripts and notes stay until you delete them.">
        <ChoiceTrack labelledBy="meeting-setup-audio" value={audio} options={AUDIO_CHOICES} onChange={setAudio} dividerBefore={UNTIL_PROCESSED} />
      </Group>

      {error && <p className="mt-3 text-[11.5px]" style={{ color: "var(--color-rose-text)" }}>{error}</p>}

      <div className="flex items-center gap-2 mt-3.5 pt-3" style={{ borderTop: "1px solid var(--tab-rule)" }}>
        <div className="flex-1 min-w-0 flex gap-2 text-[11.5px] text-steel leading-[1.55]">
          <span className="shrink-0 mt-px">
            <InfoGlyph size={14} />
          </span>
          <span>Let people know you're recording. Some places require everyone's consent.</span>
        </div>
        <button
          type="button"
          disabled={saving}
          onClick={() => void finish({})}
          className="h-8 px-3 rounded-full text-[12.5px] font-medium text-steel cursor-pointer hover:text-slate hover:bg-[var(--surface-hover)] disabled:opacity-50 disabled:cursor-default"
        >
          Skip
        </button>
        <PrimaryButton
          disabled={saving || info === null}
          onClick={() => void done()}
          className="h-8 px-4 text-[12.5px]"
        >
          Done
        </PrimaryButton>
      </div>
      {flow.elements}
    </section>
  );
}

function Group({ id, title, description, children }: { id: string; title: string; description: string; children: ReactNode }) {
  return (
    <div className="mt-3.5 pt-3.5" style={{ borderTop: "1px solid var(--tab-rule)" }}>
      <div id={id} className="text-[13px] font-medium text-slate">
        {title}
      </div>
      <p className="text-[12px] text-steel leading-[1.55] mt-0.5">{description}</p>
      {children}
    </div>
  );
}

/** The setup panel's single-choice track, shared by its detection and audio
 *  rows so both read as one control family. */
function ChoiceTrack({
  labelledBy,
  value,
  options,
  onChange,
  dividerBefore,
}: {
  labelledBy: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (value: string) => void;
  dividerBefore?: string;
}) {
  return (
    <div
      className="inline-flex p-[3px] gap-0.5 rounded-full mt-2.5"
      role="radiogroup"
      aria-labelledby={labelledBy}
      style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
    >
      {options.map((a) => (
        <span key={a.value} className="flex">
          {a.value === dividerBefore && <span aria-hidden="true" className="w-px my-1.5 mx-[3px]" style={{ background: "var(--tab-rule)" }} />}
          <button
            type="button"
            role="radio"
            aria-checked={value === a.value}
            onClick={() => onChange(a.value)}
            className={`h-7 px-[13px] rounded-full text-[12px] font-medium cursor-pointer whitespace-nowrap ${value === a.value ? "text-white" : "text-steel hover:text-slate"}`}
            style={value === a.value ? { background: "var(--accent-fill)" } : undefined}
          >
            {a.label}
          </button>
        </span>
      ))}
    </div>
  );
}

function Inset({ children }: { children: ReactNode }) {
  return <div className="ml-[39px] mt-2 flex items-center gap-2.5 text-[11.5px] text-steel">{children}</div>;
}

function Track({ fraction }: { fraction: number | null }) {
  return (
    <span className="flex-1 h-1 rounded overflow-hidden relative" style={{ background: "var(--tab-rule)" }}>
      {fraction === null ? (
        <motion.span
          className="absolute inset-y-0 w-1/3 rounded"
          style={{ background: "linear-gradient(90deg, transparent, var(--color-frost), transparent)" }}
          animate={{ x: ["-100%", "400%"] }}
          transition={{ duration: 1.5, repeat: Infinity, ease: "easeInOut" }}
        />
      ) : (
        <span className="absolute inset-y-0 left-0 rounded" style={{ background: "var(--color-frost)", width: `${Math.round(fraction * 100)}%` }} />
      )}
    </span>
  );
}
