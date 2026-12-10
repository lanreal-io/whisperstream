import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { emitTo, listen } from "@tauri-apps/api/event";
import { currentMonitor, getCurrentWindow, primaryMonitor, type Monitor } from "@tauri-apps/api/window";
import { getConfig } from "../lib/api/config";
import {
  IDLE_MEETING_DETECTION,
  dismissMeetingDetection,
  endMeeting,
  getMeetingDetection,
  getMeetingState,
  keepMeetingRecording,
  startMeeting,
  type MeetingDetectionState,
  type MeetingStateSnapshot,
} from "../lib/api/meetings";
import { errorType } from "../lib/logCapture";
import {
  MEETING_INDICATOR_HOVER_EVENT,
  MEETING_INDICATOR_REQUEST_EVENT,
  type MeetingIndicatorRequest,
} from "../lib/meetingIndicator";
import { useAppSocket } from "../lib/socket/connection";
import {
  HUD_DARK_DESKTOP_BORDER,
  HUD_DARK_DESKTOP_ELEVATION,
  HUD_DARK_DESKTOP_PALETTE,
  HUD_LIGHT_DESKTOP_BORDER,
  HUD_LIGHT_DESKTOP_ELEVATION,
  HUD_LIGHT_DESKTOP_PALETTE,
} from "./hud/material";
import {
  EMPTY_MEMORY,
  SAVED_VISIBLE_MS,
  anchorFromWindow,
  boundsFor,
  formatElapsed,
  indicatorView,
  readAnchor,
  recordingLabel,
  rememberMeeting,
  saveAnchor,
  type DisplayRect,
  type IndicatorMemory,
  type IndicatorView,
} from "./meetingIndicator/model";

// The meeting indicator: a separate always-on-top pill, top center by default
// and draggable, that offers to record a detected call, shows a live clock
// while a meeting records (hover or click reveals End meeting), suggests
// ending when the call seems over and confirms the save. It never ends a
// meeting by itself.

/** Room around the pill for its shadow; the window is the pill plus this. */
const PAD = 8;
const DRAG_THRESHOLD_PX = 5;

type Theme = "light" | "dark";

// The meeting mark. Light deepens the Meetings tab's rose dot so the 8px dot
// keeps 3:1 contrast on the pale pill; rose is a mark here, never a fill.
const MEETING_LIGHT: Record<`--${string}`, string> = {
  "--meet-dot": "#A85F5F",
  "--meet-ring": "color-mix(in srgb, #A85F5F 22%, transparent)",
  "--meet-saved": "#3F8F62",
};
const MEETING_DARK: Record<`--${string}`, string> = {
  "--meet-dot": "#D9A0A0",
  "--meet-ring": "color-mix(in srgb, #D9A0A0 20%, transparent)",
  "--meet-saved": "#6FC08D",
};

interface DragState {
  pointerId: number;
  target: HTMLElement;
  startScreenX: number;
  startScreenY: number;
  startX: number;
  startY: number;
  moved: number;
  dragging: boolean;
  display: DisplayRect;
}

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

/** The pill itself, separate from window plumbing so QA fixtures and tests can
 *  render every state. */
export function MeetingIndicatorPill({
  view,
  elapsedS,
  revealed,
  busy = false,
  onRecord,
  onNotNow,
  onEnd,
  onKeep,
  onOpen,
}: MeetingIndicatorProps) {
  if (view.kind === "hidden") return null;
  const prompt = view.kind === "detected" || view.kind === "ended" || view.kind === "saved";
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
          <AppChip icon={view.icon} />
          <span className="mr-3">{view.app} meeting detected</span>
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
          <MeetingDot />
          <span className="ml-[9px]">Recording {view.app} meeting</span>
        </>
      );
      break;
    case "recording":
      body = (
        <>
          <MeetingDot />
          {clock}
          <span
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
          <IndicatorButton onClick={onKeep} disabled={busy}>Keep recording</IndicatorButton>
          <IndicatorButton primary onClick={onEnd} disabled={busy}>End meeting</IndicatorButton>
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
          <IndicatorButton onClick={onOpen}>Open</IndicatorButton>
        </>
      );
      break;
  }
  const quiet = view.kind === "autostart" || view.kind === "saving";
  return (
    <div
      data-testid="meeting-indicator"
      data-state={view.kind}
      role={view.kind === "recording" ? "group" : "status"}
      aria-label={view.kind === "recording" ? recordingLabel(elapsedS) : undefined}
      aria-live={view.kind === "recording" ? undefined : "polite"}
      className="inline-flex items-center whitespace-nowrap rounded-full text-[13px] font-medium select-none"
      style={{
        height: prompt ? 44 : 36,
        paddingLeft: prompt ? 8 : 12,
        paddingRight: quiet ? 16 : prompt ? 6 : 4,
        background: "var(--surface-overlay)",
        border: "1px solid var(--hud-desktop-border)",
        boxShadow: "var(--hud-desktop-elevation)",
        color: "var(--color-slate)",
      }}
    >
      {body}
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
        background: onFill ? "#F4D2D2" : "var(--meet-dot)",
      }}
    />
  );
}

