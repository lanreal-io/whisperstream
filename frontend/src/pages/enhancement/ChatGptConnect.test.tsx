/**
 * Sign in with ChatGPT inside the OpenAI connection: the Connect with track,
 * sign-in start/waiting/failed, the signed-in account row, the usage line,
 * the problem alerts and sign out.
 */
import { useState, type ReactNode } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppConfig } from "../../lib/api/config";
import * as api_enhancement from "../../lib/api/enhancement";
import * as api_signin from "../../lib/api/openaiSignIn";
import type { ChatGptSessionStatus } from "../../lib/api/openaiSignIn";
import { ConnectionControls } from "./ConnectionControls";
import type { ChatGptSession } from "./useChatGptSession";
import { DataLeavesDialog } from "../../components/DataLeavesDialog";

vi.mock("framer-motion", async () => {
  const React = await import("react");
  const cache = new Map<string, unknown>();
  return {
    useReducedMotion: () => true,
    MotionConfig: ({ children }: { children: ReactNode }) => <>{children}</>,
    AnimatePresence: ({ children }: { children: ReactNode }) => <>{children}</>,
    motion: new Proxy({}, { get: (_target, tag: string) => {
      if (!cache.has(tag)) cache.set(tag, React.forwardRef<HTMLElement, Record<string, unknown>>(({ children, ...props }, ref) => {
        for (const key of ["animate", "exit", "initial", "transition", "layout", "whileHover", "whileTap"]) delete props[key];
        return React.createElement(tag, { ...props, ref }, children as ReactNode);
      }));
      return cache.get(tag);
    } }),
  };
});

const OPENAI_ROWS = [{ id: "gpt-6-luna", label: "GPT-6 Luna", recommended: true }];

