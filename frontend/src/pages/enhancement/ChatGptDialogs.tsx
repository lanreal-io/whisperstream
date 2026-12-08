import { useEffect, useRef, type ReactNode } from "react";
import { MotionConfig, motion } from "framer-motion";
import { openManageUsage } from "./useChatGptSession";
import { ChatGptMark } from "./ChatGptConnect";

/**
 * Sign in with ChatGPT dialogs: the one-time plan notice OpenAI requires and
 * the sign-out confirmation. Hand-rolled family-A overlays: the dialog family
 * deliberately shares no base component (see DeleteSttModelDialog).
 */

const dialogShellStyle = {
  background: "var(--surface-modal)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
};

const backdropStyle = {
  background: "var(--backdrop-strong)",
  backdropFilter: "blur(40px)",
  WebkitBackdropFilter: "blur(40px)",
};

const glassPillStyle = {
  background: "var(--surface-modal)",
  border: "1px solid var(--border-hairline-steel)",
  boxShadow: "inset 0 1px 0 rgb(255 255 255 / calc(0.9 * var(--rim-scale)))",
};

const primaryPillStyle = {
  background: "var(--accent-fill)",
  border: "1px solid var(--border-accent)",
};

const pill = "cursor-pointer rounded-full px-5 py-2 text-[13px] font-medium transition-all duration-200";

function DialogFrame({ id, onDismiss, children }: {
  id: string;
  onDismiss: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onDismiss();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onDismiss]);
  return (
    <MotionConfig reducedMotion="user">
      <div className="fixed inset-0 z-50 flex items-center justify-center">
        <motion.div aria-hidden="true" initial={{ opacity: 0 }} animate={{ opacity: 1 }}
          transition={{ duration: 0.4 }} className="absolute inset-0" style={backdropStyle} onClick={onDismiss} />
        <motion.div
          initial={{ scale: 0.92, opacity: 0, y: 12 }}
          animate={{ scale: 1, opacity: 1, y: 0 }}
          transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
          className="relative w-[420px] rounded-[var(--radius-card)] p-7"
          style={dialogShellStyle}
          role="dialog"
          aria-modal="true"
          aria-labelledby={`${id}-heading`}
          aria-describedby={`${id}-description`}
        >
          {children}
        </motion.div>
      </div>
    </MotionConfig>
  );
}

/** Shown once after the first successful sign-in (OpenAI's plan-usage notice). */
export function ChatGptPlanNoticeDialog({ open, email, onClose }: {
  open: boolean;
  email: string;
  onClose: () => void;
}) {
  const gotItRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (open) gotItRef.current?.focus(); }, [open]);
  if (!open) return null;
  return (
    <DialogFrame id="chatgpt-plan-notice" onDismiss={onClose}>
      <div aria-hidden="true" className="mx-auto mb-4 grid h-12 w-12 place-items-center rounded-full text-slate"
        style={{ background: "var(--halo-frost)" }}>
        <ChatGptMark size={24} />
      </div>
      <h2 id="chatgpt-plan-notice-heading" className="mb-1 text-center font-display text-[18px] font-normal text-slate">
        You're using your ChatGPT plan
      </h2>
      {email && <div className="mb-3 text-center text-[12px] text-steel">{email}</div>}
      <p id="chatgpt-plan-notice-description" className="mb-6 text-center text-[13px] leading-relaxed text-steel">
        Cleanup and meeting notes from Whisperstream use your ChatGPT plan. Manage usage in your ChatGPT settings.
      </p>
      <div className="flex items-center justify-center gap-2.5">
        <button type="button" onClick={() => { void openManageUsage(); }} className={`${pill} text-slate`} style={glassPillStyle}>
          Manage usage
        </button>
        <button ref={gotItRef} type="button" onClick={onClose} className={`${pill} text-white`} style={primaryPillStyle}>
          Got it
        </button>
      </div>
    </DialogFrame>
  );
}

export function ChatGptSignOutDialog({ open, onConfirm, onCancel }: {
  open: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (open) cancelRef.current?.focus(); }, [open]);
  if (!open) return null;
  return (
    <DialogFrame id="chatgpt-sign-out" onDismiss={onCancel}>
      <h2 id="chatgpt-sign-out-heading" className="mb-3 text-center font-display text-[18px] font-normal text-slate">
        Sign out of ChatGPT?
      </h2>
      <p id="chatgpt-sign-out-description" className="mb-6 text-center text-[13px] leading-relaxed text-steel">
        Cleanup and meeting notes stop using your ChatGPT plan. You can sign in again anytime.
      </p>
      <div className="flex items-center justify-center gap-2.5">
        <button ref={cancelRef} type="button" onClick={onCancel} className={`${pill} text-slate`} style={glassPillStyle}>
          Cancel
        </button>
        <button type="button" onClick={onConfirm} className={`${pill} text-white`} style={primaryPillStyle}>
          Sign out
        </button>
      </div>
    </DialogFrame>
  );
}
