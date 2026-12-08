import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import type { NotesModelInfo } from "../../lib/api/meetings";
import { MeetingSetup, notesUseGemma } from "./MeetingSetup";
import { NotesModelBanner } from "./NotesView";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return { ...original, getNotesProfiles: vi.fn() };
});

const HYDROGEN = { provider: "gemini", model: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" };

const INFO: NotesModelInfo = {
  provider: "",
  model: "",
  enhancement: { kind: "cloud", provider: "gemini", model: "gemini-3.5-flash-lite" },
  local_ready: true,
  lockdown: false,
  providers: [{ id: "gemini", models: [{ id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", notes_recommended: true }] }],
  recommended: HYDROGEN,
  suggestion: null,
};

const CONFIG = { meeting_keep_audio: true, meeting_audio_retention_days: 0 } as unknown as AppConfig;

function renderSetup(info: Partial<NotesModelInfo> = {}, config: Partial<AppConfig> = {}) {
  const onCommitConfig = vi.fn().mockResolvedValue(undefined);
  render(
    <MeetingSetup
      config={{ ...CONFIG, ...config } as AppConfig}
      onCommitConfig={onCommitConfig}
      subscribe={() => () => {}}
      initialInfo={{ ...INFO, ...info }}
      initialGemma="ready"
    />,
  );
  return { onCommitConfig };
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("notesUseGemma", () => {
  it("is true for Lockdown, the Customizable model, and Same as Enhancement on a local model", () => {
    expect(notesUseGemma({ ...INFO, lockdown: true }, { provider: "gemini", model: "x" })).toBe(true);
    expect(notesUseGemma(INFO, { provider: "local", model: "" })).toBe(true);
    expect(notesUseGemma({ ...INFO, enhancement: { kind: "local", provider: "local", model: "gemma" } }, { provider: "", model: "" })).toBe(true);
    expect(notesUseGemma(INFO, { provider: "", model: "" })).toBe(false);
    expect(notesUseGemma({ ...INFO, enhancement: { kind: "cloud", provider: "ollama", model: "llama" } }, { provider: "", model: "" })).toBe(false);
  });
});

describe("MeetingSetup", () => {
  it("preselects the recommended model when its provider is connected", () => {
    renderSetup();
    expect(screen.getByRole("radio", { name: /Gemini 4 Hydrogen/ }).getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByText(/isn't reliable for meeting notes yet/)).toBeNull();
  });

  it("keeps the current setting selected when the recommended provider has no key", () => {
    renderSetup({ providers: [] });
    expect(screen.getByRole("radio", { name: /Same as Enhancement/ }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText("Add a Gemini API key to use it.")).toBeTruthy();
  });

  it("warns when Gemma is chosen and saves the choices on Done", async () => {
    const { onCommitConfig } = renderSetup();
    fireEvent.click(screen.getByRole("radio", { name: /Customizable model \(Gemma\)/ }));
    expect(screen.getByText(/isn't reliable for meeting notes yet/)).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: "Delete after processing" }));
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Done" })));
    expect(onCommitConfig).toHaveBeenCalledWith({
      meeting_notes_provider: "local",
      meeting_notes_model: "",
      meeting_keep_audio: false,
      meeting_audio_retention_days: 0,
      meeting_setup_done: true,
      meeting_consent_shown: true,
    });
  });

  it("writes only the finished flags on Skip", async () => {
    const { onCommitConfig } = renderSetup();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Skip" })));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_setup_done: true, meeting_consent_shown: true });
  });

  it("under Lockdown offers only the device model with the warning", () => {
    renderSetup({ lockdown: true, recommended: null, providers: [] });
    expect(screen.queryByText("Gemini 4 Hydrogen")).toBeNull();
    expect(screen.getByText("Lockdown keeps notes on this device.")).toBeTruthy();
    expect(screen.getByText(/isn't reliable for meeting notes yet/)).toBeTruthy();
  });
});

describe("NotesModelBanner", () => {
  it("warns about Gemma-drafted notes with the recommended model on offer", () => {
    const onUse = vi.fn();
    const onDismiss = vi.fn();
    render(<NotesModelBanner content={{ kind: "gemma", label: "Gemini 4 Hydrogen" }} onUse={onUse} onDismiss={onDismiss} />);
    expect(screen.getByText("Check these notes against the transcript.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use Gemini 4 Hydrogen" }));
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(onUse).toHaveBeenCalledOnce();
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("offers no model when there is none to offer (Lockdown)", () => {
    render(<NotesModelBanner content={{ kind: "gemma" }} onUse={vi.fn()} onDismiss={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /Use/ })).toBeNull();
  });
});
