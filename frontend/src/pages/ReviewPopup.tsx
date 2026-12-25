import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  availableMonitors,
  currentMonitor,
  cursorPosition,
  getCurrentWindow,
  PhysicalPosition,
  primaryMonitor,
  type Monitor,
} from "@tauri-apps/api/window";
import { dismissReview } from "../lib/api/feedback";
import { errorType, flushLogSync } from "../lib/logCapture";
import { openStarLink } from "../lib/starLink";
import { useAppSocket } from "../lib/socket/connection";
import { somethingElseIsOpen, takesStarCardAway } from "../lib/starPrompt";
import { applyWindowLifecycle, publishPopupVisibility } from "../lib/windowLifecycle";
import { usesNativeWindowControls } from "../lib/windowChrome";
import { CARD_PAD, cardBounds, monitorAt } from "./star/placement";
import { StarCard, type StarAsk, type StarNotice } from "./star/StarCard";

/** Taken away sooner than this by a new recording, the card doesn't count. */
export const COUNT_AFTER_MS = 3_000;
/** Ignored this long, the card leaves. Pointing at it pauses the clock. */
export const HIDE_AFTER_MS = 30_000;
/** Native pointer enter/exit: WebKit sends no hover to a never-key window. */
const HOVER_EVENT = "popup-review-hover";
const FADE_MS = 160;

type Theme = "light" | "dark";
type CloseReason = "later" | "never" | "github" | "interrupted";

function currentTheme(): Theme {
  return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}

/** The display being used: the one under the pointer, else the main one. */
async function targetMonitor(mac: boolean): Promise<Monitor | null> {
  const [monitors, primary] = await Promise.all([availableMonitors(), primaryMonitor()]);
  try {
    const cursor = await cursorPosition();
    return monitorAt(monitors, cursor, primary?.scaleFactor || 1, mac) ?? primary ?? monitors[0] ?? null;
  } catch {
    return primary ?? monitors[0] ?? null;
  }
}

async function hideWindow(): Promise<void> {
  await flushLogSync().catch(() => {});
  if (!(await applyWindowLifecycle("review", "hide"))) {
    await getCurrentWindow().hide();
    await publishPopupVisibility("popup-review", false);
  }
}

