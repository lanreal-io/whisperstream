import { useEffect, useState, type ReactNode } from "react";
import { motion } from "framer-motion";
import { Badge } from "../../components/Badge";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { AppConfig } from "../../lib/api/config";
import { getEnhancementModels, startBenchmark } from "../../lib/api/enhancement";
import { getNotesProfiles, type NotesModelInfo } from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { subscribeToDownloadEvents } from "../../lib/socket/downloads";
import type { AppEvent } from "../../lib/socket/events";
import { InfoGlyph, PeopleGlyph } from "./icons";
import { WhereBadge } from "./NotesProfileMenu";
import {
  CUSTOMIZABLE_LABEL,
  enhancementCurrent,
  notesModelChoice,
  notesModelPatch,
  useConnectNotesProvider,
  useNotesModelChooser,
  type NotesModelChoice,
} from "./notesModel";
import { audioRetentionPatch, audioRetentionValue, UNTIL_PROCESSED } from "./MeetingSettings";
import { Banner, frostInk, tileSurface } from "./ui";

// First visit to Meetings: the notes model and how long to keep meeting audio,
// in place of the empty state until Done or Skip. Writes only what the person
// picks; Skip writes nothing but the finished flags.

export const GEMMA_MODEL_ID = "gemma4-e2b-instruct";

const AUDIO_CHOICES: { value: string; label: string }[] = [
  { value: "0", label: "Forever" },
  { value: "365", label: "1 year" },
  { value: "90", label: "90 days" },
  { value: "30", label: "30 days" },
  { value: UNTIL_PROCESSED, label: "Delete after processing" },
];

type GemmaState = "ready" | "missing" | "unchecked" | "downloading" | "checking" | "slow" | "error";

/** Notes go through Gemma: Lockdown, the Customizable model, or Same as
 *  Enhancement when Enhancement runs on this device (Stream-1 Mini borrows
 *  Gemma for notes). Ollama and custom endpoints are not Gemma. */
