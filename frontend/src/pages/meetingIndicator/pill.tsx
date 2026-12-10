import type { CSSProperties, ReactNode } from "react";
import { formatElapsed, recordingLabel, type IndicatorView } from "./model";
// The pinned 128px app icon, shared with the Tauri bundle rather than copied.
import appIconUrl from "../../../../src-tauri/icons/128x128.png";

// The meeting mark. Light deepens the Meetings tab's rose dot so the 8px dot
// keeps 3:1 contrast on the pale pill; rose is a mark here, never a fill.
export const MEETING_LIGHT: Record<`--${string}`, string> = {
  "--meet-dot": "#A85F5F",
  "--meet-ring": "color-mix(in srgb, #A85F5F 22%, transparent)",
  "--meet-saved": "#3F8F62",
  "--meet-dot-on-fill": "#F4D2D2",
};
export const MEETING_DARK: Record<`--${string}`, string> = {
  "--meet-dot": "#D9A0A0",
  "--meet-ring": "color-mix(in srgb, #D9A0A0 20%, transparent)",
  "--meet-saved": "#6FC08D",
  "--meet-dot-on-fill": "#F4D2D2",
};

export interface MeetingIndicatorProps {
  view: IndicatorView;
  elapsedS: number;
  revealed: boolean;
  busy?: boolean;
  onRecord?: () => void;
  onNotNow?: () => void;
  onEnd?: () => void;
  onKeep?: () => void;
  onOpen?: () => void;
}

/** The pill's content for one view, without its shell. The meeting-indicator
 *  window wraps it in its own pill; the HUD puts it in the dictation vessel so
 *  the live meeting and a dictation are one pill that changes width. `compact`
 *  uses the 28px buttons that fit the HUD's 36px vessel. */
export function MeetingIndicatorBody({
  view,
  elapsedS,
  revealed,
  busy = false,
  compact = false,
  onRecord,
  onNotNow,
  onEnd,
  onKeep,
  onOpen,
}: MeetingIndicatorProps & { compact?: boolean }) {
  const clock = (
    <span className="tabular-nums tracking-[0.01em] ml-2 mr-2.5" style={{ color: "var(--color-slate)" }}>
      {formatElapsed(elapsedS)}
    </span>
  );
  let body: ReactNode = null;
  switch (view.kind) {
    case "detected":
      body = (
        <>
          <AppTile />
          <PromptText title="Meeting detected" subtitle={view.app} />
          <IndicatorButton onClick={onNotNow} disabled={busy}>Not now</IndicatorButton>
          <IndicatorButton primary onClick={onRecord} disabled={busy} ariaLabel={`Record this ${view.app} meeting`}>
            <MeetingDot onFill />
            Record
          </IndicatorButton>
        </>
      );
      break;
    case "autostart":
      body = (
        <>
          <AppTile />
          <PromptText
            title={
              <span className="inline-flex items-center gap-[7px]">
                <MeetingDot />
                Recording meeting
              </span>
            }
            subtitle={view.app}
          />
        </>
      );
      break;
    case "recording":
      body = (
        <>
          <MeetingDot />
          {clock}
          <span
            data-meeting-indicator-reveal
            className="inline-flex items-center overflow-hidden transition-[max-width,opacity] duration-200"
            style={{ maxWidth: revealed ? 140 : 0, opacity: revealed ? 1 : 0 }}
          >
            <span className="w-px h-4 shrink-0 mr-1.5" style={{ background: "var(--divider)" }} />
            <IndicatorButton small onClick={onEnd} disabled={busy} ariaLabel={recordingLabel(elapsedS)} tabbable={revealed}>
              End meeting
            </IndicatorButton>
          </span>
        </>
      );
      break;
    case "ended":
      body = (
        <>
          <span className="pl-1.5 inline-flex items-center"><MeetingDot /></span>
          {clock}
          <span className="w-px h-4 shrink-0 mr-3" style={{ background: "var(--divider)" }} />
          <span className="mr-3">Looks like the call ended</span>
          <IndicatorButton small={compact} onClick={onKeep} disabled={busy}>Keep recording</IndicatorButton>
          <IndicatorButton small={compact} primary onClick={onEnd} disabled={busy}>End meeting</IndicatorButton>
        </>
      );
      break;
    case "saving":
      body = (
        <>
          <SavingSpinner />
          <span>Saving meeting…</span>
        </>
      );
      break;
    case "saved":
      body = (
        <>
          <span
            aria-hidden
            className="w-[22px] h-[22px] rounded-full shrink-0 flex items-center justify-center ml-[3px] mr-[9px]"
            style={{ background: "color-mix(in srgb, var(--meet-saved) 16%, transparent)", color: "var(--meet-saved)" }}
          >
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
              <path d="M2.5 6.2 5 8.6l4.5-5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </span>
          <span className="mr-3">Meeting saved</span>
          <IndicatorButton small={compact} onClick={onOpen}>Open</IndicatorButton>
        </>
      );
      break;
  }
  return <>{body}</>;
}

