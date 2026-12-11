import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { motion } from "framer-motion";
import { Badge } from "./Badge";
import { ShortcutCapture } from "./ShortcutCapture";
import { SecondaryButton } from "./SecondaryButton";
import type { AppConfig } from "../lib/api/config";
import type { AppEvent } from "../lib/socket/events";
import type { ActiveSttArtifact } from "../lib/languages";
import { formatShortcut } from "../lib/shortcutDisplay";
import { currentShortcutConflict } from "../lib/shortcutConflict";
import {
  languageLabel,
  languageShortcutClash,
  languageShortcutSupport,
  switchableLanguages,
} from "../lib/languageShortcuts";

/**
 * Language shortcuts, opened from the gear beside Home > Dictation Language
 * (owner-accepted prototype, 2026-12-11). One row per language: its shortcut
 * switches the dictation language until switched again. Values persist on
 * change. The shell is copied from `AlwaysOnSettingsDialog`, not imported
 * (dialog family: copy, do not DRY). Copy was reviewed with the
 * dictation-core feature doc; change it together with the HUD strings.
 */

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

const cautionStyle: React.CSSProperties = {
  background: "var(--surface-caution)",
  border: "1px solid rgba(214, 178, 94, 0.45)",
  boxShadow: "inset 0 1px 0 rgb(255 255 255 / calc(0.7 * var(--rim-scale)))",
};

const menuStyle: React.CSSProperties = {
  background: "var(--surface-overlay)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
};