export function notesUseGemma(info: NotesModelInfo | null, choice: NotesModelChoice): boolean {
  if (info?.lockdown) return true;
  if (choice.provider === "local") return true;
  return !choice.provider && info?.enhancement.kind === "local";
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
  const rec = info && !info.lockdown ? info.recommended : null;
  const recConnected = !!rec && !!info?.providers.some((p) => p.id === rec.provider);
  const [choice, setChoice] = useState<NotesModelChoice | null>(null);
  const [audio, setAudio] = useState(() => audioRetentionValue(config));
  const [gemma, setGemma] = useState<GemmaState>(initialGemma ?? "ready");
  const [gemmaMb, setGemmaMb] = useState<number | null>(null);
  const [downloaded, setDownloaded] = useState<{ done: number; total: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Hydrogen is preselected only when Gemini is already connected; otherwise
  // the current setting stays selected, so Done never writes an unpicked model.
  const selected: NotesModelChoice =
    choice ?? (recConnected && rec ? { provider: rec.provider, model: rec.model } : notesModelChoice(config));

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

  const connect = useConnectNotesProvider((connected) => setChoice(connected));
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
  // A cloud model needs its connection permission first (the same notice
  // Meeting settings shows); Cancel keeps the panel open with nothing saved.
  const chooser = useNotesModelChooser((final) =>
    finish({ ...(info?.lockdown ? {} : notesModelPatch(final)), ...audioRetentionPatch(audio) }),
  );

  const gemmaOn = notesUseGemma(info, selected);
  const isSelected = (c: NotesModelChoice) =>
    selected.provider === c.provider && (!c.provider || c.provider === "local" || selected.model === c.model);
  const sizeLabel = gemmaMb ? formatGb(gemmaMb) : null;

  const gemmaAfter = (): ReactNode => {
    if (!info) return null;
    if (!info.lockdown && selected.provider !== "local") return null;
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

  const gemmaNote =
    gemma === "missing" ? `Runs on this device.${sizeLabel ? ` Needs a ${sizeLabel} download.` : ""}` : "Runs on this device.";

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

      <Group id="meeting-setup-notes" title="Notes model" description="Drafts the summary, decisions and action items. Dictation keeps its own model.">
        <div className="mt-2.5 flex flex-col gap-1.5" role="radiogroup" aria-labelledby="meeting-setup-notes">
          {info?.lockdown ? (
            <Option
              name={CUSTOMIZABLE_LABEL}
              note="Lockdown keeps notes on this device."
              tags={<WhereBadge profile={{ kind: "local" }} />}
              checked
              isStatic
              after={gemmaAfter()}
            />
          ) : (
            <>
              {rec && (
                <Option
                  name={rec.label}
                  note={recConnected ? "Sends the transcript to Google to write notes." : "Add a Gemini API key to use it."}
                  tags={
                    <>
                      <Badge label="Recommended" tone="frost" size="sm" />
                      <WhereBadge profile={{ kind: "cloud" }} />
                    </>
                  }
                  checked={isSelected({ provider: rec.provider, model: rec.model })}
                  onSelect={() => (recConnected ? setChoice({ provider: rec.provider, model: rec.model }) : connect.open(rec))}
                />
              )}
              <Option
                name={CUSTOMIZABLE_LABEL}
                note={gemmaNote}
                tags={<WhereBadge profile={{ kind: "local" }} />}
                checked={isSelected({ provider: "local", model: "" })}
                onSelect={() => setChoice({ provider: "local", model: "" })}
                after={gemmaAfter()}
              />
              <Option
                name="Same as Enhancement"
                note={info ? `Uses ${enhancementCurrent(info)} now.` : undefined}
                tags={info ? <WhereBadge profile={{ kind: info.enhancement.kind === "cloud" ? "cloud" : "local" }} /> : null}
                checked={isSelected({ provider: "", model: "" })}
                onSelect={() => setChoice({ provider: "", model: "" })}
              />
            </>
          )}
        </div>
        {gemmaOn && info && (
          <div className="mt-2">
            <Banner tone="warn">
              <b>Gemma isn't reliable for meeting notes yet.</b> Check its notes against the transcript.
            </Banner>
          </div>
        )}
      </Group>

      <Group id="meeting-setup-audio" title="Keep meeting audio" description="Used for playback and fixing speakers. Transcripts and notes stay until you delete them.">
        <div
          className="inline-flex p-[3px] gap-0.5 rounded-full mt-2.5"
          role="radiogroup"
          aria-labelledby="meeting-setup-audio"
          style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
        >
          {AUDIO_CHOICES.map((a) => (
            <span key={a.value} className="flex">
              {a.value === UNTIL_PROCESSED && <span aria-hidden="true" className="w-px my-1.5 mx-[3px]" style={{ background: "var(--tab-rule)" }} />}
              <button
                type="button"
                role="radio"
                aria-checked={audio === a.value}
                onClick={() => setAudio(a.value)}
                className={`h-7 px-[13px] rounded-full text-[12px] font-medium cursor-pointer whitespace-nowrap ${audio === a.value ? "text-white" : "text-steel hover:text-slate"}`}
                style={audio === a.value ? { background: "var(--accent-fill)" } : undefined}
              >
                {a.label}
              </button>
            </span>
          ))}
        </div>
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
          onClick={() => void chooser.choose(selected)}
          className="h-8 px-4 text-[12.5px]"
        >
          Done
        </PrimaryButton>
      </div>
      {chooser.consentModal}
      {connect.dialog}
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

function Option({
  name,
  note,
  tags,
  checked,
  isStatic,
  onSelect,
  after,
}: {
  name: string;
  note?: string;
  tags?: ReactNode;
  checked: boolean;
  isStatic?: boolean;
  onSelect?: () => void;
  after?: ReactNode;
}) {
  const selectedStyle = checked && !isStatic;
  return (
    <div>
      <button
        type="button"
        role="radio"
        aria-checked={checked}
        aria-disabled={isStatic || undefined}
        onClick={isStatic ? undefined : onSelect}
        className={`w-full flex items-center gap-[11px] text-left px-3 py-2 rounded-[14px] transition-colors duration-150 ${
          isStatic ? "cursor-default" : "cursor-pointer"
        } ${selectedStyle ? "" : "bg-[var(--surface-control)] hover:bg-[var(--surface-hover)] [[data-theme=dark]_&]:bg-[var(--surface-row)] [[data-theme=dark]_&]:hover:bg-[var(--surface-row-hover)]"}`}
        style={{
          border: `1px solid ${selectedStyle ? "color-mix(in srgb, var(--color-frost) 55%, transparent)" : "var(--border-hairline-steel)"}`,
          ...(selectedStyle ? { background: "color-mix(in srgb, var(--color-frost) 14%, transparent)" } : {}),
        }}
      >
        {!isStatic && (
          <span
            aria-hidden="true"
            className="w-4 h-4 rounded-full shrink-0 flex items-center justify-center"
            style={
              checked
                ? { background: "var(--accent-fill)" }
                : { border: "1.5px solid color-mix(in srgb, var(--color-steel) 55%, transparent)" }
            }
          >
            {checked && <span className="w-1.5 h-1.5 rounded-full bg-white" />}
          </span>
        )}
        <span className="flex-1 min-w-0">
          <span className="block text-[13px] text-slate">{name}</span>
          {note && <span className="block text-[11.5px] text-steel mt-px">{note}</span>}
        </span>
        {tags && <span className="flex gap-[5px] items-center shrink-0">{tags}</span>}
      </button>
      {after}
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
