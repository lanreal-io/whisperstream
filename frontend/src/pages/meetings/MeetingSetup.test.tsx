import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as consent from "../../lib/api/consent";
import * as api from "../../lib/api/meetings";
import type { NotesModelInfo, NotesProfilesResponse } from "../../lib/api/meetings";
import { MeetingSetup, setupPreselection } from "./MeetingSetup";
import { NotesModelBanner } from "./NotesView";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return { ...original, getNotesProfiles: vi.fn(), recordNotesConsent: vi.fn() };
});
vi.mock("../../lib/api/consent", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/consent")>();
  return { ...original, getBYOKConsentContext: vi.fn(), recordBYOKConsent: vi.fn() };
});

const mocked = vi.mocked(api);
const mockedConsent = vi.mocked(consent);

const HYDROGEN = { provider: "gemini", model: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" };
const MINI = { kind: "local" as const, provider: "local", model: "stream-1-mini", local_model: "stream-1-mini", fine_tuned: true };
const GEMMA = { kind: "local" as const, provider: "local", model: "gemma4-e2b-instruct", local_model: "gemma4-e2b-instruct" };
const NOTES_LINES = ["Meeting notes privacy", "Google Gemini", "Model: gemini-4-hydrogen", "Make sure everyone in the meeting is comfortable with this."];

const INFO: NotesModelInfo = {
  provider: "",
  model: "",
  enhancement: { kind: "cloud", provider: "gemini", model: "gemini-3.5-flash-lite" },
  local_ready: true,
  lockdown: false,
  providers: [
    {
      id: "gemini",
      models: [
        { id: "gemini-3.5-flash-lite", label: "Gemini 3.5 Flash-Lite" },
        { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", notes_recommended: true },
      ],
    },
  ],
  recommended: HYDROGEN,
  suggestion: null,
};

const CONFIG = { meeting_keep_audio: true, meeting_audio_retention_days: 0 } as unknown as AppConfig;
const FINISHED = { meeting_keep_audio: true, meeting_audio_retention_days: 0, meeting_detection_mode: "ask", meeting_setup_done: true, meeting_consent_shown: true };
const HYDROGEN_PATCH = {
  meeting_notes_mode: "model",
  meeting_notes_provider: "gemini",
  meeting_notes_model: "gemini-4-hydrogen",
  meeting_notes_endpoint: "",
};

function context(has_consent: boolean): consent.BYOKConsentContext {
  const lines = ["Privacy notice", "Model: gemini-4-hydrogen"];
  return {
    provider: "gemini", endpoint: "https://example.test", model: "gemini-4-hydrogen", recipient_identity: "r", context_token: "t",
    has_consent, matches_config: false, dialog_body_text: lines.join("\n"), lines, links: [], legal_identity: {},
  };
}

function after(info: Partial<NotesModelInfo> = {}): NotesProfilesResponse {
  return { default_id: "meeting", profiles: [], notes_model: { ...INFO, ...info } };
}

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

const radio = (name: RegExp) => screen.getByRole("radio", { name });
const done = () => act(async () => fireEvent.click(screen.getByRole("button", { name: "Done" })));

beforeEach(() => {
  mocked.getNotesProfiles.mockResolvedValue(after());
  mocked.recordNotesConsent.mockResolvedValue(undefined);
  mockedConsent.getBYOKConsentContext.mockResolvedValue(context(true));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("setupPreselection", () => {
  it("keeps a stored choice, else picks a connected notes model, else follows Enhancement when it can draft", () => {
    expect(setupPreselection(CONFIG, INFO)).toBe("model");
    expect(setupPreselection({ ...CONFIG, meeting_notes_mode: "off" } as AppConfig, INFO)).toBe("off");
    expect(setupPreselection(CONFIG, { ...INFO, providers: [] })).toBe("enhancement");
    expect(setupPreselection(CONFIG, { ...INFO, providers: [], enhancement: MINI })).toBeNull();
    expect(setupPreselection(CONFIG, { ...INFO, lockdown: true })).toBe("model");
    expect(setupPreselection(CONFIG, null)).toBeNull();
  });
});

describe("MeetingSetup", () => {
  it("preselects the recommended model when its provider is connected", () => {
    renderSetup();
    expect(radio(/Gemini 4 Hydrogen/).getAttribute("aria-checked")).toBe("true");
    expect(radio(/Same as Enhancement/).textContent).toContain("Uses Gemini 3.5 Flash-Lite now.");
    expect(radio(/Don't draft notes/)).toBeTruthy();
  });

  it("disables Same as Enhancement on Stream-1 Mini and preselects nothing without a key", () => {
    renderSetup({ providers: [], enhancement: MINI });
    expect(radio(/Same as Enhancement/).getAttribute("aria-disabled")).toBe("true");
    expect(radio(/Same as Enhancement/).textContent).toContain("Stream-1 Mini can't draft notes.");
    expect(radio(/Gemini 4 Hydrogen/).textContent).toContain("Add a Gemini API key to use it.");
    for (const id of ["notes-option-model", "notes-option-enhancement", "notes-option-off"]) {
      expect(within(screen.getByTestId(id)).getByRole("radio").getAttribute("aria-checked")).toBe("false");
    }
  });

  it("marks Same as Enhancement on Gemma with the warning icon", () => {
    renderSetup({ enhancement: GEMMA });
    const same = screen.getByTestId("notes-option-enhancement");
    expect(within(same).getByTestId("gemma-warning-icon")).toBeTruthy();
    expect(within(screen.getByTestId("notes-option-model")).queryByTestId("gemma-warning-icon")).toBeNull();
  });

  it("saves the notes model and the finished flags on Done", async () => {
    const { onCommitConfig } = renderSetup();
    fireEvent.click(screen.getByRole("radio", { name: "Delete after processing" }));
    await done();
    expect(mockedConsent.getBYOKConsentContext).toHaveBeenCalledWith(expect.objectContaining({ provider: "gemini", source: "notes" }));
    expect(onCommitConfig).toHaveBeenNthCalledWith(1, HYDROGEN_PATCH);
    expect(onCommitConfig).toHaveBeenNthCalledWith(2, { ...FINISHED, meeting_keep_audio: false });
  });

  it("asks the meeting-notes notice on Done, and Not now finishes without recording consent", async () => {
    mocked.getNotesProfiles.mockResolvedValue(after({ meeting_consent: { provider: "gemini", model: "gemini-4-hydrogen", lines: NOTES_LINES } }));
    const { onCommitConfig } = renderSetup();
    await done();
    const notice = await screen.findByRole("dialog", { name: "Let Gemini draft your meeting notes?" });
    // Both answers carry the same weight.
    expect(within(notice).getByRole("button", { name: "Allow" }).className).toContain("flex-1");
    expect(within(notice).getByRole("button", { name: "Not now" }).className).toContain("flex-1");
    expect(onCommitConfig).toHaveBeenCalledTimes(1);
    await act(async () => fireEvent.click(within(notice).getByRole("button", { name: "Not now" })));
    await waitFor(() => expect(onCommitConfig).toHaveBeenLastCalledWith(FINISHED));
    expect(onCommitConfig).toHaveBeenCalledWith(HYDROGEN_PATCH);
    expect(mocked.recordNotesConsent).not.toHaveBeenCalled();
  });

  it("records the meeting-notes consent on Allow and finishes", async () => {
    mocked.getNotesProfiles.mockResolvedValue(after({ meeting_consent: { provider: "gemini", model: "gemini-4-hydrogen", lines: NOTES_LINES } }));
    const { onCommitConfig } = renderSetup();
    await done();
    const notice = await screen.findByRole("dialog", { name: "Let Gemini draft your meeting notes?" });
    await act(async () => fireEvent.click(within(notice).getByRole("button", { name: "Allow" })));
    expect(mocked.recordNotesConsent).toHaveBeenCalledWith("gemini", "gemini-4-hydrogen");
    await waitFor(() => expect(onCommitConfig).toHaveBeenLastCalledWith(FINISHED));
  });

  it("saves nothing and stays open when the connection permission is cancelled", async () => {
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context(false));
    const { onCommitConfig } = renderSetup();
    await done();
    const allow = await screen.findByRole("button", { name: "Allow connection" });
    fireEvent.click(within(allow.closest('[role="dialog"]') as HTMLElement).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Allow connection" })).toBeNull());
    expect(onCommitConfig).not.toHaveBeenCalled();
    expect(screen.getByText("Set up meetings")).toBeTruthy();
    // No meeting-notes notice without the connection permission.
    expect(mocked.getNotesProfiles).not.toHaveBeenCalled();
  });

  it("saves Don't draft notes without any notice", async () => {
    const { onCommitConfig } = renderSetup();
    fireEvent.click(radio(/Don't draft notes/));
    await done();
    expect(onCommitConfig).toHaveBeenNthCalledWith(1, { meeting_notes_mode: "off" });
    expect(onCommitConfig).toHaveBeenNthCalledWith(2, FINISHED);
    expect(mockedConsent.getBYOKConsentContext).not.toHaveBeenCalled();
    expect(mocked.getNotesProfiles).not.toHaveBeenCalled();
  });

  it("asks what happens when a meeting starts first, with Ask first selected", () => {
    renderSetup();
    const group = screen.getByRole("radiogroup", { name: "When a meeting starts" });
    const groups = screen.getAllByRole("radiogroup");
    expect(groups.indexOf(group)).toBe(0);
    expect(radio(/^Ask first$/).getAttribute("aria-checked")).toBe("true");
    expect(screen.queryByText("Recording starts as soon as a call begins.")).toBeNull();
  });

  it("saves Record automatically on Done without a separate confirmation", async () => {
    const { onCommitConfig } = renderSetup();
    fireEvent.click(radio(/Don't draft notes/));
    fireEvent.click(radio(/^Record automatically$/));
    expect(screen.getByText("Recording starts as soon as a call begins.")).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    await done();
    expect(onCommitConfig).toHaveBeenLastCalledWith({ ...FINISHED, meeting_detection_mode: "auto" });
  });

  it("saves Do nothing on Done and says how to start meetings", async () => {
    const { onCommitConfig } = renderSetup();
    fireEvent.click(radio(/Don't draft notes/));
    fireEvent.click(radio(/^Do nothing$/));
    expect(screen.getByText("Start meetings yourself from the tray or your meeting shortcut.")).toBeTruthy();
    await done();
    expect(onCommitConfig).toHaveBeenLastCalledWith({ ...FINISHED, meeting_detection_mode: "off" });
  });

  it("writes only the finished flags on Skip", async () => {
    const { onCommitConfig } = renderSetup();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Skip" })));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_setup_done: true, meeting_consent_shown: true });
  });

  it("under Lockdown offers only the device model, with the warning, and Don't draft notes", () => {
    renderSetup({ lockdown: true, recommended: null, providers: [], enhancement: GEMMA });
    expect(screen.queryByText("Gemini 4 Hydrogen")).toBeNull();
    expect(screen.queryByRole("radio", { name: /Same as Enhancement/ })).toBeNull();
    expect(screen.getByText("Lockdown keeps notes on this device.")).toBeTruthy();
    expect(screen.getByTestId("gemma-warning-icon")).toBeTruthy();
    expect(radio(/Don't draft notes/)).toBeTruthy();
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
