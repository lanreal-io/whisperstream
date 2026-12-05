import { useEffect, useState } from "react";
import { getMeetingState, type MeetingStateSnapshot } from "../../lib/api/meetings";
import type { AppEvent } from "../../lib/socket/events";
import { errorType } from "../../lib/logCapture";

/** The content-free meeting snapshot plus when it arrived, so the elapsed
 *  clock can tick locally between `meeting.state` events. */
export interface MeetingStateHandle {
  state: MeetingStateSnapshot | null;
  receivedAt: number;
}

/** App-level meeting state: fetched on mount and on reconnect, then kept live
 *  by `meeting.state`. Drives Meetings tab visibility and the sidebar dot. */
export function useMeetingState(
  subscribe: (handler: (event: AppEvent) => void) => () => void,
  connected: boolean,
): MeetingStateHandle {
  const [handle, setHandle] = useState<MeetingStateHandle>({ state: null, receivedAt: 0 });

  useEffect(() => {
    if (!connected) return;
    let cancelled = false;
    getMeetingState()
      .then((state) => {
        if (!cancelled) setHandle({ state, receivedAt: Date.now() });
      })
      .catch((err) => {
        console.error(`[Meetings] state fetch failed error_type=${errorType(err)}`);
      });
    return () => {
      cancelled = true;
    };
  }, [connected]);

  // Permission changes made in System Settings send no event; refresh the
  // content-free snapshot when the app window regains focus.
  useEffect(() => {
    if (!connected) return;
    const refresh = () => {
      getMeetingState()
        .then((state) => setHandle({ state, receivedAt: Date.now() }))
        .catch((err) => {
          console.error(`[Meetings] state refresh failed error_type=${errorType(err)}`);
        });
    };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [connected]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.type !== "meeting.state") return;
        const { type: _type, ...state } = event;
        setHandle({ state, receivedAt: Date.now() });
      }),
    [subscribe],
  );

  return handle;
}

/** Elapsed recording seconds, ticking once a second while recording. */
export function useElapsed(handle: MeetingStateHandle): number {
  const [now, setNow] = useState(() => Date.now());
  const recording = handle.state?.phase === "recording";
  useEffect(() => {
    if (!recording) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [recording]);
  if (!recording || handle.state?.elapsed_s == null) return 0;
  return handle.state.elapsed_s + Math.max(0, (now - handle.receivedAt) / 1000);
}