const XGlyph = ({ size = 12 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 12 12" fill="none" stroke="currentColor"
    strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
    <path d="M3 3l6 6M9 3l-6 6" />
  </svg>
);

type RowNote = { code: string; text: string; tone: "error" | "status" };

export interface LanguageShortcutsDialogProps {
  open: boolean;
  onClose: () => void;
  config: AppConfig;
  onConfigChange: (patch: Partial<AppConfig>) => void;
  /** The recognizer actually loaded; null when none is. */
  loadedArtifact: ActiveSttArtifact | null;
  send: (msg: Record<string, unknown>) => boolean;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  connected: boolean;
}

export function LanguageShortcutsDialog({
  open,
  onClose,
  config,
  onConfigChange,
  loadedArtifact,
  send,
  subscribe,
  connected,
}: LanguageShortcutsDialogProps) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  // Languages added but not yet given a shortcut live only here: the backend
  // keeps no blank entries.
  const [pending, setPending] = useState<string[]>([]);
  const [autoStartCode, setAutoStartCode] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [note, setNote] = useState<RowNote | null>(null);

  useEffect(() => {
    if (!open) {
      setPending([]);
      setMenuOpen(false);
      setNote(null);
      setAutoStartCode(null);
      return;
    }
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setMenuOpen((wasOpen) => {
        if (!wasOpen) onClose();
        return false;
      });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const hotkeys = config.language_hotkeys ?? {};
  const support = languageShortcutSupport(
    loadedArtifact,
    config.qwen_force_language,
    config.cohere_detect_language,
  );
  const honoured = support === "honoured";
  const switchable = switchableLanguages(config, loadedArtifact);
  const rows = [...Object.keys(hotkeys), ...pending.filter((code) => !(code in hotkeys))];
  const addable = switchable.filter((code) => !rows.includes(code));

  const save = (next: Record<string, string>) => onConfigChange({ language_hotkeys: next });

  const handleCaptured = (code: string, keys: string) => {
    if (!keys) return;
    const clash = languageShortcutClash(keys, code, config);
    const shown = formatShortcut(keys);
    if (clash?.kind === "app") {
      setNote({ code, tone: "error", text: `${shown} is already used by ${clash.action}. Try another shortcut.` });
      return;
    }
    if (clash?.kind === "profile") {
      setNote({ code, tone: "error", text: `${shown} is already used by the ${clash.profile} profile. Try another shortcut.` });
      return;
    }
    const next = { ...hotkeys };
    if (clash?.kind === "language") delete next[clash.code];
    next[code] = keys;
    save(next);
    setPending((codes) => codes.filter((c) => c !== code));
    const platformHint = currentShortcutConflict(keys);
    if (clash?.kind === "language") {
      setNote({ code, tone: "status", text: `Moved from ${languageLabel(clash.code)}.` });
    } else if (platformHint) {
      setNote({ code, tone: "status", text: platformHint });
    } else {
      setNote(null);
    }
  };

  const remove = (code: string) => {
    setPending((codes) => codes.filter((c) => c !== code));
    if (code in hotkeys) {
      const next = { ...hotkeys };
      delete next[code];
      save(next);
    }
    if (note?.code === code) setNote(null);
  };

  const add = (code: string) => {
    setPending((codes) => [...codes, code]);
    setAutoStartCode(code);
    setMenuOpen(false);
  };

  const cautionText =
    support === "parakeet"
      ? "NVIDIA Parakeet detects the language on its own, so these shortcuts won't work. To use them, choose a Cohere model."
      : support === "qwen-unforced"
        ? "Qwen detects the language on its own while Force selected language is off. Turn it on to use these shortcuts."
        : support === "detect-on"
          ? "Detect language automatically is on, so these shortcuts won't work. Turn it off to use them."
          : null;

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
        className="relative w-[560px] max-w-[calc(100vw-40px)] max-h-[calc(100vh-40px)] overflow-y-auto rounded-[var(--radius-card)] p-7"
        style={cardStyle}
        role="dialog"
        aria-modal
        aria-labelledby="language-shortcuts-title"
        aria-describedby="language-shortcuts-intro"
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
        <h2 id="language-shortcuts-title" className="pr-8 text-[15px] font-semibold text-slate">
          Language shortcuts
        </h2>
        <p id="language-shortcuts-intro" className="mt-1 text-[12px] leading-relaxed text-steel">
          Press a shortcut to switch your dictation language. It stays that way until you switch again.
        </p>

        {cautionText && (
          <div
            className="mt-4 flex gap-2.5 rounded-[14px] px-3.5 py-3 text-[12px] leading-relaxed text-slate"
            style={cautionStyle}
            data-testid="language-shortcuts-caution"
          >
            <span
              aria-hidden="true"
              className="mt-px flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full text-[11px] font-bold text-white"
              style={{ background: "var(--color-gold-deep)" }}
            >
              !
            </span>
            <span>{cautionText}</span>
          </div>
        )}

        <div className="mt-3">
          {rows.length === 0 && honoured && (
            <p className="py-5 text-center text-[12px] text-steel">
              Add the languages you speak and give each one a shortcut.
            </p>
          )}
          {rows.map((code) => {
            const label = languageLabel(code);
            const usable = honoured && switchable.includes(code);
            const rowNote = note?.code === code ? note : null;
            const noteId = `language-shortcut-note-${code}`;
            return (
              <div
                key={code}
                className="flex flex-wrap items-center justify-between gap-x-3 py-2"
                style={{ borderBottom: "1px solid var(--divider)" }}
                data-testid={`language-shortcut-row-${code}`}
              >
                <div className="flex min-h-[36px] min-w-0 items-center gap-2">
                  <span className="text-[13px] font-medium text-slate">{label}</span>
                  {honoured && code === config.language && <Badge label="Current" tone="frost" size="sm" />}
                  {honoured && !usable && (
                    <span className="text-[11px] text-steel">Not available with this model</span>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  <div
                    className={usable ? undefined : "pointer-events-none opacity-45"}
                    aria-disabled={usable ? undefined : true}
                    aria-describedby={rowNote ? noteId : undefined}
                  >
                    <ShortcutCapture
                      value={hotkeys[code] ?? ""}
                      onChange={(keys) => handleCaptured(code, keys)}
                      send={send}
                      subscribe={subscribe}
                      connected={connected && usable}
                      captureTarget={`language:${code}`}
                      clearable={false}
                      ariaLabel={`${label} shortcut`}
                      autoStart={autoStartCode === code}
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => remove(code)}
                    aria-label={`Remove ${label}`}
                    className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full text-steel/60 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate"
                  >
                    <XGlyph size={10} />
                  </button>
                </div>
                {rowNote && (
                  <p
                    id={noteId}
                    role="status"
                    className="basis-full pb-1 pr-9 pt-1 text-right text-[11px]"
                    style={{ color: rowNote.tone === "error" ? "var(--color-rose-text)" : "var(--color-steel)" }}
                  >
                    {rowNote.text}
                  </p>
                )}
              </div>
            );
          })}
        </div>

        {honoured && addable.length > 0 && (
          <div className="relative mt-3">
            <SecondaryButton
              type="button"
              onClick={() => setMenuOpen((value) => !value)}
              aria-haspopup="true"
              aria-expanded={menuOpen}
              aria-controls={menuOpen ? menuId : undefined}
              className="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] text-slate"
            >
              <span aria-hidden="true">+</span> Add language
            </SecondaryButton>
            {menuOpen && (
              <div
                id={menuId}
                role="group"
                aria-label="Languages you can add"
                className="absolute left-0 top-[calc(100%+6px)] z-10 max-h-[240px] min-w-[220px] overflow-y-auto rounded-[14px] p-1.5"
                style={menuStyle}
              >
                {addable.map((code) => (
                  <button
                    key={code}
                    type="button"
                    onClick={() => add(code)}
                    className="block w-full cursor-pointer rounded-[9px] px-2.5 py-1.5 text-left text-[13px] text-slate hover:bg-[var(--surface-hover)]"
                  >
                    {languageLabel(code)}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {honoured && (
          <p className="mt-5 pt-3 text-[11px] leading-relaxed text-steel" style={{ borderTop: "1px solid var(--divider)" }}>
            You can add any language the current model supports. Enhancement profiles with their own language still use it in their apps.
          </p>
        )}
      </motion.div>
    </div>,
    document.body,
  );
}
