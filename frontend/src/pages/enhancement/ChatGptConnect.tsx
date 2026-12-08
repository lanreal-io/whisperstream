import type { ReactNode } from "react";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { ChatGptSessionStatus } from "../../lib/api/openaiSignIn";
import { openManageUsage } from "./useChatGptSession";
import chatGptLogoWhite from "../../assets/siwc/chatgpt-logo-white.svg";

/**
 * Sign in with ChatGPT pieces of the OpenAI connection. "Continue with ChatGPT", "You're using your ChatGPT plan", "Usage limit
 * reached" and "Manage usage" are OpenAI's required strings.
 */

export type OpenAiAuth = "api_key" | "chatgpt";

const label = "text-[11px] text-steel font-medium mb-1";
const linkStyle = { color: "var(--color-frost-deep)" } as const;

/** Connect with: ChatGPT plan / API key, in the Add App track family. */
export function ConnectWithTrack({ value, onChange }: {
  value: OpenAiAuth;
  onChange: (value: OpenAiAuth) => void;
}) {
  const options: { value: OpenAiAuth; text: string }[] = [
    { value: "chatgpt", text: "ChatGPT plan" },
    { value: "api_key", text: "API key" },
  ];
  return (
    <div>
      <div className={label} id="openai-connect-with">Connect with</div>
      <div
        role="radiogroup"
        aria-labelledby="openai-connect-with"
        className="inline-flex p-[3px] gap-0.5 rounded-full"
        style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
      >
        {options.map((option) => {
          const on = option.value === value;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => { if (!on) onChange(option.value); }}
              className={`text-[12px] px-3 py-1 rounded-full transition-colors cursor-pointer ${on ? "text-white" : "text-steel hover:text-slate"}`}
              style={on ? { background: "var(--accent-fill)" } : undefined}
            >
              {option.text}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** OpenAI's approved ChatGPT mark, unmodified (developers.openai.com/siwc).
 *  The white variant suits our filled button in both themes. */
function ChatGptLogo() {
  return <img src={chatGptLogoWhite} alt="" aria-hidden="true" className="w-4 h-4 shrink-0" draggable={false} />;
}

function Spinner() {
  return (
    <span
      aria-hidden="true"
      className="inline-block w-3.5 h-3.5 rounded-full animate-spin shrink-0"
      style={{ border: "2px solid rgba(255,255,255,0.35)", borderTopColor: "#fff" }}
    />
  );
}

/** OpenAI's sign-in button: our filled pill carrying the approved logo. */
export function ContinueWithChatGptButton({ onClick, waiting = false, compact = false, disabled = false }: {
  onClick?: () => void;
  waiting?: boolean;
  compact?: boolean;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      data-oai-siwc-button
      onClick={onClick}
      disabled={waiting || disabled}
      className={`inline-flex items-center justify-center gap-2 rounded-full text-white font-medium whitespace-nowrap shrink-0 ${compact ? "h-[30px] px-3.5 text-[12px]" : "h-[34px] px-4 text-[13px]"} ${waiting || disabled ? "opacity-60 cursor-default" : "cursor-pointer"}`}
      style={{
        background: "var(--accent-fill)",
        border: "1px solid var(--border-accent)",
        boxShadow: waiting || disabled ? "none" : "var(--shadow-pearl)",
      }}
    >
      {waiting ? <Spinner /> : <ChatGptLogo />}
      {waiting ? "Waiting for your browser…" : "Continue with ChatGPT"}
    </button>
  );
}

/** The sign-in cell before a session exists: start, waiting or failed. */
export function ChatGptSignIn({ status, busy, onSignIn, onReopen, onCancel, caption }: {
  status: ChatGptSessionStatus;
  busy: boolean;
  onSignIn: () => void;
  onReopen: () => void;
  onCancel: () => void;
  /** Replaces the idle helper line (meeting notes explains the shared sign-in). */
  caption?: string;
}) {
  const waiting = status.state === "pending";
  return (
    <div className="mt-3">
      <div className="flex items-center gap-3">
        <ContinueWithChatGptButton onClick={onSignIn} waiting={waiting} disabled={busy && !waiting} />
        {waiting && (
          <button type="button" onClick={onCancel}
            className="text-[11px] text-steel hover:text-slate transition-colors cursor-pointer">
            Cancel
          </button>
        )}
      </div>
      {waiting ? (
        <p className="text-[11px] text-steel leading-relaxed mt-1.5">
          Finish signing in on the page that opened in your browser.{" "}
          <button type="button" onClick={onReopen} className="hover:underline cursor-pointer" style={linkStyle}>
            Open sign-in page again
          </button>
        </p>
      ) : status.state === "failed" ? (
        <p role="alert" className="text-[11px] text-rose leading-relaxed mt-1.5">
          Sign-in didn't finish. Try again, or connect with an API key.
        </p>
      ) : (
        <p className="text-[11px] text-steel leading-relaxed mt-1.5">
          {caption ?? "Use your ChatGPT Plus or Pro plan. No API key needed."}
        </p>
      )}
    </div>
  );
}

/** OpenAI's mark in the surrounding text color: the unmodified file used as
 *  a mask, so one asset serves the white button and both themes' text. */
export function ChatGptMark({ size = 12 }: { size?: number }) {
  const mask = `url(${chatGptLogoWhite}) center / contain no-repeat`;
  return (
    <span aria-hidden="true" className="inline-block shrink-0"
      style={{ width: size, height: size, background: "currentColor", mask, WebkitMask: mask }} />
  );
}

/** The signed-in plan in the API key's place: one read-only field that
 *  stands in for the connect choice, the account and the plan badge, and
 *  carries OpenAI's in-use indicator with Manage usage. */
export function ChatGptPlanField({ status, onSignOut }: {
  status: ChatGptSessionStatus;
  onSignOut: () => void;
}) {
  const limited = status.problem === "usage_limit";
  return (
    <div>
      <div className={label}>Connection</div>
      <div
        className="flex items-center gap-2 h-11 rounded-[var(--radius-input)] px-4 text-[13px]"
        style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
        title={status.email || undefined}
      >
        <span className="text-slate"><ChatGptMark size={14} /></span>
        <span className="text-slate whitespace-nowrap">Using ChatGPT plan</span>
        <span className="flex-1" />
        {!limited && <span className="text-[11px] whitespace-nowrap"><ManageUsageLink /></span>}
        <button type="button" onClick={onSignOut}
          className="text-[11px] text-steel/70 hover:text-rose transition-colors cursor-pointer whitespace-nowrap">
          Sign out
        </button>
      </div>
    </div>
  );
}

export function ManageUsageLink() {
  return (
    <button type="button" onClick={() => { void openManageUsage(); }}
      className="hover:underline cursor-pointer" style={linkStyle}>
      Manage usage
    </button>
  );
}

function InlineAlert({ tone, title, body, action }: {
  tone: "gold" | "rose";
  title: string;
  body: string;
  action: ReactNode;
}) {
  const color = tone === "gold" ? "var(--color-gold)" : "var(--color-rose)";
  return (
    <div
      role="alert"
      className="flex gap-2.5 items-start mt-3 px-3 py-2.5 rounded-[18px] text-[12px] leading-normal text-slate"
      style={{
        background: tone === "gold" ? "var(--color-gold-mist)" : `color-mix(in srgb, ${color} 10%, transparent)`,
        border: `1px solid color-mix(in srgb, ${color} 35%, transparent)`,
      }}
    >
      <svg aria-hidden="true" viewBox="0 0 16 16" width="14" height="14" className="shrink-0 mt-0.5"
        fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2.5 14 13H2L8 2.5Z" /><path d="M8 6.5v3" /><path d="M8 11.4v.1" />
      </svg>
      <div className="min-w-0">
        <div className="font-medium">{title}</div>
        <div className="text-steel">{body}</div>
      </div>
      <div className="ml-auto shrink-0 self-center">{action}</div>
    </div>
  );
}

/** The one problem the session has, with its single recovery action. */
export function ChatGptAlert({ status, onSignIn, onUseApiKey, busy }: {
  status: ChatGptSessionStatus;
  onSignIn: () => void;
  onUseApiKey: () => void;
  busy: boolean;
}) {
  if (status.state === "expired") {
    return (
      <InlineAlert tone="rose" title="Sign in again"
        body="Your ChatGPT sign-in has expired. Dictation is typed without cleanup until you sign in."
        action={<ContinueWithChatGptButton compact onClick={onSignIn} disabled={busy} />} />
    );
  }
  if (status.state !== "signed_in") return null;
  if (status.problem === "usage_limit") {
    return (
      <InlineAlert tone="gold" title="Usage limit reached"
        body="Review your plan or this app's limit in ChatGPT settings. Until then, dictation is typed without cleanup."
        action={(
          <button type="button" onClick={() => { void openManageUsage(); }}
            className="inline-flex items-center h-[30px] px-3.5 rounded-full text-[12px] font-medium text-white whitespace-nowrap cursor-pointer"
            style={{ background: "var(--accent-fill)" }}>
            Manage usage
          </button>
        )} />
    );
  }
  if (status.problem === "not_eligible") {
    return (
      <InlineAlert tone="rose" title="This ChatGPT plan can't be used here"
        body="Signing in works with ChatGPT Plus or Pro. You can use an OpenAI API key instead."
        action={(
          <SecondaryButton type="button" onClick={onUseApiKey}
            className="h-[30px] px-3.5 rounded-full text-[12px] font-medium text-slate whitespace-nowrap">
            Use an API key
          </SecondaryButton>
        )} />
    );
  }
  return null;
}

/** Page status pill text for ChatGPT plan states, or null to use the probe. */
export function chatGptStatusMessage(status: ChatGptSessionStatus): string | null {
  if (status.state === "pending") return "Signing in…";
  if (status.state === "expired") return "Sign-in needed";
  if (status.state === "signed_in" && status.problem === "usage_limit") return "Usage limit reached";
  if (status.state === "signed_in" && status.problem === "not_eligible") return "Plan not supported";
  return null;
}
