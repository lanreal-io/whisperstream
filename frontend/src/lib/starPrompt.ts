import { emit, listen } from "@tauri-apps/api/event";
import { WebviewWindow } from "@tauri-apps/api/webviewWindow";
import type { AppEvent } from "./socket/events";

// When the star card may show, and what takes it away. This runs in the card's
// own window: macOS suspends the main window while it is closed to the menu
// bar, which is how most dictation happens. The main window only answers whether
// one of its dialogs is open.

const CHECK_EVENT = "popup-review:check";
const ANSWER_EVENT = "popup-review:answer";
/** A visible main window answers in milliseconds. Silence means it is fully
 *  covered, and suspended, so its dialogs aren't in view either. */
const ANSWER_TIMEOUT_MS = 500;
// In-window dialogs, tours and offers. A few, such as the model download, have
// no dialog role, so match the full-window layer they all share too.
const IN_WINDOW_OVERLAY = '[role="dialog"], [role="alertdialog"], .fixed.inset-0';
const OTHER_POPUPS = ["popup-eula", "popup-error", "popup-update"];

async function isVisible(label: string): Promise<boolean> {
  return (await (await WebviewWindow.getByLabel(label))?.isVisible()) ?? false;
}

async function mainWindowHasOverlay(): Promise<boolean> {
  let unlisten: (() => void) | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await new Promise<boolean>((resolve, reject) => {
      timer = setTimeout(() => resolve(false), ANSWER_TIMEOUT_MS);
      listen<boolean>(ANSWER_EVENT, (event) => resolve(event.payload))
        .then((stop) => { unlisten = stop; return emit(CHECK_EVENT); })
        .catch(reject);
    });
  } finally {
    clearTimeout(timer);
    unlisten?.();
  }
}

/** Card window: whether another of our windows or dialogs is open. A skipped
 *  offer isn't counted, so the next successful paste can try again. */
export async function somethingElseIsOpen(): Promise<boolean> {
  try {
    if ((await Promise.all(OTHER_POPUPS.map(isVisible))).some(Boolean)) return true;
    return (await isVisible("main")) && (await mainWindowHasOverlay());
  } catch {
    return true;
  }
}

/** Main window: answer the card's question. Returns the cleanup. */
export function answerStarCardChecks(): () => void {
  const listener = listen(CHECK_EVENT, () => {
    void emit(ANSWER_EVENT, document.querySelector(IN_WINDOW_OVERLAY) !== null).catch(() => {});
  }).catch(() => () => {});
  return () => { void listener.then((unlisten) => unlisten()); };
}

/** Dictation, a meeting recording or Lockdown started: the card gets out of the way. */
export function takesStarCardAway(event: AppEvent): boolean {
  switch (event.type) {
    case "state.arming": return event.active;
    case "state.recording": return event.recording;
    case "dictation.state": return event.phase === "recording";
    case "meeting.state": return event.phase === "recording";
    case "lockdown.changed": return event.enabled;
    default: return false;
  }
}