function AppChip({ icon }: { icon: string | null }) {
  return (
    <span
      aria-hidden
      className="w-[30px] h-[30px] rounded-full shrink-0 flex items-center justify-center mr-2.5 overflow-hidden"
      style={{
        background: "var(--surface-control)",
        border: "1px solid color-mix(in srgb, var(--color-steel) 20%, transparent)",
        color: "var(--color-steel)",
      }}
    >
      {icon ? (
        <img src={icon} alt="" width={18} height={18} className="w-[18px] h-[18px] object-contain" draggable={false} />
      ) : (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
          <rect x="1.5" y="4" width="9" height="8" rx="2" stroke="currentColor" strokeWidth="1.4" />
          <path d="m10.5 7 4-2.2v6.4l-4-2.2" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
        </svg>
      )}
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
        background: "linear-gradient(135deg, #4A7BA8, #2F5E86)",
        color: "#fff",
        border: "1px solid transparent",
        boxShadow: "inset 0 1px 0 rgba(255,255,255,0.30), inset 0 -1px 0 rgba(0,0,0,0.10)",
      }
    : {
        background: "var(--surface-control)",
        color: "var(--color-slate)",
        border: "1px solid color-mix(in srgb, var(--color-steel) 22%, transparent)",
        boxShadow: "inset 0 1px 0 color-mix(in srgb, var(--rim-specular) 60%, transparent)",
      };
  return (
    <button
      type="button"
      data-meeting-indicator-action
      aria-label={ariaLabel}
      tabIndex={tabbable ? 0 : -1}
      disabled={disabled}
      onClick={onClick}
      className={`${small ? "h-7 px-3" : "h-8 px-3.5"} rounded-full text-[12.5px] font-medium inline-flex items-center gap-[7px] shrink-0 cursor-pointer transition-[background-color,filter] duration-150 active:scale-[0.96] disabled:opacity-60 [&+&]:ml-1.5 ${
        primary ? "hover:brightness-110" : "hover:bg-[var(--surface-hover)]"
      }`}
      style={style}
    >
      {children}
    </button>
  );
}

// ------------------------------------------------------------------ window

function displayRect(monitor: Monitor): DisplayRect {
  const scale = monitor.scaleFactor || 1;
  return {
    key: `${monitor.name ?? "display"}|${monitor.size.width}x${monitor.size.height}`,
    x: monitor.position.x / scale,
    y: monitor.position.y / scale,
    width: monitor.size.width / scale,
    height: monitor.size.height / scale,
  };
}

async function currentDisplay(): Promise<DisplayRect | null> {
  const monitor = (await currentMonitor()) ?? (await primaryMonitor());
  return monitor ? displayRect(monitor) : null;
}

/** Dev-only gallery (`/meeting-indicator?qa=all&theme=dark`) for review
 *  screenshots: every state on a desktop-like backdrop, no backend needed. */
