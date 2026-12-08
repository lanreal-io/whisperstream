import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as enhancement from "../../lib/api/enhancement";
import type { NotesModelInfo } from "../../lib/api/meetings";
import * as signIn from "../../lib/api/openaiSignIn";
import { NotesModelDialog } from "./NotesModelDialog";

vi.mock("../../lib/api/openaiSignIn", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/openaiSignIn")>();
  return { ...original, getChatGptSession: vi.fn(), getChatGptModels: vi.fn(), startChatGptSignIn: vi.fn() };
});
vi.mock("../../lib/api/enhancement", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/enhancement")>();
  return { ...original, getEnhancementModels: vi.fn() };
});

const mockedSignIn = vi.mocked(signIn);
const mockedEnhancement = vi.mocked(enhancement);

const INFO: NotesModelInfo = {
  provider: "openai",
  model: "gpt-6-luna",
  enhancement: { kind: "cloud", provider: "openai", model: "gpt-6-luna" },
  local_ready: true,
  lockdown: false,
  providers: [{ id: "openai", models: [{ id: "gpt-6-luna", label: "GPT-6 Luna" }] }],
  recommended: null,
  suggestion: null,
} as unknown as NotesModelInfo;

const SIGNED_IN: signIn.ChatGptSessionStatus = {
  state: "signed_in", reason: null, email: "person@example.test", plan: "plus", problem: null,
} as unknown as signIn.ChatGptSessionStatus;

function renderDialog(config: Partial<AppConfig>) {
  const onSave = vi.fn().mockResolvedValue(undefined);
  render(
    <NotesModelDialog
      config={{ enhancement_provider: "openai", ...config } as AppConfig}
      info={INFO}
      initial={{ provider: "openai", model: "gpt-6-luna" }}
      connectionConsent={async () => true}
      onCancel={vi.fn()}
      onSave={onSave}
    />,
  );
  return { onSave };
}

beforeEach(() => {
  mockedSignIn.getChatGptModels.mockResolvedValue({ models: [{ id: "gpt-6-luna", label: "GPT-6 Luna" }], source: "account" } as never);
  mockedEnhancement.getEnhancementModels.mockResolvedValue({ provider: "openai", bundled: [{ id: "gpt-6-luna", label: "GPT-6 Luna" }] } as never);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Change notes model with a ChatGPT plan", () => {
  it("shares the signed-in session and saves without a key", async () => {
    mockedSignIn.getChatGptSession.mockResolvedValue(SIGNED_IN);
    const { onSave } = renderDialog({ enhancement_openai_auth: "chatgpt" });
    expect(await screen.findByText("Using ChatGPT plan")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    const use = screen.getByRole("button", { name: "Use for notes" });
    await waitFor(() => expect((use as HTMLButtonElement).disabled).toBe(false));
    await act(async () => fireEvent.click(use));
    expect(onSave).toHaveBeenCalledWith({ provider: "openai", model: "gpt-6-luna" }, {});
  });

  it("offers sign-in with the shared caption and blocks saving while signed out", async () => {
    mockedSignIn.getChatGptSession.mockResolvedValue(signIn.SIGNED_OUT);
    renderDialog({ enhancement_openai_auth: "chatgpt" });
    expect(await screen.findByText("Uses your Plus or Pro plan. Enhancement can use this sign-in too.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Use for notes" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
