import { useCallback, useEffect, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { getLockdownStatus } from "../../lib/api/lockdown";
import {
  CHATGPT_USAGE_URL,
  SIGNED_OUT,
  cancelChatGptSignIn,
  getChatGptSession,
  signOutOfChatGpt,
  startChatGptSignIn,
  type ChatGptSessionStatus,
} from "../../lib/api/openaiSignIn";
import type { AppEvent } from "../../lib/socket/events";

/** Opens an external page after a fresh Lockdown check. Returns false when
 *  Lockdown (or an unknown policy) blocks it. */
export async function openExternal(url: string): Promise<boolean> {
  try {
    const status = await getLockdownStatus();
    if (status.enabled !== false || status.managed !== false) return false;
  } catch {
    return false;
  }
  if (isTauri()) {
    const { open } = await import("@tauri-apps/plugin-shell");
    await open(url);
  } else {
    window.open(url, "_blank", "noopener");
  }
  return true;
}

export function openManageUsage(): Promise<boolean> {
  return openExternal(CHATGPT_USAGE_URL);
}

export interface ChatGptSession {
  status: ChatGptSessionStatus;
  /** A start, cancel or sign-out request is in flight. */
  busy: boolean;
  signIn: () => Promise<void>;
  reopen: () => Promise<void>;
  cancel: () => Promise<void>;
  signOut: () => Promise<void>;
}

/** The app's one Sign in with ChatGPT session, shared by Enhancement and
 *  meeting notes. Status arrives on load and on every backend change. */
export function useChatGptSession(
  subscribe?: (handler: (event: AppEvent) => void) => () => void,
): ChatGptSession {
  const [status, setStatus] = useState<ChatGptSessionStatus>(SIGNED_OUT);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    getChatGptSession()
      .then((next) => { if (!cancelled) setStatus(next); })
      .catch(() => { /* keep signed out; the card offers sign-in */ });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!subscribe) return;
    return subscribe((event) => {
      if (event.type !== "enhancement.openai_session") return;
      const { type: _type, ...next } = event;
      setStatus(next);
    });
  }, [subscribe]);

  // Without the socket (the notes picker), follow a pending sign-in by polling
  // until the browser flow ends.
  useEffect(() => {
    if (subscribe || status.state !== "pending") return;
    const timer = setInterval(() => {
      getChatGptSession().then(setStatus).catch(() => {});
    }, 1500);
    return () => clearInterval(timer);
  }, [subscribe, status.state]);

  const run = useCallback(async (action: () => Promise<ChatGptSessionStatus>) => {
    setBusy(true);
    try {
      const next = await action();
      setStatus(next);
      return next;
    } catch {
      setStatus((current) => ({ ...current, state: "failed", reason: "failed" }));
      return null;
    } finally {
      setBusy(false);
    }
  }, []);

  const signIn = useCallback(async () => {
    const next = await run(startChatGptSignIn);
    if (next?.authorize_url) {
      const opened = await openExternal(next.authorize_url).catch(() => false);
      if (!opened) await run(cancelChatGptSignIn);
    }
  }, [run]);

  const reopen = useCallback(async () => {
    if (status.authorize_url) await openExternal(status.authorize_url).catch(() => false);
  }, [status.authorize_url]);

  const cancel = useCallback(async () => { await run(cancelChatGptSignIn); }, [run]);
  const signOut = useCallback(async () => { await run(signOutOfChatGpt); }, [run]);

  return { status, busy, signIn, reopen, cancel, signOut };
}