function MeetingIndicatorQaGallery({ theme }: { theme: Theme }) {
  const states: { label: string; view: IndicatorView; revealed?: boolean }[] = [
    { label: "Detected", view: { kind: "detected", app: "Google Meet", icon: null } },
    { label: "Auto start", view: { kind: "autostart", app: "Zoom" } },
    { label: "Recording", view: { kind: "recording" } },
    { label: "Recording, hovered", view: { kind: "recording" }, revealed: true },
    { label: "Call ended", view: { kind: "ended" } },
    { label: "Saving", view: { kind: "saving" } },
    { label: "Saved", view: { kind: "saved", meetingId: "0".repeat(32) } },
  ];
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);
  return (
    <div
      data-testid="meeting-indicator-qa"
      className="min-h-screen p-8 flex flex-col gap-5 items-start"
      style={{
        ...(theme === "dark" ? HUD_DARK_DESKTOP_PALETTE : HUD_LIGHT_DESKTOP_PALETTE),
        ...(theme === "dark" ? MEETING_DARK : MEETING_LIGHT),
        "--hud-desktop-border": theme === "dark" ? HUD_DARK_DESKTOP_BORDER : HUD_LIGHT_DESKTOP_BORDER,
        "--hud-desktop-elevation": theme === "dark" ? HUD_DARK_DESKTOP_ELEVATION : HUD_LIGHT_DESKTOP_ELEVATION,
        background:
          theme === "dark"
            ? "linear-gradient(160deg, #1b2735 0%, #243445 50%, #2f3f50 100%)"
            : "linear-gradient(160deg, #6d8aa6 0%, #8fa8bf 40%, #b7c6d3 100%)",
      } as CSSProperties}
    >
      {states.map((s) => (
        <div key={s.label} className="flex items-center gap-4">
          <span className="w-36 text-[11px] font-medium" style={{ color: theme === "dark" ? "#A6B9CC" : "#fff" }}>
            {s.label}
          </span>
          <MeetingIndicatorPill view={s.view} elapsedS={1458} revealed={s.revealed ?? false} />
        </div>
      ))}
    </div>
  );
}

export function MeetingIndicatorWindow() {
  if (import.meta.env.DEV && typeof window !== "undefined") {
    const params = new URLSearchParams(window.location.search);
    if (params.get("qa") === "all") {
      return <MeetingIndicatorQaGallery theme={params.get("theme") === "dark" ? "dark" : "light"} />;
    }
  }
  return <MeetingIndicatorWindowLive />;
}

