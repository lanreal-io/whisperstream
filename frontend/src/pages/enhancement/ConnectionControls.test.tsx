/**
 * ConnectionControls outside Enhancement: config-shaped value in, patches out,
 * and notes mode's differences (one local row, notes recommendation, no key
 * removal, provider picks write a plain patch). Enhancement's own behavior is
 * covered by pages/__tests__/Enhancement.test.tsx.
 */
import { useState, type ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppConfig } from "../../lib/api/config";
import * as api_enhancement from "../../lib/api/enhancement";
import { ConnectionControls, NOTES_LOCAL_MODEL_ID, type ConnectionControlsMode } from "./ConnectionControls";

vi.mock("framer-motion", async () => {
  const React = await import("react");
  const cache = new Map<string, unknown>();
  return {
    useReducedMotion: () => true,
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

const GEMINI_ROWS = [
  { id: "gemini-3.5-flash", label: "Gemini 3.5 Flash", recommended: true },
  { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", notes_recommended: true },
];

beforeEach(() => {
  vi.spyOn(api_enhancement, "getEnhancementModels").mockImplementation(async (provider) => ({
    provider,
    bundled: provider === "gemini" ? GEMINI_ROWS : [],
  }) as api_enhancement.EnhancementModelsResponse);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

function Harness({ initial, mode, onPatch }: {
  initial: Partial<AppConfig>;
  mode?: ConnectionControlsMode;
  onPatch: (patch: Partial<AppConfig>) => void;
}) {
  const [config, setConfig] = useState({ enhancement_provider: "local", ...initial } as AppConfig);
  return (
    <ConnectionControls
      config={config}
      mode={mode}
      onConfigChange={(patch) => { onPatch(patch); setConfig((c) => ({ ...c, ...patch })); }}
    />
  );
}

describe("ConnectionControls in notes mode", () => {
  it("offers only the Customizable model under Local, with its caption", () => {
    render(<Harness mode="notes" initial={{ enhancement_provider: "local" }} onPatch={vi.fn()} />);
    const picker = screen.getByRole("button", { name: /Local model/ });
    expect(picker).toHaveTextContent("Customizable model (Gemma)");
    fireEvent.click(picker);
    const rows = within(screen.getByRole("listbox")).getAllByRole("option");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("Customizable model (Gemma)");
    expect(screen.getByText(/Meeting notes use the Customizable model/)).toBeInTheDocument();
    expect(NOTES_LOCAL_MODEL_ID).toBe("gemma4-e2b-instruct");
  });

  it("marks the catalog's notes model as Recommended", async () => {
    render(<Harness mode="notes" initial={{ enhancement_provider: "gemini", enhancement_gemini_model: "gemini-4-hydrogen" }} onPatch={vi.fn()} />);
    await waitFor(() => expect(screen.getByText("Gemini 4 Hydrogen")).toBeInTheDocument());
    expect(screen.getByText("Recommended")).toBeInTheDocument();
  });

  it("says meeting transcripts, not dictation, go to the provider", async () => {
    render(<Harness mode="notes" initial={{ enhancement_provider: "gemini" }} onPatch={vi.fn()} />);
    await act(async () => {});
    const trigger = screen.getByRole("button", { name: /^Gemini\./ });
    expect(trigger).toHaveAccessibleName(expect.stringContaining("Meeting transcripts are sent to Google Gemini to draft notes."));
    expect(trigger.getAttribute("aria-label")).not.toMatch(/dictation/i);
  });

  it("hides Remove key so notes cannot clear Enhancement's key", async () => {
    render(<Harness mode="notes" initial={{ enhancement_provider: "gemini", enhancement_gemini_api_key: "AIzaKEY0000" }} onPatch={vi.fn()} />);
    await act(async () => {});
    expect(screen.queryByText("Remove key")).toBeNull();
  });

  it("writes a plain provider patch, with no consent or benchmark step", async () => {
    const onPatch = vi.fn();
    render(<Harness mode="notes" initial={{ enhancement_provider: "local" }} onPatch={onPatch} />);
    fireEvent.click(screen.getByRole("button", { name: /^Local\./ }));
    fireEvent.click(within(screen.getByRole("listbox", { name: "Enhancement provider" })).getByRole("option", { name: /^OpenAI\./ }));
    expect(onPatch).toHaveBeenCalledWith({ enhancement_provider: "openai" });
    await act(async () => {});
  });
});

describe("ConnectionControls patches", () => {
  it("keeps the dictation recommendation in enhancement mode", async () => {
    render(<Harness initial={{ enhancement_provider: "gemini", enhancement_gemini_model: "gemini-3.5-flash" }} onPatch={vi.fn()} />);
    await waitFor(() => expect(screen.getByText("Gemini 3.5 Flash")).toBeInTheDocument());
    expect(screen.getByText("Recommended")).toBeInTheDocument();
  });

  it("reports Ollama endpoint edits as an enhancement_* patch", () => {
    vi.useFakeTimers();
    const onPatch = vi.fn();
    render(<Harness mode="notes" initial={{ enhancement_provider: "ollama", enhancement_ollama_endpoint: "http://localhost:11434" }} onPatch={onPatch} />);
    fireEvent.change(screen.getByLabelText("Endpoint"), { target: { value: "https://ollama.example.com" } });
    act(() => { vi.advanceTimersByTime(1000); });
    expect(onPatch).toHaveBeenCalledWith({ enhancement_ollama_endpoint: "https://ollama.example.com" });
  });

  it("saves a typed API key into the provider's key slot", async () => {
    vi.useFakeTimers();
    const onPatch = vi.fn();
    render(<Harness mode="notes" initial={{ enhancement_provider: "openai" }} onPatch={onPatch} />);
    await act(async () => {});
    fireEvent.change(screen.getByPlaceholderText("Paste API key"), { target: { value: "sk-test" } });
    act(() => { vi.advanceTimersByTime(1000); });
    expect(onPatch).toHaveBeenCalledWith({ enhancement_openai_api_key: "sk-test" });
  });
});
