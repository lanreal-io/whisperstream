import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { emitTo } from "@tauri-apps/api/event";
import { getConfig } from "../../lib/api/config";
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
} from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { MEETING_INDICATOR_REQUEST_EVENT, type MeetingIndicatorRequest } from "../../lib/meetingIndicator";
import type { AppEvent } from "../../lib/socket/events";
import {
  EMPTY_MEMORY,
  SAVED_VISIBLE_MS,
  indicatorView,
  rememberMeeting,
  type IndicatorMemory,
  type IndicatorView,
} from "./model";

export interface LiveMeeting {
  view: IndicatorView;
  elapsedS: number;
  busy: boolean;
  onRecord: () => void;
  onNotNow: () => void;
  onEnd: () => void;
  onKeep: () => void;
  onOpen: () => void;
}

/**
 * The meeting indicator's live state: the meeting and detection snapshots, the
 * view they make, the ticking clock and the actions. Both windows that show
 * part of it use this: the meeting-indicator window (the detected prompt) and
 * the HUD (the live meeting at the dictation spot). Each folds the same socket
 * events, so they always agree on the view.
 *
 * `holdSaved` keeps Meeting saved up while the pointer is on it; letting go
 * restarts its 8 seconds.
 */
export function useLiveMeeting({
  connected,
  subscribe,
  holdSaved,
  logTag,
}: {
  connected: boolean;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  holdSaved: boolean;
  logTag: string;
}): LiveMeeting {
  const [meeting, setMeeting] = useState<{ snapshot: MeetingStateSnapshot; at: number } | null>(null);
  const [detection, setDetection] = useState<MeetingDetectionState>(IDLE_MEETING_DETECTION);
  const [memory, setMemory] = useState<IndicatorMemory>(EMPTY_MEMORY);
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);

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
      (err) => console.warn(`[${logTag}] meeting state read failed error_type=${errorType(err)}`),
    );
    void getMeetingDetection().then(
      (next) => !cancelled && setDetection(next),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [connected, applyMeeting, logTag]);

  useEffect(
    () =>
      subscribe((event) => {
        if (event.type === "meeting.state") {
          const { type: _type, ...snapshot } = event;
          applyMeeting(snapshot);
        } else if (event.type === "meeting.detection") {
          setDetection({ state: event.state, app: event.app });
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
    if (view.kind === "saved" && memory.saved && !holdSaved) {
      const left = SAVED_VISIBLE_MS - (Date.now() - memory.saved.at);
      const id = window.setTimeout(() => setNow(Date.now()), Math.max(0, left));
      return () => window.clearTimeout(id);
    }
    return undefined;
  }, [view.kind, memory.saved, holdSaved]);

  useEffect(() => {
    if (!holdSaved && view.kind === "saved") {
      setMemory((m) => (m.saved ? { ...m, saved: { ...m.saved, at: Date.now() } } : m));
    }
    // Only on the hold ending.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [holdSaved]);

  const act = useCallback(
    async (name: string, action: () => Promise<unknown>) => {
      setBusy(true);
      try {
        await action();
      } catch (err) {
        console.warn(`[${logTag}] action=${name} failed error_type=${errorType(err)}`);
      } finally {
        setBusy(false);
      }
    },
    [logTag],
  );

  const handOff = useCallback(async (request: MeetingIndicatorRequest) => {
    await invoke("show_main_window_from_overlay");
    await emitTo("main", MEETING_INDICATOR_REQUEST_EVENT, request);
  }, []);

  const savedMeetingId = view.kind === "saved" ? view.meetingId : null;
  return {
    view,
    elapsedS,
    busy,
    onRecord: () =>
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
      }),
    onNotNow: () => void act("dismiss", async () => setDetection(await dismissMeetingDetection())),
    onEnd: () => void act("end", async () => applyMeeting(await endMeeting())),
    onKeep: () => void act("keep", async () => setDetection(await keepMeetingRecording())),
    onOpen: () =>
      void act("open", async () => {
        if (savedMeetingId === null) return;
        await handOff({ kind: "open", meeting_id: savedMeetingId });
        setMemory((m) => ({ ...m, saved: null }));
      }),
  };
}

/** Views the meeting-indicator window shows at the top: the offer to record
 *  and the brief automatic-start confirmation. Every other visible view is the
 *  live meeting, shown by the HUD at the dictation spot. */
export function isMeetingPromptView(view: IndicatorView): boolean {
  return view.kind === "detected" || view.kind === "autostart";
}

/** Views the HUD shows at the dictation spot. */
export function isLiveMeetingView(view: IndicatorView): boolean {
  return view.kind === "recording" || view.kind === "ended" || view.kind === "saving" || view.kind === "saved";
}
