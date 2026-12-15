import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";
import type { SttArtifactId, SttQualityUpdate } from "../lib/api/models";
import type { AppEvent } from "../lib/socket/events";
import { subscribeToDownloadEvents } from "../lib/socket/downloads";
import { formatDownloadSize, qualityUpdateName } from "../lib/modelQualityUpdate";
import { CustomCheckbox } from "./CustomCheckbox";
import { PrimaryButton } from "./PrimaryButton";
import { SecondaryButton } from "./SecondaryButton";
import { DownloadCard } from "./onboarding/DownloadCard";

/* Tells people that an installed speech model had a quality fault, then downloads
   and installs the corrected files. The host decides when it opens. */

const EVENT_KIND = "stt_quality_update";

type Phase = "notice" | "downloading" | "error" | "done";
interface Failure { title: string; message: string }

/** Copy for a refused start or a failed update. */
function failureCopy(reason?: string, restored?: boolean, missingBytes?: number): Failure {
  switch (reason) {
    case "insufficient_disk_space":
      return {
        title: "Not enough space for the update",
        message: `Free up about ${formatDownloadSize(Math.max(missingBytes ?? 0, 1e7))}, then try again. Your current model still works.`,
      };
    case "operation_busy":
      return { title: "Another model change is in progress", message: "Wait for it to finish, then try again." };
    case "install_failed":
      return {
        title: "Couldn't install the update",
        message: restored === false
          ? "Restart Whisperstream to load your current model again."
          : "Your current model still works. Try again, or restart Whisperstream first.",
      };
    default:
      return {
        title: "Couldn't download the update",
        message: "Check your internet connection, then try again. Your current model still works.",
      };
  }
}

/** `fetchJSON` errors read `412: {"reason": ...}`. */
function startFailureCopy(error: unknown): Failure {
  const body = error instanceof Error ? error.message.replace(/^\d+: /, "") : "";
  try {
    const { reason, missing_bytes } = JSON.parse(body);
    return failureCopy(reason, undefined, missing_bytes);
  } catch {
    return failureCopy();
  }
}

/** A dictation waveform whose quiet half carries the app's gold caution mark. */
function QualityIcon() {
  const reduced = useReducedMotion();
  return (
    <div className="relative w-[60px] h-[60px] mx-auto mb-3.5" aria-hidden="true">
      <div
        className="absolute inset-0 rounded-full"
        style={{ background: "radial-gradient(circle, var(--halo-gold) 0%, transparent 70%)", transform: "scale(1.6)" }}
      />
      <svg viewBox="0 0 48 48" fill="none" strokeLinecap="round" strokeLinejoin="round" className="relative w-full h-full">
        <path d="M7 21v6M14 14v20M21 8v32M28 14v7M35 11v10M42 20v6" stroke="var(--color-gold-deep)" strokeWidth="2.25" />
        <motion.g
          initial={reduced ? false : { opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.2, duration: 0.3, ease: [0.2, 0, 0, 1] }}
        >
          <g transform="translate(22 20.5) scale(1.05)" stroke="var(--color-gold-deep)" strokeWidth="1.9">
            <path d="M12 4.2 21 19.5H3Z" fill="var(--surface-modal)" />
            <path d="M12 10v4.2M12 16.9v.01" />
          </g>
        </motion.g>
      </svg>
    </div>
  );
}

interface Props {
  /** Installed models with corrected files. */
  updates: readonly SttQualityUpdate[];
  /** The selected model, which decides what the copy says about dictation. */
  configuredId: SttArtifactId | null;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onStart: (ids: SttArtifactId[]) => Promise<void>;
  onCancelDownload: () => Promise<unknown>;
  /** An update ended, so the installed models may have changed. */
  onSettled: () => void;
  /** Not now, or Done. */
  onClose: () => void;
}