export function ReviewPopup() {
  const [show, setShow] = useState<{ id: number; ask: StarAsk } | null>(null);
  const [visible, setVisible] = useState(false);
  const [notice, setNotice] = useState<StarNotice | null>(null);
  const [opening, setOpening] = useState(false);
  const [theme, setTheme] = useState<Theme>(currentTheme);
  const cardRef = useRef<HTMLElement | null>(null);
  const monitorRef = useRef<Monitor | null>(null);
  // One showing of the card. `closed` makes the first outcome the only one.
  const showing = useRef({ closed: true, counted: false });
  const countTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const hideTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const hideClock = useRef({ left: HIDE_AFTER_MS, since: 0 });

  const stopTimers = useCallback(() => {
    clearTimeout(countTimer.current);
    clearTimeout(hideTimer.current);
    hideTimer.current = undefined;
  }, []);

  const count = useCallback(() => {
    if (showing.current.counted) return;
    showing.current.counted = true;
    void dismissReview("shown");
  }, []);

  const close = useCallback((reason: CloseReason) => {
    if (showing.current.closed) return;
    showing.current.closed = true;
    stopTimers();
    if (reason !== "interrupted") count();
    if (reason === "never" || reason === "github") void dismissReview(reason);
    console.log(`[ReviewPopup] closed reason=${reason} counted=${showing.current.counted}`);
    setVisible(false);
    const owner = showing.current;
    const hide = () => {
      // A newer showing owns the window now.
      if (showing.current !== owner) return;
      hideWindow().catch((err) => console.error(`[ReviewPopup] hide failed error_type=${errorType(err)}`));
    };
    if (reason === "interrupted") hide();
    else setTimeout(hide, FADE_MS);
  }, [count, stopTimers]);

  const resumeHide = useCallback(() => {
    if (showing.current.closed || hideTimer.current !== undefined) return;
    hideClock.current.since = Date.now();
    hideTimer.current = setTimeout(() => close("later"), hideClock.current.left);
  }, [close]);

  const pauseHide = useCallback(() => {
    if (hideTimer.current === undefined) return;
    clearTimeout(hideTimer.current);
    hideTimer.current = undefined;
    hideClock.current.left = Math.max(0, hideClock.current.left - (Date.now() - hideClock.current.since));
  }, []);

  useEffect(() => {
    document.documentElement.style.setProperty("background", "transparent", "important");
    document.body.style.setProperty("background", "transparent", "important");
  }, []);

  const begin = useCallback((ask: StarAsk) => {
    stopTimers();
    showing.current = { closed: false, counted: false };
    hideClock.current = { left: HIDE_AFTER_MS, since: 0 };
    setNotice(null);
    setOpening(false);
    setVisible(false);
    setTheme(currentTheme());
    setShow((previous) => ({ id: (previous?.id ?? 0) + 1, ask }));
  }, [stopTimers]);

  // The backend picks the moment. Listening here rather than in the main window
  // keeps the card working while macOS suspends that window.
  const { subscribe } = useAppSocket();
  useEffect(() => subscribe((event) => {
    if (event.type === "review.prompt") {
      if (showing.current.closed) begin(event.ask === "later" ? "later" : "first");
    } else if (takesStarCardAway(event)) {
      close("interrupted");
    }
  }), [begin, close, subscribe]);

  useEffect(() => {
    const listeners = [
      // Dev previews (?forceReviewPrompt=1).
      listen<{ ask?: string } | null>("popup-review:show", (event) =>
        begin(event.payload?.ask === "later" ? "later" : "first")),
      // Published after the native window is really on screen.
      listen("popup-review:shown", () => {
        if (showing.current.closed) return;
        console.log("[ReviewPopup] shown");
        setVisible(true);
        clearTimeout(countTimer.current);
        countTimer.current = setTimeout(count, COUNT_AFTER_MS);
        resumeHide();
      }),
      listen<boolean>(HOVER_EVENT, (event) => (event.payload ? pauseHide() : resumeHide())),
      listen<string>("theme-changed", (event) => {
        if (event.payload !== "light" && event.payload !== "dark") return;
        document.documentElement.setAttribute("data-theme", event.payload);
        setTheme(event.payload);
      }),
    ].map((listener) => listener.catch(() => () => {}));
    return () => {
      stopTimers();
      for (const listener of listeners) void listener.then((unlisten) => unlisten());
    };
  }, [begin, count, pauseHide, resumeHide, stopTimers]);

  const fitWindow = useCallback(async () => {
    const card = cardRef.current;
    const monitor = monitorRef.current;
    if (!card || !monitor) return;
    await invoke("set_hud_bounds", cardBounds(monitor, card.offsetWidth, card.offsetHeight));
  }, []);

  // Place the hidden window, then show it. If placing fails the card stays
  // hidden, so it can never appear out of place.
  useLayoutEffect(() => {
    if (!show || !isTauri()) return;
    const owner = showing.current;
    // An offer that never showed is dropped quietly and isn't counted.
    const drop = () => { owner.closed = true; };
    void (async () => {
      try {
        if (await somethingElseIsOpen()) {
          console.log("[ReviewPopup] skipped reason=other_window");
          return drop();
        }
        const mac = usesNativeWindowControls();
        monitorRef.current = await targetMonitor(mac);
        if (!monitorRef.current) return drop();
        if (!mac) {
          // Move first: Windows sizes in the scale of the display it is on.
          const { x, y } = monitorRef.current.position;
          await getCurrentWindow().setPosition(new PhysicalPosition(x, y));
          monitorRef.current = (await currentMonitor()) ?? monitorRef.current;
        }
        await document.fonts?.ready;
        await fitWindow();
        if (showing.current !== owner || owner.closed) return;
        await applyWindowLifecycle("review", "show");
        // Taken away while it was being shown: that hide may have run first.
        if (showing.current === owner && owner.closed) await hideWindow();
      } catch (err) {
        drop();
        console.error(`[ReviewPopup] placement failed error_type=${errorType(err)}`);
      }
    })();
  }, [show, fitWindow]);

  // The failure line makes the card taller; keep its bottom edge in place.
  useLayoutEffect(() => {
    if (!visible || !isTauri()) return;
    fitWindow().catch((err) => console.error(`[ReviewPopup] resize failed error_type=${errorType(err)}`));
  }, [notice, visible, fitWindow]);

  const star = useCallback(async () => {
    const owner = showing.current;
    if (owner.closed || opening) return;
    setOpening(true);
    setNotice(null);
    const outcome = await openStarLink("card");
    if (outcome === "opened" && owner.closed) void dismissReview("github");
    if (showing.current !== owner || owner.closed) return;
    setOpening(false);
    if (outcome === "opened") close("github");
    else setNotice(outcome);
  }, [close, opening]);

  if (!show) return null;
  return (
    <div className="flex h-full w-full items-end justify-end" style={{ background: "transparent", padding: CARD_PAD }}>
      <div
        onMouseEnter={pauseHide}
        onMouseLeave={resumeHide}
        data-visible={visible}
        className={`transition-[opacity,transform] duration-150 ease-out motion-reduce:transition-none ${
          visible ? "opacity-100 translate-y-0" : "opacity-0 translate-y-2"
        }`}
      >
        <StarCard
          key={show.id}
          ref={cardRef}
          ask={show.ask}
          theme={theme}
          notice={notice}
          opening={opening}
          onStar={() => void star()}
          onClose={() => close("later")}
          onNever={() => close("never")}
        />
      </div>
    </div>
  );
}