beforeEach(() => {
  vi.spyOn(api_enhancement, "getEnhancementModels").mockImplementation(async (provider) => ({
    provider, bundled: provider === "openai" ? OPENAI_ROWS : [],
  }) as api_enhancement.EnhancementModelsResponse);
  vi.spyOn(api_signin, "getChatGptModels").mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function session(status: Partial<ChatGptSessionStatus>): ChatGptSession {
  return {
    status: { ...api_signin.SIGNED_OUT, ...status },
    busy: false,
    signIn: vi.fn(async () => {}),
    reopen: vi.fn(async () => {}),
    cancel: vi.fn(async () => {}),
    signOut: vi.fn(async () => {}),
  };
}

function Harness({ initial, chatgpt, onPatch = () => {}, onRequestSignOut }: {
  initial: Partial<AppConfig>;
  chatgpt: ChatGptSession;
  onPatch?: (patch: Partial<AppConfig>) => void;
  onRequestSignOut?: () => void;
}) {
  const [config, setConfig] = useState({
    enhancement_provider: "openai", enhancement_openai_model: "gpt-6-luna", ...initial,
  } as AppConfig);
  return (
    <ConnectionControls
      config={config}
      chatgpt={chatgpt}
      onRequestSignOut={onRequestSignOut}
      onConfigChange={(patch) => { onPatch(patch); setConfig((c) => ({ ...c, ...patch })); }}
    />
  );
}

describe("Sign in with ChatGPT connection", () => {
  it("switches between ChatGPT plan and API key", () => {
    const onPatch = vi.fn();
    render(<Harness initial={{ enhancement_openai_auth: "api_key" }} chatgpt={session({})} onPatch={onPatch} />);
    expect(screen.getByText("API key", { selector: "div" })).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "ChatGPT plan" }));
    expect(onPatch).toHaveBeenCalledWith({ enhancement_openai_auth: "chatgpt" });
    expect(screen.getByRole("button", { name: /Continue with ChatGPT/ })).toBeTruthy();
    expect(screen.getByText("Sign in to see your models")).toBeTruthy();
  });

  it("starts sign-in from the OpenAI-styled button", () => {
    const chatgpt = session({});
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }} chatgpt={chatgpt} />);
    const button = screen.getByRole("button", { name: /Continue with ChatGPT/ });
    expect(button.hasAttribute("data-oai-siwc-button")).toBe(true);
    expect(screen.getByText("Use your ChatGPT Plus or Pro plan. No API key needed.")).toBeTruthy();
    fireEvent.click(button);
    expect(chatgpt.signIn).toHaveBeenCalled();
  });

  it("shows the waiting state with reopen and cancel", () => {
    const chatgpt = session({ state: "pending", authorize_url: "https://auth.openai.com/x" });
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }} chatgpt={chatgpt} />);
    expect((screen.getByRole("button", { name: /Waiting for your browser/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Open sign-in page again" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(chatgpt.reopen).toHaveBeenCalled();
    expect(chatgpt.cancel).toHaveBeenCalled();
  });

  it("explains a sign-in that didn't finish", () => {
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }} chatgpt={session({ state: "failed", reason: "denied" })} />);
    expect(screen.getByRole("alert").textContent).toBe("Sign-in didn't finish. Try again, or connect with an API key.");
  });

  it("collapses the signed-in session into one plan line", async () => {
    const onRequestSignOut = vi.fn();
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }}
      chatgpt={session({ state: "signed_in", email: "sam@example.com" })} onRequestSignOut={onRequestSignOut} />);
    expect(screen.queryByText("sam@example.com")).toBeNull();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByText("ChatGPT account")).toBeNull();
    expect(screen.queryByText("Sign in to see your models")).toBeNull();
    expect(screen.getByText("Using ChatGPT plan")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Manage usage" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(onRequestSignOut).toHaveBeenCalled();
    await waitFor(() => expect(api_signin.getChatGptModels).toHaveBeenCalled());
  });

  it("moves a model the plan doesn't offer to the plan's pick on connect", async () => {
    vi.mocked(api_enhancement.getEnhancementModels).mockImplementation(async (provider) => ({
      provider,
      bundled: provider === "openai" ? [
        { id: "gpt-5.6-luna", label: "GPT-5.6 Luna", recommended: true },
        { id: "gpt-6-luna", label: "GPT-6 Luna", plan_recommended: true },
      ] : [],
    }) as api_enhancement.EnhancementModelsResponse);
    vi.mocked(api_signin.getChatGptModels).mockResolvedValue([
      { id: "gpt-5.6-luna", label: "GPT-5.6 Luna" }, { id: "gpt-6-luna", label: "GPT-6 Luna" },
    ]);
    const onPatch = vi.fn();
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt", enhancement_openai_model: "gpt-4o-mini" }}
      chatgpt={session({ state: "signed_in", email: "sam@example.com" })} onPatch={onPatch} />);
    await waitFor(() => expect(onPatch).toHaveBeenCalledWith({ enhancement_openai_model: "gpt-6-luna" }));
  });

  it("keeps a model the plan offers", async () => {
    vi.mocked(api_signin.getChatGptModels).mockResolvedValue([{ id: "gpt-6-luna", label: "GPT-6 Luna" }]);
    const onPatch = vi.fn();
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }}
      chatgpt={session({ state: "signed_in", email: "sam@example.com" })} onPatch={onPatch} />);
    await waitFor(() => expect(api_signin.getChatGptModels).toHaveBeenCalled());
    expect(onPatch).not.toHaveBeenCalled();
  });

  it("shows the usage limit alert with one Manage usage action", () => {
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }}
      chatgpt={session({ state: "signed_in", email: "sam@example.com", problem: "usage_limit" })} />);
    expect(screen.getByText("Usage limit reached")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Manage usage" })).toHaveLength(1);
  });

  it("offers an API key when the plan is not supported", () => {
    const onPatch = vi.fn();
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }} onPatch={onPatch}
      chatgpt={session({ state: "signed_in", email: "sam@example.com", problem: "not_eligible" })} />);
    expect(screen.getByText("This ChatGPT plan can't be used here")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use an API key" }));
    expect(onPatch).toHaveBeenCalledWith({ enhancement_openai_auth: "api_key" });
  });

  it("asks to sign in again when the session expired", () => {
    const chatgpt = session({ state: "expired", email: "sam@example.com" });
    render(<Harness initial={{ enhancement_openai_auth: "chatgpt" }} chatgpt={chatgpt} />);
    expect(screen.getByText("Sign in again")).toBeTruthy();
    expect(screen.getByRole("radiogroup")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Continue with ChatGPT/ }));
    expect(chatgpt.signIn).toHaveBeenCalled();
  });

  it("leaves other providers without the track", () => {
    render(<Harness initial={{ enhancement_provider: "gemini" }} chatgpt={session({})} />);
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("adds the plan bullet to the data dialog for the ChatGPT plan only", () => {
    const { rerender } = render(
      <DataLeavesDialog open provider="openai" chatgptPlan onContinue={() => {}} onCancel={() => {}} />,
    );
    expect(screen.getByText("Requests count toward your ChatGPT plan's usage.")).toBeTruthy();
    rerender(<DataLeavesDialog open provider="openai" onContinue={() => {}} onCancel={() => {}} />);
    expect(screen.queryByText("Requests count toward your ChatGPT plan's usage.")).toBeNull();
  });
});
