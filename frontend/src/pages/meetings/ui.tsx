import { useEffect, type CSSProperties, type ReactNode, type RefObject } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { InfoGlyph, WarnGlyph } from "./icons";
import { spkFill, spkInk, spkVar } from "./meetingFormat";

// Meeting-page presentational pieces ported from the accepted prototype.
// Page-private: not general app primitives.

/** Frost text that reads in both themes (deep in Light, lifted in Dark). */
export const frostInk = "color-mix(in srgb, var(--color-frost-deep) 65%, var(--color-slate))";

export const popSurface: CSSProperties = {
  background: "var(--surface-overlay)",
  border: "1px solid var(--border-hairline-steel)",
  boxShadow: "var(--shadow-glass)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  borderRadius: "var(--radius-row)",
};

export const tileSurface: CSSProperties = {
  background: "var(--surface-tile)",
  border: "1px solid var(--border-hairline)",
  boxShadow: "var(--shadow-glass-sm)",
  borderRadius: "var(--radius-row)",
};

export const inputSurface: CSSProperties = {
  background: "var(--surface-control)",
  border: "1px solid var(--border-hairline-steel)",
  borderRadius: "var(--radius-input)",
};

/** Close a floating surface on Escape or a pointer-down outside `refs`. */
export function useDismiss(open: boolean, refs: RefObject<HTMLElement | null>[], onClose: () => void) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node | null;
      if (t && refs.some((r) => r.current?.contains(t))) return;
      onClose();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown, true);
    };
    // refs are stable objects; onClose identity changes are harmless.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, onClose]);
}

export function SpeakerDot({ size = 8 }: { size?: number }) {
  return <span aria-hidden className="rounded-full shrink-0" style={{ width: size, height: size, background: "var(--c)" }} />;
}

/** Small list-card speaker chip. */
export function MiniSpeakerChip({ name, tint, unnamed }: { name: string; tint: number; unnamed?: boolean }) {
  return (
    <span
      className="inline-flex items-center gap-[5px] h-5 pl-1.5 pr-2 rounded-full text-[11px] font-medium"
      style={{
        ...spkVar(tint),
        color: spkInk,
        background: unnamed ? "transparent" : spkFill,
        border: unnamed ? "1px dashed color-mix(in srgb, var(--c) 40%, transparent)" : "1px solid transparent",
      }}
    >
      <SpeakerDot size={6} />
      {name}
    </span>
  );
}

/** Small uppercase tag ("mic", "provisional"). */
export function SourceTag({ children }: { children: ReactNode }) {
  return (
    <span className="font-display text-[9px] font-semibold tracking-[0.08em] uppercase text-steel opacity-80">{children}</span>
  );
}

export function Banner({ tone = "info", children }: { tone?: "info" | "warn" | "err"; children: ReactNode }) {
  const style: CSSProperties =
    tone === "warn"
      ? { background: "var(--surface-caution)", border: "1px solid color-mix(in srgb, var(--color-gold) 40%, transparent)" }
      : tone === "err"
        ? {
            background: "color-mix(in srgb, var(--color-rose) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--color-rose) 40%, transparent)",
          }
        : { background: "var(--surface-tile)", border: "1px solid var(--border-hairline)" };
  const iconColor = tone === "warn" ? "var(--color-gold-deep)" : tone === "err" ? "var(--color-rose-text)" : undefined;
  return (
    <div
      role={tone === "err" ? "alert" : undefined}
      className="flex gap-2.5 items-start px-3.5 py-2.5 text-[12px] leading-[1.55] text-steel [&_b]:text-slate [&_b]:font-medium"
      style={{ ...style, borderRadius: "var(--radius-row)" }}
    >
      <span className="shrink-0 mt-px" style={{ color: iconColor }}>
        {tone === "info" ? <InfoGlyph size={15} /> : <WarnGlyph size={15} />}
      </span>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

/** Pulsing recording dot. */
export function RecDot({ size = 8 }: { size?: number }) {
  return (
    <motion.span
      aria-hidden
      className="rounded-full shrink-0 inline-block"
      style={{ width: size, height: size, background: "var(--color-rose)" }}
      animate={{
        boxShadow: [
          "0 0 0 0px color-mix(in srgb, var(--color-rose) 18%, transparent)",
          "0 0 0 5px color-mix(in srgb, var(--color-rose) 18%, transparent)",
          "0 0 0 0px color-mix(in srgb, var(--color-rose) 18%, transparent)",
        ],
      }}
      transition={{ duration: 1.6, repeat: Infinity, ease: "easeInOut" }}
    />
  );
}

export interface ToastState {
  id: number;
  message: string;
  undo?: () => void;
}

/** Bottom-centred status pill with an optional Undo. Fixed inside the main
 *  card (its backdrop filter is the containing block). */
export function MeetingToast({ toast, onDismiss }: { toast: ToastState | null; onDismiss: () => void }) {
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(onDismiss, 6000);
    return () => clearTimeout(t);
  }, [toast, onDismiss]);
  return (
    <div role="status" aria-live="polite" className="fixed left-1/2 bottom-[18px] -translate-x-1/2 z-[35] pointer-events-none">
      <AnimatePresence>
        {toast && (
          <motion.div
            key={toast.id}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.2 }}
            className="pointer-events-auto flex items-center gap-3.5 py-2 pl-4 pr-2 rounded-full text-[12.5px] text-slate whitespace-nowrap"
            style={{
              background: "var(--surface-overlay)",
              border: "1px solid var(--border-hairline-steel)",
              boxShadow: "var(--shadow-glass)",
              minHeight: 36,
            }}
          >
            <span>{toast.message}</span>
            {toast.undo && (
              <button
                type="button"
                onClick={() => {
                  toast.undo?.();
                  onDismiss();
                }}
                className="font-medium px-2.5 py-1 rounded-full cursor-pointer hover:bg-[var(--surface-hover)]"
                style={{ color: frostInk }}
              >
                Undo
              </button>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

/** Menu row used in the export, profile and reassign menus. */
export function MenuItem({
  children,
  onClick,
  selected,
  disabled,
  style,
  role = "menuitem",
}: {
  children: ReactNode;
  onClick?: () => void;
  selected?: boolean;
  disabled?: boolean;
  style?: CSSProperties;
  role?: string;
}) {
  return (
    <button
      type="button"
      role={role}
      aria-checked={role === "menuitemradio" ? !!selected : undefined}
      disabled={disabled}
      onClick={onClick}
      className="w-full flex items-center gap-2 px-2 py-[7px] rounded-[10px] text-[12.5px] text-left text-slate cursor-pointer disabled:cursor-default disabled:opacity-50 hover:bg-[color-mix(in_srgb,var(--color-frost)_12%,transparent)]"
      style={{
        ...(selected ? { background: "color-mix(in srgb, var(--color-frost) 10%, transparent)" } : {}),
        ...style,
      }}
    >
      {children}
    </button>
  );
}

export function MenuSeparator() {
  return <div className="h-px my-1.5 -mx-2" style={{ background: "var(--tab-rule)" }} />;
}

/** Small secondary action pill, matching the prototype's `.btn-s.btn-sm`. */
export const smallButton = "inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full text-[12px] font-medium text-slate whitespace-nowrap";
export const mediumButton = "inline-flex items-center gap-1.5 h-9 px-3 rounded-full text-[13px] font-medium text-slate whitespace-nowrap";