/** Height and side padding of the pill around a view's body. */
export function meetingPillMetrics(view: IndicatorView, compact = false): {
  height: number;
  paddingLeft: number;
  paddingRight: number;
} {
  // The top prompt (detected, auto start) is two lines beside the 28px app
  // icon circle, inset 11px so it sits concentric with the pill's round end.
  if (!compact && (view.kind === "detected" || view.kind === "autostart")) {
    return { height: 50, paddingLeft: 11, paddingRight: view.kind === "autostart" ? 14 : 9 };
  }
  const prompt = !compact && (view.kind === "ended" || view.kind === "saved");
  const quiet = view.kind === "saving";
  return {
    height: prompt ? 44 : 36,
    paddingLeft: prompt ? 8 : 12,
    paddingRight: quiet ? 16 : prompt ? 6 : 4,
  };
}

/** The pill itself, separate from window plumbing so QA fixtures and tests can
 *  render every state. */
export function MeetingIndicatorPill(props: MeetingIndicatorProps) {
  const { view, elapsedS } = props;
  if (view.kind === "hidden") return null;
  const { height, paddingLeft, paddingRight } = meetingPillMetrics(view);
  return (
    <div
      data-testid="meeting-indicator"
      data-state={view.kind}
      role={view.kind === "recording" ? "group" : "status"}
      aria-label={view.kind === "recording" ? recordingLabel(elapsedS) : undefined}
      aria-live={view.kind === "recording" ? undefined : "polite"}
      className="inline-flex items-center whitespace-nowrap rounded-full text-[13px] font-medium select-none"
      style={{
        height,
        paddingLeft,
        paddingRight,
        background: "var(--surface-overlay)",
        border: "1px solid var(--hud-desktop-border)",
        boxShadow: "var(--hud-desktop-elevation)",
        color: "var(--color-slate)",
      }}
    >
      <MeetingIndicatorBody {...props} />
    </div>
  );
}

function MeetingDot({ onFill = false }: { onFill?: boolean }) {
  return (
    <span
      aria-hidden
      className={`rounded-full shrink-0 inline-block ${onFill ? "" : "meeting-indicator-pulse"}`}
      style={{
        width: onFill ? 7 : 8,
        height: onFill ? 7 : 8,
        background: onFill ? "var(--meet-dot-on-fill)" : "var(--meet-dot)",
      }}
    />
  );
}

/** Whisperstream's app icon, the tile people know from the Dock and taskbar,
 *  cropped to a circle so it nests in the pill's round end, so a prompt that
 *  appears over another app's call says who is asking (owner, 2026-12-10).
 *  The hairline ring keeps the black tile's edge visible on the Dark pill. */
function AppTile() {
  return (
    <img
      src={appIconUrl}
      alt="Whisperstream"
      width={28}
      height={28}
      className="w-7 h-7 shrink-0 mr-2.5 rounded-full"
      style={{ boxShadow: "0 0 0 1px var(--border-hairline-steel)" }}
      draggable={false}
    />
  );
}

/** The top prompt's two lines: what is happening, then which call app. */
function PromptText({ title, subtitle }: { title: ReactNode; subtitle: string }) {
  return (
    <span className="flex flex-col justify-center mr-4 leading-tight">
      <span className="text-[13px] font-medium" style={{ color: "var(--color-slate)" }}>{title}</span>
      <span className="text-[12px] font-normal" style={{ color: "var(--color-steel)" }}>{subtitle}</span>
    </span>
  );
}

function SavingSpinner() {
  return (
    <svg aria-hidden width="16" height="16" viewBox="0 0 16 16" className="shrink-0 mr-2.5 animate-spin" style={{ color: "var(--color-steel)" }}>
      <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
      <path d="M8 2a6 6 0 0 1 6 6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

function IndicatorButton({
  children,
  onClick,
  primary = false,
  small = false,
  disabled = false,
  ariaLabel,
  tabbable = true,
}: {
  children: ReactNode;
  onClick?: () => void;
  primary?: boolean;
  small?: boolean;
  disabled?: boolean;
  ariaLabel?: string;
  tabbable?: boolean;
}) {
  const style: CSSProperties = primary
    ? {
        background: "var(--accent-fill)",
        color: "#fff",
        border: "1px solid transparent",
        boxShadow: "inset 0 1px 0 rgba(255,255,255,0.30), inset 0 -1px 0 rgba(0,0,0,0.10)",
      }
    : {
        background: "var(--surface-control)",
        color: "var(--color-slate)",
        border: "1px solid var(--border-hairline-steel)",
        boxShadow: "inset 0 1px 0 color-mix(in srgb, var(--rim-specular) 60%, transparent)",
      };
  return (
    <button
      type="button"
      data-meeting-indicator-action
      data-hud-interactive
      aria-label={ariaLabel}
      tabIndex={tabbable ? 0 : -1}
      disabled={disabled}
      onClick={onClick}
      className={`${small ? "h-7 px-3" : "h-8 px-3.5"} rounded-full text-[12px] font-medium inline-flex items-center gap-[7px] shrink-0 cursor-pointer transition-[background-color,filter] duration-150 active:scale-[0.96] disabled:opacity-60 [&+&]:ml-1.5 ${
        primary ? "hover:brightness-110" : "hover:bg-[var(--surface-hover)]"
      }`}
      style={style}
    >
      {children}
    </button>
  );
}

