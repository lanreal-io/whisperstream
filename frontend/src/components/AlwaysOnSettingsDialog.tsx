import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { motion } from "framer-motion";
import { RangeInput } from "./RangeInput";
import { SliderField } from "./SliderField";
import { Toggle } from "./Toggle";
import type { AppConfig } from "../lib/api/config";

/**
 * Always-on timing settings, opened from the gear beside the Always-on
 * shortcut in Controls > Advanced. Values persist on change (no Save), like
 * Agents and Meeting settings. The shell is copied from `HudConfigModal`, not
 * imported (dialog family: copy, do not DRY).
 */

export const PAUSE_RANGE = { min: 0.5, max: 5, fallback: 1.5 } as const;
export const CHUNK_RANGE = { min: 5, max: 30, fallback: 10 } as const;

const cardStyle: React.CSSProperties = {
  background: "var(--surface-modal)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
  fontFamily: "var(--font-agent)",
};

const backdropStyle: React.CSSProperties = {
  background: "var(--backdrop-strong)",
  backdropFilter: "blur(40px)",
  WebkitBackdropFilter: "blur(40px)",
};

const XGlyph = () => (
  <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor"
    strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
    <path d="M3 3l6 6M9 3l-6 6" />
  </svg>
);

/** One decimal, clamped into range. Non-numbers return null. */
export function parseSeconds(raw: string, min: number, max: number): number | null {
  const value = Number(raw.trim().replace(/s$/i, "").trim());
  if (raw.trim() === "" || !Number.isFinite(value)) return null;
  return Math.min(max, Math.max(min, Math.round(value * 10) / 10));
}

function Row({ title, description, descriptionId, children }: {
  title: string; description: string; descriptionId: string; children: ReactNode;
}) {
  return (
    <div className="flex min-h-[44px] items-center justify-between gap-6 py-1.5">
      <div className="min-w-0">
        <span className="text-[13px] font-medium text-slate">{title}</span>
        <p id={descriptionId} className="mt-0.5 text-[11px] leading-relaxed text-steel">
          {description}
        </p>
      </div>
      <div className="flex shrink-0 items-center justify-end">{children}</div>
    </div>
  );
}

/** A 0.1 s slider whose value box also takes typed seconds. */
function SecondsSlider({ title, description, range, value, onChange }: {
  title: string;
  description: string;
  range: { min: number; max: number };
  value: number;
  onChange: (value: number) => void;
}) {
  const descriptionId = useId();
  const [draft, setDraft] = useState(value.toFixed(1));
  useEffect(() => setDraft(value.toFixed(1)), [value]);
  const commit = () => {
    const next = parseSeconds(draft, range.min, range.max);
    if (next === null) {
      setDraft(value.toFixed(1));
      return;
    }
    setDraft(next.toFixed(1));
    if (next !== value) onChange(next);
  };
  return (
    <Row title={title} description={description} descriptionId={descriptionId}>
      <SliderField
        className="w-[240px]"
        value={
          <label className="flex shrink-0 items-center gap-1 text-[11px] text-steel">
            <input
              type="text"
              inputMode="decimal"
              aria-label={`${title} in seconds`}
              aria-describedby={descriptionId}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onBlur={commit}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  commit();
                }
              }}
              className="w-12 rounded-lg border border-[var(--border-hairline-steel)] bg-[var(--surface-raised)] px-1.5 py-1 text-right text-[12px] font-medium text-slate tabular-nums"
            />
            s
          </label>
        }
      >
        <RangeInput
          ariaLabel={title}
          ariaValueText={`${value.toFixed(1)} seconds`}
          min={range.min}
          max={range.max}
          step={0.1}
          value={value}
          onChange={(next) => onChange(Math.round(next * 10) / 10)}
          className=""
        />
      </SliderField>
    </Row>
  );
}

export interface AlwaysOnSettingsDialogProps {
  open: boolean;
  onClose: () => void;
  config: Pick<AppConfig, "always_on_pause_s" | "always_on_streaming" | "always_on_chunk_s">;
  onConfigChange: (patch: Partial<AppConfig>) => void;
}

export function AlwaysOnSettingsDialog({ open, onClose, config, onConfigChange }: AlwaysOnSettingsDialogProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const streamingDescriptionId = useId();

  useEffect(() => {
    if (!open) return;
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const pause = config.always_on_pause_s ?? PAUSE_RANGE.fallback;
  const streaming = config.always_on_streaming ?? false;
  const chunk = config.always_on_chunk_s ?? CHUNK_RANGE.fallback;

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.4 }}
        className="absolute inset-0"
        style={backdropStyle}
        onClick={onClose}
      />
      <motion.div
        initial={{ scale: 0.92, opacity: 0, y: 12 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
        className="relative w-[600px] max-w-[calc(100vw-40px)] rounded-[var(--radius-card)] p-7"
        style={cardStyle}
        role="dialog"
        aria-modal
        aria-labelledby="always-on-settings-title"
        aria-describedby="always-on-settings-intro"
      >
        <button
          ref={closeRef}
          type="button"
          onClick={onClose}
          aria-label="Close"
          className="absolute right-4 top-4 flex h-6 w-6 cursor-pointer items-center justify-center rounded-full text-steel/60 transition-colors hover:text-slate"
        >
          <XGlyph />
        </button>
        <h2 id="always-on-settings-title" className="pr-8 text-[15px] font-semibold text-slate">
          Always-on settings
        </h2>
        <p id="always-on-settings-intro" className="mt-1 text-[12px] leading-relaxed text-steel">
          Only its shortcut turns it off. Push to Talk, Toggle and Esc wait until it's off.
        </p>

        <div className="mt-4">
          <SecondsSlider
            title="Pause length"
            description="How long to wait after you stop talking"
            range={PAUSE_RANGE}
            value={pause}
            onChange={(next) => onConfigChange({ always_on_pause_s: next })}
          />
          <Row
            title="Streaming"
            description="Don't wait for a pause when you talk for a long time"
            descriptionId={streamingDescriptionId}
          >
            <Toggle
              checked={streaming}
              onChange={(next) => onConfigChange({ always_on_streaming: next })}
              ariaLabel="Streaming"
            />
          </Row>
          {streaming && (
            <SecondsSlider
              title="Chunk length"
              description="How often to type during long speech"
              range={CHUNK_RANGE}
              value={chunk}
              onChange={(next) => onConfigChange({ always_on_chunk_s: next })}
            />
          )}
        </div>
      </motion.div>
    </div>,
    document.body,
  );
}