function MeetingIndicatorWindowLive() {
  const [theme, setTheme] = useState<Theme>("light");
  const { connected, subscribe } = useAppSocket(true);
  const [meeting, setMeeting] = useState<{ snapshot: MeetingStateSnapshot; at: number } | null>(null);
  const [detection, setDetection] = useState<MeetingDetectionState>(IDLE_MEETING_DETECTION);
  const [memory, setMemory] = useState<IndicatorMemory>(EMPTY_MEMORY);
  const [now, setNow] = useState(() => Date.now());
  const [hovered, setHovered] = useState(false);
  const [pinnedOpen, setPinnedOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const pillRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<DragState | null>(null);
  const boundsChain = useRef<Promise<void>>(Promise.resolve());
  const shownRef = useRef(false);

  useEffect(() => {
    document.documentElement.style.setProperty("background", "transparent", "important");
    document.body.style.setProperty("background", "transparent", "important");
  }, []);

  useEffect(() => {
    const apply = (next: unknown) => {
      if (next !== "light" && next !== "dark") return;
      document.documentElement.setAttribute("data-theme", next);
      setTheme(next);
    };
    try {
      apply(localStorage.getItem("ws-theme"));
    } catch {
      // Keep the startup theme.
    }
    let unlisten: (() => void) | undefined;
    let disposed = false;
    listen<string>("theme-changed", (event) => apply(event.payload)).then(
      (dispose) => (disposed ? dispose() : (unlisten = dispose)),
      () => {
        // Browser development.
      },
    );
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  const applyMeeting = useCallback((snapshot: MeetingStateSnapshot) => {
    const at = Date.now();
    setMeeting({ snapshot, at });
    setMemory((current) => rememberMeeting(current, snapshot, at));
    setNow(at);
  }, []);

  // A fresh read on every (re)connect; events keep it current between.
  useEffect(() => {
    if (!connected) return;
    let cancelled = false;
    void getMeetingState().then(
      (snapshot) => !cancelled && applyMeeting(snapshot),
      (err) => console.warn(`[MeetingIndicator] state read failed error_type=${errorType(err)}`),
    );
    void getMeetingDetection().then(
      (next) => !cancelled && setDetection(next),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [connected, applyMeeting]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.type === "meeting.state") {
          const { type: _type, ...snapshot } = event;
          applyMeeting(snapshot);
        } else if (event.type === "meeting.detection") {
          setDetection({ state: event.state, app: event.app, icon: event.icon });
        }
      }),
    [subscribe, applyMeeting],
  );

  const view = indicatorView(meeting?.snapshot ?? null, detection, memory, now);
  const elapsedS =
    meeting?.snapshot.elapsed_s != null ? meeting.snapshot.elapsed_s + (now - meeting.at) / 1000 : 0;

  // The clock ticks while recording; Meeting saved hides on its own.
  useEffect(() => {
    if (view.kind === "recording" || view.kind === "ended" || view.kind === "autostart") {
      const id = window.setInterval(() => setNow(Date.now()), 1000);
      return () => window.clearInterval(id);
    }
    if (view.kind === "saved" && memory.saved && !hovered) {
      const left = SAVED_VISIBLE_MS - (Date.now() - memory.saved.at);
      const id = window.setTimeout(() => setNow(Date.now()), Math.max(0, left));
      return () => window.clearTimeout(id);
    }
    return undefined;
  }, [view.kind, memory.saved, hovered]);

  // Hovering Meeting saved keeps it up; leaving restarts its 8 seconds.
  useEffect(() => {
    if (!hovered && view.kind === "saved") {
      setMemory((m) => (m.saved ? { ...m, saved: { ...m.saved, at: Date.now() } } : m));
    }
    // Only on hover leaving.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hovered]);

  useEffect(() => {
    if (view.kind !== "recording") setPinnedOpen(false);
  }, [view.kind]);

  // macOS reports hover natively: the panel never becomes key, so WebKit
  // delivers no DOM hover there.
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    let disposed = false;
    listen<boolean>(MEETING_INDICATOR_HOVER_EVENT, (event) => {
      if (!dragRef.current?.dragging) setHovered(event.payload === true);
    }).then(
      (dispose) => (disposed ? dispose() : (unlisten = dispose)),
      () => undefined,
    );
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  const revealed = hovered || pinnedOpen;
  const clockText = view.kind === "recording" || view.kind === "ended" ? formatElapsed(elapsedS) : "";

  // Size the window to the pill, keep it at its anchor on this display, and
  // show or hide it. Serialized so native calls never interleave.
  useLayoutEffect(() => {
    if (!isTauri()) return;
    const pill = pillRef.current;
    const visible = view.kind !== "hidden" && pill !== null;
    const width = visible ? Math.ceil(pill.offsetWidth) + PAD * 2 : 0;
    const height = visible ? Math.ceil(pill.offsetHeight) + PAD * 2 : 0;
    boundsChain.current = boundsChain.current.then(async () => {
      const win = getCurrentWindow();
      try {
        if (!visible) {
          if (shownRef.current) {
            await win.hide();
            shownRef.current = false;
          }
          return;
        }
        if (dragRef.current?.dragging) return;
        const display = await currentDisplay();
        if (!display) return;
        const bounds = boundsFor(display, readAnchor(display), width, height);
        await invoke("set_hud_bounds", bounds);
        if (!shownRef.current) {
          await win.show();
          shownRef.current = true;
        }
      } catch (err) {
        console.error(`[MeetingIndicator] window update failed error_type=${errorType(err)}`);
      }
    });
  }, [view.kind, revealed, clockText.length, detection.app]);

  // --------------------------------------------------------------- actions

  const act = useCallback(async (name: string, action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      console.warn(`[MeetingIndicator] action=${name} failed error_type=${errorType(err)}`);
    } finally {
      setBusy(false);
    }
  }, []);

  const handOff = useCallback(async (request: MeetingIndicatorRequest) => {
    await invoke("show_main_window_from_overlay");
    await emitTo("main", MEETING_INDICATOR_REQUEST_EVENT, request);
  }, []);

  const onRecord = () =>
    void act("record", async () => {
      // The first meeting goes through the Start dialog, which carries the
      // reminder to let people know they're being recorded.
      const config = await getConfig();
      if (!config.meeting_consent_shown) {
        await dismissMeetingDetection();
        await handOff({ kind: "start" });
        return;
      }
      applyMeeting(await startMeeting(""));
    });
  const onNotNow = () => void act("dismiss", async () => setDetection(await dismissMeetingDetection()));
  const onEnd = () => void act("end", async () => applyMeeting(await endMeeting()));
  const onKeep = () => void act("keep", async () => setDetection(await keepMeetingRecording()));
  const onOpen = () =>
    void act("open", async () => {
      if (view.kind !== "saved") return;
      await handOff({ kind: "open", meeting_id: view.meetingId });
      setMemory((m) => ({ ...m, saved: null }));
    });

  // --------------------------------------------------------------- drag

  const onPointerDown = useCallback(async (event: ReactPointerEvent<HTMLDivElement>) => {
    if ((event.target as HTMLElement | null)?.closest("[data-meeting-indicator-action]")) return;
    if (!isTauri() || dragRef.current) return;
    const target = event.currentTarget;
    const pointerId = event.pointerId;
    const startScreenX = event.screenX;
    const startScreenY = event.screenY;
    const win = getCurrentWindow();
    const [position, monitor] = await Promise.all([win.outerPosition(), currentMonitor()]);
    if (!monitor) return;
    const scale = monitor.scaleFactor || 1;
    dragRef.current = {
      pointerId,
      target,
      startScreenX,
      startScreenY,
      startX: position.x / scale,
      startY: position.y / scale,
      moved: 0,
      dragging: false,
      display: displayRect(monitor),
    };
  }, []);

  const onPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    drag.moved = Math.hypot(event.screenX - drag.startScreenX, event.screenY - drag.startScreenY);
    if (!drag.dragging) {
      if (drag.moved < DRAG_THRESHOLD_PX) return;
      drag.dragging = true;
      try {
        drag.target.setPointerCapture(drag.pointerId);
      } catch {
        // Keep moving while the pointer stays inside the window.
      }
    }
    const x = drag.startX + (event.screenX - drag.startScreenX);
    const y = drag.startY + (event.screenY - drag.startScreenY);
    void invoke("set_current_window_logical_position", { x, y }).catch(() => undefined);
  }, []);

  const finishPointer = useCallback(
    async (event: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== event.pointerId) return;
      dragRef.current = null;
      if (!drag.dragging) {
        // A click on the recording pill pins End meeting open, or closes it.
        if (!cancelled && view.kind === "recording") setPinnedOpen((open) => !open);
        return;
      }
      try {
        const win = getCurrentWindow();
        const [position, size, monitor] = await Promise.all([win.outerPosition(), win.outerSize(), currentMonitor()]);
        const scale = monitor?.scaleFactor || 1;
        const display = monitor ? displayRect(monitor) : drag.display;
        const width = size.width / scale;
        const height = size.height / scale;
        const anchor = anchorFromWindow(display, position.x / scale, position.y / scale, width, height);
        saveAnchor(display, anchor);
        await invoke("set_hud_bounds", boundsFor(display, anchor, width, height));
      } catch (err) {
        console.warn(`[MeetingIndicator] drag settle failed error_type=${errorType(err)}`);
      }
    },
    [view.kind],
  );

  const palette = theme === "dark" ? HUD_DARK_DESKTOP_PALETTE : HUD_LIGHT_DESKTOP_PALETTE;
  return (
    <div
      className="flex h-full w-full items-start justify-center cursor-grab active:cursor-grabbing"
      data-testid="meeting-indicator-window-root"
      data-hud-palette={`desktop-${theme}`}
      style={{
        ...palette,
        ...(theme === "dark" ? MEETING_DARK : MEETING_LIGHT),
        "--hud-desktop-border": theme === "dark" ? HUD_DARK_DESKTOP_BORDER : HUD_LIGHT_DESKTOP_BORDER,
        "--hud-desktop-elevation": theme === "dark" ? HUD_DARK_DESKTOP_ELEVATION : HUD_LIGHT_DESKTOP_ELEVATION,
        background: "transparent",
        padding: PAD,
        touchAction: "none",
      } as CSSProperties}
      onPointerEnter={() => setHovered(true)}
      onPointerLeave={() => !dragRef.current?.dragging && setHovered(false)}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={(event) => void finishPointer(event, false)}
      onPointerCancel={(event) => void finishPointer(event, true)}
    >
      <div ref={pillRef} className="inline-flex">
        <MeetingIndicatorPill
          view={view}
          elapsedS={elapsedS}
          revealed={revealed}
          busy={busy}
          onRecord={onRecord}
          onNotNow={onNotNow}
          onEnd={onEnd}
          onKeep={onKeep}
          onOpen={onOpen}
        />
      </div>
    </div>
  );
}
