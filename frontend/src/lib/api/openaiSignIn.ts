import { BASE, fetchJSON } from "./client";

/** Content-free Sign in with ChatGPT status. Mirrors `SessionStatus.to_dict()`
 *  in `src/whisperstream/openai_chatgpt_session.py`. Tokens never reach the UI. */
export type ChatGptSessionState = "signed_out" | "pending" | "signed_in" | "expired" | "failed";
export type ChatGptProblem = "" | "usage_limit" | "not_eligible";

export interface ChatGptSessionStatus {
  state: ChatGptSessionState;
  /** Why a flow ended: denied, timeout, failed, or empty. */
  reason: string;
  email: string;
  plan: string;
  problem: ChatGptProblem;
  /** Present only while a sign-in is pending. */
  authorize_url?: string;
  /** Present on the GET route: Lockdown blocks every action. */
  locked?: boolean;
}

export const SIGNED_OUT: ChatGptSessionStatus = {
  state: "signed_out", reason: "", email: "", plan: "", problem: "",
};

/** OpenAI's page for a person's plan usage and app limits. */
export const CHATGPT_USAGE_URL = "https://chatgpt.com/settings/usage";

export class ChatGptSignInError extends Error {
  constructor(public readonly errorCode: string) {
    super(errorCode);
  }
}

async function post(path: string): Promise<ChatGptSessionStatus> {
  const res = await fetch(`${BASE}${path}`, { method: "POST" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ChatGptSignInError(String(data?.error_code ?? res.status));
  return data as ChatGptSessionStatus;
}

export function getChatGptSession(): Promise<ChatGptSessionStatus> {
  return fetchJSON(`${BASE}/api/enhancement/openai/sign-in`);
}

/** Starts (or continues) a sign-in and returns the page to open. */
export async function startChatGptSignIn(): Promise<ChatGptSessionStatus & { authorize_url: string }> {
  return post("/api/enhancement/openai/sign-in") as Promise<ChatGptSessionStatus & { authorize_url: string }>;
}

export function cancelChatGptSignIn(): Promise<ChatGptSessionStatus> {
  return post("/api/enhancement/openai/sign-in/cancel");
}

export function signOutOfChatGpt(): Promise<ChatGptSessionStatus> {
  return post("/api/enhancement/openai/sign-out");
}

export interface ChatGptModel { id: string; label: string }

/** The models the signed-in account lists; empty means use the catalog. */
export async function getChatGptModels(): Promise<ChatGptModel[]> {
  const res = await fetch(`${BASE}/api/enhancement/openai/models`);
  if (!res.ok) return [];
  const data = await res.json().catch(() => ({}));
  return Array.isArray(data?.models) ? data.models : [];
}