export function ModelQualityUpdateDialog({
  updates, configuredId, subscribe, onStart, onCancelDownload, onSettled, onClose,
}: Props) {
  const titleId = useId();
  const cardRef = useRef<HTMLDivElement>(null);
  const [phase, setPhase] = useState<Phase>("notice");
  const [skipped, setSkipped] = useState<ReadonlySet<SttArtifactId>>(new Set());
  // What the running update covers. `updates` shrinks as models finish.
  const [started, setStarted] = useState<SttArtifactId[]>([]);
  const [installing, setInstalling] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [failure, setFailure] = useState<Failure>(failureCopy);

  const both = updates.length > 1;
  const chosen = updates.filter((update) => !skipped.has(update.id));
  const plural = (phase === "notice" || phase === "error" ? chosen : started).length > 1;
  const inUse = started.some((id) => id === configuredId);
  const size = formatDownloadSize(chosen.reduce((sum, update) => sum + update.download_bytes, 0));

  const onSettledRef = useRef(onSettled);
  useEffect(() => { onSettledRef.current = onSettled; }, [onSettled]);

  useEffect(() => subscribeToDownloadEvents(subscribe, (event) => {
    if (event.type === "download.progress") {
      if (event.total > 0 && event.downloaded >= event.total) setInstalling(true);
      return;
    }
    onSettledRef.current();
    if (event.type === "download.error") setFailure(failureCopy(event.reason, event.restored));
    setPhase(event.type === "download.complete" ? "done" : event.type === "download.error" ? "error" : "notice");
  }, EVENT_KIND), [subscribe]);

  const subscribeToUpdate = useCallback(
    (handler: (event: AppEvent) => void) => subscribeToDownloadEvents(subscribe, handler, EVENT_KIND),
    [subscribe],
  );

  const start = async () => {
    const ids = chosen.map((update) => update.id);
    setStarted(ids);
    setInstalling(false);
    setCancelling(false);
    setPhase("downloading");
    try {
      await onStart(ids);
    } catch (error) {
      setFailure(startFailureCopy(error));
      setPhase("error");
    }
  };

  const cancel = useCallback(() => {
    if (cancelling || installing) return;
    setCancelling(true);
    onCancelDownload().catch(() => setCancelling(false));
  }, [cancelling, installing, onCancelDownload]);

  // Focus follows each step, and the safe action comes first, so a stray Enter
  // never starts a large download.
  useEffect(() => {
    cardRef.current?.querySelector<HTMLButtonElement>("[data-actions] button:not(:disabled)")?.focus();
  }, [phase]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.preventDefault();
        if (phase === "downloading") cancel();
        else onClose();
      } else if (event.key === "Tab") {
        const items = [...(cardRef.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
        const index = items.indexOf(document.activeElement as HTMLButtonElement);
        const next = event.shiftKey ? index - 1 : index + 1;
        if (items.length && (index < 0 || next < 0 || next >= items.length)) {
          event.preventDefault();
          items[event.shiftKey ? items.length - 1 : 0].focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cancel, onClose, phase]);

  const title = {
    notice: `${both ? "Updates" : "Update"} available for ${both || !updates[0] ? "Cohere Transcribe 2" : qualityUpdateName(updates[0].id)}`,
    downloading: installing
      ? `Installing the ${plural ? "updates" : "update"}`
      : `Updating ${plural ? `${started.length} models` : started[0] ? qualityUpdateName(started[0]) : ""}`,
    error: failure.title,
    done: plural ? "Your models are updated" : started[0] ? `${qualityUpdateName(started[0])} is updated` : "",
  }[phase];

  const heading = (className = "") => (
    <h2 id={titleId} className={`font-display text-[18px] font-normal text-slate mb-2.5 ${className}`}>{title}</h2>
  );
  const actions = (children: ReactNode) => (
    <div data-actions className="mt-6 flex items-center justify-end gap-2.5">{children}</div>
  );
  const secondary = (label: string, onClick: () => void) => (
    <SecondaryButton type="button" onClick={onClick} className="px-5 py-2 rounded-full text-[13px] font-medium text-slate">
      {label}
    </SecondaryButton>
  );
  const primary = (label: string, onClick: () => void, disabled = false) => (
    <PrimaryButton type="button" onClick={onClick} disabled={disabled} className="px-5 py-2 text-[13px]">{label}</PrimaryButton>
  );

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-5">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.3 }}
        className="absolute inset-0"
        style={{ background: "var(--backdrop-strong)", backdropFilter: "blur(40px)", WebkitBackdropFilter: "blur(40px)" }}
      />
      <motion.div
        ref={cardRef}
        initial={{ scale: 0.96, opacity: 0, y: 10 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30 }}
        className="relative w-[440px] max-w-full max-h-full overflow-y-auto rounded-[var(--radius-card)] p-7 text-[13px] leading-relaxed text-steel"
        style={{
          background: "var(--surface-modal)",
          backdropFilter: "blur(24px)",
          WebkitBackdropFilter: "blur(24px)",
          border: "1px solid var(--border-emphasis)",
          boxShadow: "var(--shadow-glass)",
        }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        {phase === "notice" && (
          <>
            <QualityIcon />
            {heading("text-center")}
            <p>
              We found a problem with the quantization (compression) of {both ? "these models" : "this model"}.
              It can make some languages and dictations less accurate.
            </p>
            <p className="mt-2.5">
              {both
                ? "The updated models fix this. Their accuracy is comparable to the full-precision (uncompressed) versions."
                : "The updated model fixes this. Its accuracy is comparable to the full-precision (uncompressed) version."}
            </p>
            {both && (
              <ul className="mt-4 rounded-[18px] border border-[var(--border-hairline-steel)] divide-y divide-[var(--border-hairline-steel)]">
                {updates.map((update) => (
                  <li key={update.id}>
                    <label className="flex items-center gap-3 px-3.5 py-2.5 cursor-pointer">
                      <CustomCheckbox
                        checked={!skipped.has(update.id)}
                        onChange={(checked) => setSkipped((current) => {
                          const next = new Set(current);
                          if (checked) next.delete(update.id);
                          else next.add(update.id);
                          return next;
                        })}
                      />
                      <span className="flex-1 font-medium text-slate">
                        {qualityUpdateName(update.id)}
                        {update.id === configuredId && <span className="ml-1.5 text-[12px] font-normal text-steel">In use</span>}
                      </span>
                      <span className="text-[12px] tabular-nums">{formatDownloadSize(update.download_bytes)}</span>
                    </label>
                  </li>
                ))}
              </ul>
            )}
            <p className={`text-slate ${both ? "mt-3" : "mt-2.5"}`} aria-live="polite">
              {both
                ? chosen.length
                  ? `About ${size} in total. You can keep dictating while ${plural ? "they download" : "it downloads"}.`
                  : "Choose at least one model to update."
                : updates[0]?.id === configuredId
                  ? `About ${size}. You can keep dictating while it downloads.`
                  : `About ${size}. You aren't using this model right now.`}
            </p>
            {actions(<>
              {secondary("Not now", onClose)}
              {primary(plural ? "Download updates" : "Download update", start, chosen.length === 0)}
            </>)}
          </>
        )}

        {phase === "downloading" && (
          <>
            {heading("!mb-0")}
            <DownloadCard
              subscribe={subscribeToUpdate}
              hideFooter
              title=""
              subtitle={!inUse
                ? "This won't affect the model you're using."
                : installing ? "Dictation may pause for a moment." : "You can keep dictating with your current model."}
              finalizing={installing}
            />
            <div data-actions className="mt-4 flex justify-end">
              <button
                type="button"
                onClick={cancel}
                disabled={cancelling || installing}
                className="px-4 py-1.5 rounded-full font-medium text-steel hover:text-slate cursor-pointer transition-colors duration-200 disabled:cursor-default disabled:opacity-60"
              >
                {cancelling ? "Cancelling..." : "Cancel"}
              </button>
            </div>
          </>
        )}

        {phase === "error" && (
          <div role="alert">
            {heading()}
            <p>{failure.message}</p>
            {actions(<>{secondary("Not now", onClose)}{primary("Try again", start, chosen.length === 0)}</>)}
          </div>
        )}

        {phase === "done" && (
          <div role="status">
            <div
              className="w-10 h-10 mb-3.5 rounded-full flex items-center justify-center text-mint"
              style={{ background: "var(--halo-mint)" }}
              aria-hidden="true"
            >
              <svg width="18" height="18" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                <path d="M2.5 6.5l2.5 2.5 4.5-5" />
              </svg>
            </div>
            {heading()}
            <p>
              {inUse
                ? "Your next dictation will use the updated model."
                : plural ? "They're ready whenever you switch to them." : "It's ready whenever you switch to it."}
            </p>
            {actions(primary("Done", onClose))}
          </div>
        )}
      </motion.div>
    </div>
  );
}
