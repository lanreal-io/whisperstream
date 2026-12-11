import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { currentMonitor, getCurrentWindow, primaryMonitor, type Monitor } from "@tauri-apps/api/window";
import { errorType } from "../lib/logCapture";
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
  anchorFromWindow,
  boundsFor,
  readAnchor,
  saveAnchor,
  type DisplayRect,
  type IndicatorView,
} from "./meetingIndicator/model";
import { MEETING_DARK, MEETING_LIGHT, MeetingIndicatorPill } from "./meetingIndicator/pill";
import { isMeetingPromptView, useLiveMeeting } from "./meetingIndicator/useLiveMeeting";

export { MeetingIndicatorPill };

// The meeting indicator window: a separate always-on-top pill, top center by
// default and draggable, that offers to record a detected call and briefly
// confirms an automatic start. Once a meeting records, the HUD shows it at the
// dictation spot (pages/HUD.tsx with meetingIndicator/useLiveMeeting.ts).

/** Room around the pill for its shadow; the window is the pill plus this. */
const PAD = 8;
const DRAG_THRESHOLD_PX = 5;

type Theme = "light" | "dark";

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

// ------------------------------------------------------------------ window

function displayRect(monitor: Monitor): DisplayRect {
  const scale = monitor.scaleFactor || 1;
  return {
    key: `${monitor.name ?? "display"}|${monitor.size.width}x${monitor.size.height}`,
    x: monitor.position.x / scale,
    y: monitor.position.y / scale,
    width: monitor.size.width / scale,
    height: monitor.size.height / scale,
    work: monitor.workArea
      ? {
          x: monitor.workArea.position.x / scale,
          y: monitor.workArea.position.y / scale,
          width: monitor.workArea.size.width / scale,
          height: monitor.workArea.size.height / scale,
        }
      : undefined,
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
    { label: "Detected", view: { kind: "detected", app: "Google Meet" } },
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

  // This window shows only the offer to record and the automatic-start
  // confirmation; the live meeting is the HUD's, at the dictation spot.
  const live = useLiveMeeting({ connected, subscribe, holdSaved: false, logTag: "MeetingIndicator" });
  const view: IndicatorView = isMeetingPromptView(live.view) ? live.view : { kind: "hidden" };
  const promptApp = view.kind === "detected" || view.kind === "autostart" ? view.app : "";

  // The pill's rendered size. Re-measured when it changes, not only when the
  // view does: the first layout can run before the webfont loads, and a window
  // sized from that fallback text clips the pill once Inter arrives.
  const [pillSize, setPillSize] = useState("");
  useLayoutEffect(() => {
    const pill = pillRef.current;
    if (pill === null || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      setPillSize(`${Math.ceil(pill.offsetWidth)}x${Math.ceil(pill.offsetHeight)}`);
    });
    observer.observe(pill);
    return () => observer.disconnect();
  }, []);

  // Size the window to the pill, keep it at its anchor on this display, and
  // show or hide it. Serialized so native calls never interleave. The prompt
  // changes width only when its content does, never on hover.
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
  }, [view.kind, promptApp, pillSize]);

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
      if (!drag.dragging || cancelled) return;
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
    [],
  );

  const palette = theme === "dark" ? HUD_DARK_DESKTOP_PALETTE : HUD_LIGHT_DESKTOP_PALETTE;
  return (
    <div
      className="flex h-full w-full items-start justify-center"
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
    >
      <div
        ref={pillRef}
        data-meeting-indicator-pill
        // w-max: measure the pill's own width, never the window's. WebKit (the
        // Mac webview) shrinks this flex item to a too-narrow window, so the
        // window was sized from the clipped width and never grew.
        className="inline-flex w-max shrink-0 cursor-grab active:cursor-grabbing"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={(event) => void finishPointer(event, false)}
        onPointerCancel={(event) => void finishPointer(event, true)}
      >
        <MeetingIndicatorPill
          view={view}
          elapsedS={live.elapsedS}
          revealed={false}
          busy={live.busy}
          onRecord={live.onRecord}
          onNotNow={live.onNotNow}
        />
      </div>
    </div>
  );
}
