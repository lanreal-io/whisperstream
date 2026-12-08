import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as consent from "../../lib/api/consent";
import * as enhancement from "../../lib/api/enhancement";
import * as api from "../../lib/api/meetings";
import type { MeetingRecord, NotesModelInfo, NotesProfilesResponse } from "../../lib/api/meetings";
import { MeetingDetail } from "./MeetingDetail";
import { MeetingSettings } from "./MeetingSettings";
import { draftBlockedTip } from "./NotesView";
import { NOTES_CONSENT_COPY } from "./MeetingDialogs";
import { describeSame, describeTarget, notesMode, notesTarget, notesTargetPatch } from "./notesModel";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return {
    ...original,
    getNotesProfiles: vi.fn(),
    recordNotesConsent: vi.fn(),
    patchMeeting: vi.fn(),
    speakerSuggestions: vi.fn(),
    computerAudioPermissionAction: vi.fn(),
    draftNotes: vi.fn(),
  };
});
vi.mock("../../lib/api/consent", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/consent")>();
  return { ...original, getBYOKConsentContext: vi.fn(), recordBYOKConsent: vi.fn() };
});
vi.mock("../../lib/api/enhancement", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/enhancement")>();
  return { ...original, getEnhancementModels: vi.fn() };
});

const mocked = vi.mocked(api);
const mockedConsent = vi.mocked(consent);
const mockedEnhancement = vi.mocked(enhancement);

const HYDROGEN = { provider: "gemini", model: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" };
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
        { id: "gemini-3.8-flash", label: "Gemini 3.8 Flash" },
        { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", notes_recommended: true },
      ],
    },
    { id: "openai", models: [{ id: "gpt-5.6-luna", label: "GPT-5.6 Luna" }] },
  ],
  recommended: HYDROGEN,
  suggestion: null,
};

function profiles(info: Partial<NotesModelInfo> = {}): NotesProfilesResponse {
  return {
    default_id: "meeting",
    profiles: [
      { id: "meeting", name: "Meeting notes", kind: "cloud", provider: "gemini", model: "gemini-3.5-flash-lite", usable: true, source: "enhancement" },
    ],
    notes_model: { ...INFO, ...info },
  };
}

function context(provider: string, model: string, has_consent: boolean): consent.BYOKConsentContext {
  const lines = ["Privacy notice", `Model: ${model}`];
  return {
    provider, endpoint: "https://example.test", model, recipient_identity: "r", context_token: "t",
    has_consent, matches_config: false, dialog_body_text: lines.join("\n"), lines, links: [], legal_identity: {},
  };
}

const MINI = { kind: "local" as const, provider: "local", model: "stream-1-mini", local_model: "stream-1-mini", fine_tuned: true };
const GEMMA = { kind: "local" as const, provider: "local", model: "gemma4-e2b-instruct", local_model: "gemma4-e2b-instruct" };

const SETTINGS_CONFIG = {
  push_to_talk_shortcut: "right shift",
  toggle_shortcut: "ctrl+space",
  paste_last_shortcut: "",
  paste_last_original_shortcut: "",
  profile_hotkeys: {},
  transcript_retention_days: 7,
  meeting_shortcut: "",
  meeting_auto_draft_notes: true,
  profiles: [{ id: "meeting", name: "Meeting notes", prompt: "" }],
  power_mode_map: {},
  site_map: {},
} as unknown as AppConfig;

function renderSettings(config: Partial<AppConfig> = {}) {
  const onConfigChange = vi.fn();
  const onCommitConfig = vi.fn().mockResolvedValue(undefined);
  render(
    <MeetingSettings
      config={{ ...SETTINGS_CONFIG, ...config }}
      onConfigChange={onConfigChange}
      onCommitConfig={onCommitConfig}
      onBack={vi.fn()}
      onNavigate={vi.fn()}
      send={() => true}
      subscribe={() => () => {}}
      connected
      computerAudioAvailable
    />,
  );
  return { onConfigChange, onCommitConfig };
}

const option = (name: RegExp) => screen.findByRole("radio", { name });

beforeEach(() => {
  mocked.getNotesProfiles.mockResolvedValue(profiles());
  mocked.speakerSuggestions.mockResolvedValue([]);
  mocked.recordNotesConsent.mockResolvedValue(undefined);
  mockedEnhancement.getEnhancementModels.mockImplementation(async (provider) => ({
    provider,
    bundled: provider === "gemini" ? INFO.providers[0].models : provider === "local" ? [{ id: "gemma4-e2b-instruct", label: "Customizable model" }] : [],
  }));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("notes model helpers", () => {
  it("maps a target onto the notes fields only", () => {
    expect(notesTargetPatch({ provider: "gemini", model: "gemini-4-hydrogen" })).toEqual({
      meeting_notes_mode: "model",
      meeting_notes_provider: "gemini",
      meeting_notes_model: "gemini-4-hydrogen",
      meeting_notes_endpoint: "",
    });
    expect(notesTargetPatch({ provider: "local", model: "gemma" })).toEqual({
      meeting_notes_mode: "model",
      meeting_notes_provider: "local",
      meeting_notes_model: "",
      meeting_notes_endpoint: "",
    });
    expect(notesTargetPatch({ provider: "ollama", model: "llama3.2", endpoint: "http://box:11434" }, null)).toEqual({
      meeting_notes_provider: "ollama",
      meeting_notes_model: "llama3.2",
      meeting_notes_endpoint: "http://box:11434",
    });
    // A cloud provider never keeps an endpoint.
    expect(notesTargetPatch({ provider: "openai", model: "gpt-5.6-luna", endpoint: "x" }).meeting_notes_endpoint).toBe("");
  });

  it("reads the mode and option 1's model", () => {
    const config = {} as AppConfig;
    expect(notesMode(config, null)).toBe("enhancement");
    expect(notesMode(config, { ...INFO, mode: "off" })).toBe("off");
    expect(notesMode({ meeting_notes_mode: "model" } as AppConfig, { ...INFO, mode: "off" })).toBe("model");
    expect(notesTarget(config, INFO)).toEqual({ provider: "gemini", model: "gemini-4-hydrogen" });
    expect(notesTarget({ meeting_notes_provider: "local", meeting_notes_model: "x" } as AppConfig, INFO)).toEqual({
      provider: "local",
      model: "",
      endpoint: "",
    });
  });

  it("describes Same as Enhancement for each Enhancement model", () => {
    expect(describeSame(INFO)).toMatchObject({ note: "Uses Gemini 3.5 Flash-Lite now.", where: "Cloud" });
    expect(describeSame({ ...INFO, enhancement: GEMMA })).toMatchObject({
      note: "Uses Customizable model (Gemma) now.",
      gemma: true,
    });
    expect(describeSame({ ...INFO, enhancement: MINI })).toMatchObject({ note: "Stream-1 Mini can't draft notes.", disabled: true });
    expect(describeSame({ ...INFO, enhancement: { kind: "cloud", provider: "ollama", model: "llama3.2" } }).note).toBe(
      "Uses llama3.2 (Ollama) now.",
    );
  });

  it("asks for a key when option 1's provider has none", () => {
    const view = describeTarget({} as AppConfig, { ...INFO, providers: [] }, { provider: "gemini", model: "gemini-4-hydrogen" });
    expect(view).toMatchObject({ name: "Gemini 4 Hydrogen", recommended: true, note: "Add a Gemini API key to use it." });
    expect(describeTarget({} as AppConfig, INFO, { provider: "local", model: "" })).toMatchObject({ gemma: true, note: "Runs on this device." });
  });
});

describe("Meeting settings notes model", () => {
  it("shows the three options with the stored choice selected", async () => {
    renderSettings({ meeting_notes_mode: "model", meeting_notes_provider: "gemini", meeting_notes_model: "gemini-4-hydrogen" });
    expect((await option(/Gemini 4 Hydrogen/)).getAttribute("aria-checked")).toBe("true");
    expect((await option(/Same as Enhancement/)).getAttribute("aria-checked")).toBe("false");
    expect(screen.getByRole("radio", { name: /Don't draft notes/ }).textContent).toContain(
      "Keeps the transcript and your own notes. Nothing is sent.",
    );
  });

  it("disables Same as Enhancement on Stream-1 and saves nothing when it is clicked", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ enhancement: MINI }));
    const { onCommitConfig } = renderSettings({ meeting_notes_mode: "model", meeting_notes_provider: "openai", meeting_notes_model: "gpt-5.6-luna" });
    const same = await option(/Same as Enhancement/);
    await waitFor(() => expect(same.getAttribute("aria-disabled")).toBe("true"));
    expect(same.textContent).toContain("Stream-1 Mini can't draft notes.");
    fireEvent.click(same);
    expect(onCommitConfig).not.toHaveBeenCalled();
  });

  it("marks Gemma with the warning icon", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ enhancement: GEMMA }));
    renderSettings();
    const same = await screen.findByTestId("notes-option-enhancement");
    const icon = await within(same).findByTestId("gemma-warning-icon");
    expect(icon.getAttribute("aria-label")).toBe("Gemma isn't reliable for meeting notes yet. Check its notes against the transcript.");
  });

  it("follows Enhancement without touching option 1's model", async () => {
    const { onCommitConfig } = renderSettings({ meeting_notes_mode: "model", meeting_notes_provider: "gemini", meeting_notes_model: "gemini-4-hydrogen" });
    await act(async () => fireEvent.click(await option(/Same as Enhancement/)));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_mode: "enhancement" });
    expect(mockedConsent.getBYOKConsentContext).not.toHaveBeenCalled();
  });

  it("turns drafting off and dims automatic drafting and the profile", async () => {
    const { onCommitConfig } = renderSettings();
    await act(async () => fireEvent.click(await option(/Don't draft notes/)));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_mode: "off" });
    // No meeting-notes notice for Don't draft notes.
    expect(screen.queryByRole("dialog")).toBeNull();

    cleanup();
    renderSettings({ meeting_notes_mode: "off" });
    expect(await screen.findByText("Off while notes drafting is off.")).toBeTruthy();
    const toggle = screen.getByRole("switch", { name: /Draft meeting notes automatically/ }) as HTMLButtonElement;
    expect(toggle.disabled).toBe(true);
    expect(toggle.getAttribute("aria-checked")).toBe("false");
  });

  it("keeps notes on the device in Lockdown", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ lockdown: true, recommended: null, providers: [], enhancement: GEMMA }));
    renderSettings({ meeting_notes_mode: "model", meeting_notes_provider: "local" });
    expect(await screen.findByText("Lockdown keeps notes on this device.")).toBeTruthy();
    expect(screen.queryByText("Gemini 4 Hydrogen")).toBeNull();
    expect(screen.queryByRole("radio", { name: /Same as Enhancement/ })).toBeNull();
    expect(screen.getByRole("radio", { name: /Don't draft notes/ })).toBeTruthy();
  });
});

describe("Change notes model", () => {
  async function openDialog(config: Partial<AppConfig> = {}) {
    const utils = renderSettings(config);
    // Change model waits for the notes info.
    const change = await screen.findByRole("button", { name: "Change model" });
    await waitFor(() => expect((change as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(change);
    const dialog = await screen.findByRole("dialog", { name: "Change notes model" });
    return { ...utils, dialog };
  }

  it("maps Local onto the notes fields and selects it", async () => {
    const { onCommitConfig, dialog } = await openDialog();
    fireEvent.click(within(dialog).getAllByRole("button", { expanded: false })[0]);
    fireEvent.click(await screen.findByRole("option", { name: /^Local\./ }));
    expect(await within(dialog).findByText(/Gemma isn't reliable for meeting notes yet\./)).toBeTruthy();
    await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "Use for notes" })));
    expect(onCommitConfig).toHaveBeenCalledWith({
      meeting_notes_mode: "model",
      meeting_notes_provider: "local",
      meeting_notes_model: "",
      meeting_notes_endpoint: "",
    });
    // Local sends nothing: no connection or meeting-notes notice.
    expect(mockedConsent.getBYOKConsentContext).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("asks for the connection permission before the key is saved, then the meeting-notes notice", async () => {
    mocked.getNotesProfiles.mockResolvedValueOnce(profiles({ providers: [] }));
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-4-hydrogen", false));
    mockedConsent.recordBYOKConsent.mockResolvedValue({} as consent.BYOKConsentRecord);
    const { onCommitConfig, dialog } = await openDialog();
    fireEvent.change(within(dialog).getByLabelText("API key"), { target: { value: "AIzaTestKey" } });
    mocked.getNotesProfiles.mockResolvedValue(profiles({ meeting_consent: { provider: "gemini", model: "gemini-4-hydrogen", lines: NOTES_LINES } }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Use for notes" }));

    const allow = await screen.findByRole("button", { name: "Allow connection" });
    expect(mockedConsent.getBYOKConsentContext).toHaveBeenCalledWith(
      expect.objectContaining({ provider: "gemini", model: "gemini-4-hydrogen", source: "notes" }),
    );
    // Nothing, the key included, is saved before the connection is allowed.
    expect(onCommitConfig).not.toHaveBeenCalled();
    await waitFor(() => expect((allow as HTMLButtonElement).disabled).toBe(false));
    await act(async () => fireEvent.click(allow));
    expect(mockedConsent.recordBYOKConsent).toHaveBeenCalledWith(expect.anything(), "notes");
    await waitFor(() =>
      expect(onCommitConfig).toHaveBeenCalledWith({
        enhancement_gemini_api_key: "AIzaTestKey",
        meeting_notes_mode: "model",
        meeting_notes_provider: "gemini",
        meeting_notes_model: "gemini-4-hydrogen",
        meeting_notes_endpoint: "",
      }),
    );

    const notice = await screen.findByRole("dialog", { name: NOTES_CONSENT_COPY.choice.title("Gemini") });
    expect(within(notice).getByText("Make sure everyone in the meeting is comfortable with this.")).toBeTruthy();
    await act(async () => fireEvent.click(within(notice).getByRole("button", { name: "Allow" })));
    expect(mocked.recordNotesConsent).toHaveBeenCalledWith("gemini", "gemini-4-hydrogen");
  });

  it("saves nothing when the connection permission is cancelled", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ providers: [] }));
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-4-hydrogen", false));
    const { onCommitConfig, dialog } = await openDialog();
    fireEvent.change(within(dialog).getByLabelText("API key"), { target: { value: "AIzaTestKey" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Use for notes" }));
    const allow = await screen.findByRole("button", { name: "Allow connection" });
    fireEvent.click(within(allow.closest('[role="dialog"]') as HTMLElement).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Allow connection" })).toBeNull());
    expect(onCommitConfig).not.toHaveBeenCalled();
    expect(mocked.recordNotesConsent).not.toHaveBeenCalled();
    // Back to the picker.
    expect(screen.getByRole("dialog", { name: "Change notes model" })).toBeTruthy();
  });

  it("keeps the model on Not now and records nothing", async () => {
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-4-hydrogen", true));
    const { onCommitConfig, dialog } = await openDialog({
      enhancement_gemini_api_key: "protected:v1",
    } as Partial<AppConfig>);
    mocked.getNotesProfiles.mockResolvedValue(profiles({ meeting_consent: { provider: "gemini", model: "gemini-4-hydrogen", lines: NOTES_LINES } }));
    await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "Use for notes" })));
    const notice = await screen.findByRole("dialog", { name: "Let Gemini draft your meeting notes?" });
    expect(onCommitConfig).toHaveBeenCalledWith(expect.objectContaining({ meeting_notes_mode: "model", meeting_notes_model: "gemini-4-hydrogen" }));
    fireEvent.click(within(notice).getByRole("button", { name: "Not now" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(mocked.recordNotesConsent).not.toHaveBeenCalled();
    expect(onCommitConfig).toHaveBeenCalledTimes(1);
  });

  it("never asks the meeting-notes notice under Lockdown", async () => {
    mocked.getNotesProfiles.mockResolvedValue(
      profiles({ lockdown: true, recommended: null, providers: [], enhancement: GEMMA, meeting_consent: { provider: "gemini", model: "x", lines: NOTES_LINES } }),
    );
    const { onCommitConfig } = renderSettings({ meeting_notes_mode: "off", meeting_notes_provider: "local" });
    await screen.findByText("Lockdown keeps notes on this device.");
    await act(async () => fireEvent.click(await option(/Customizable model/)));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_mode: "model" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

const DRAFTED: MeetingRecord = {
  id: "m1",
  title: "Sync",
  created_at: Date.now(),
  ended_at: Date.now(),
  duration_ms: 60_000,
  state: "ready",
  failure_reason: null,
  speakers: [{ id: "s1", name: "Priya", source: "computer", provisional: false }],
  turns: [{ speaker_id: "s1", start: 0, end: 4, words: [{ text: "Hello", start: 0, end: 1, channel: "computer" }] }],
  notes: "",
  sections: [
    { id: "summary", edited: false, items: [{ text: "Overview." }] },
    { id: "action_items", edited: false, items: [] },
  ],
  profile_id: "meeting",
  notes_status: "ready",
  has_audio: false,
  has_speech: true,
  merges: [],
} as unknown as MeetingRecord;

const SUGGESTION = { provider: "gemini", model: "gemini-3.8-flash", label: "Gemini 3.8 Flash" };
const FLASH_PATCH = {
  meeting_notes_mode: "model",
  meeting_notes_provider: "gemini",
  meeting_notes_model: "gemini-3.8-flash",
  meeting_notes_endpoint: "",
};

function renderDetail(config: Partial<AppConfig> = {}, record: Partial<MeetingRecord> = {}) {
  const onCommitConfig = vi.fn().mockResolvedValue(undefined);
  const onToast = vi.fn();
  render(
    <MeetingDetail
      record={{ ...DRAFTED, ...record }}
      state={null}
      config={{ meeting_notes_profile_id: "meeting", dismissed_offer_ids: [], ...config } as AppConfig}
      onCommitConfig={onCommitConfig}
      subscribe={() => () => {}}
      onBack={vi.fn()}
      onRefresh={vi.fn().mockResolvedValue(undefined)}
      onToast={onToast}
      onNavigate={vi.fn()}
      onOpenSettings={vi.fn()}
      onDeleted={vi.fn()}
    />,
  );
  return { onCommitConfig, onToast };
}

describe("Gemma notes warning", () => {
  const GEMMA_DRAFT = { drafted_with: { provider: "local", model: "gemma4-e2b-instruct" } };
  const REC = { provider: "gemini", model: "gemini-3.8-flash", label: "Gemini 3.8 Flash" };

  it("takes the suggestion's slot and offers the recommended model", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION, recommended: REC }));
    renderDetail({}, GEMMA_DRAFT);
    const banner = await screen.findByTestId("notes-model-warning");
    await screen.findByRole("button", { name: "Use Gemini 3.8 Flash" });
    expect(banner.textContent).toContain("Check these notes against the transcript.");
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });

  it("hides for this meeting only", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ recommended: REC }));
    mocked.patchMeeting.mockResolvedValue({} as MeetingRecord);
    const { onCommitConfig } = renderDetail({}, GEMMA_DRAFT);
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(mocked.patchMeeting).toHaveBeenCalledWith(DRAFTED.id, { notes_warning_dismissed: true });
    expect(onCommitConfig).not.toHaveBeenCalled();
    expect(screen.queryByTestId("notes-model-warning")).toBeNull();
  });

  it("does not show for cloud-drafted notes", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ recommended: REC }));
    renderDetail({}, { drafted_with: { provider: "gemini", model: "gemini-3.5-flash-lite" } });
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByTestId("notes-model-warning")).toBeNull();
  });
});

describe("Notes model suggestion", () => {
  it("switches only the notes model when the person accepts", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION }));
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-3.8-flash", true));
    const { onCommitConfig, onToast } = renderDetail();
    await screen.findByTestId("notes-model-suggestion");
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Use for notes" })));
    expect(onCommitConfig).toHaveBeenCalledWith(FLASH_PATCH);
    await waitFor(() => expect(onToast).toHaveBeenCalledWith({ message: "Notes model set to Gemini 3.8 Flash" }));
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });

  it("asks for the connection permission before a new notes model", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION }));
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-3.8-flash", false));
    mockedConsent.recordBYOKConsent.mockResolvedValue({} as consent.BYOKConsentRecord);
    const { onCommitConfig } = renderDetail();
    fireEvent.click(await screen.findByRole("button", { name: "Use for notes" }));
    const allow = await screen.findByRole("button", { name: "Allow connection" });
    expect(onCommitConfig).not.toHaveBeenCalled();
    await waitFor(() => expect((allow as HTMLButtonElement).disabled).toBe(false));
    await act(async () => fireEvent.click(allow));
    expect(onCommitConfig).toHaveBeenCalledWith(FLASH_PATCH);
  });

  it("stays dismissed for that model", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION }));
    const { onCommitConfig } = renderDetail({ dismissed_offer_ids: ["whats-new"] });
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(onCommitConfig).toHaveBeenCalledWith({
      dismissed_offer_ids: ["whats-new", "meeting-notes-model:gemini:gemini-3.8-flash"],
    });
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });
});

describe("Redraft after a notes model change", () => {
  it("is offered when the notes route differs from the one that drafted the notes", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "drafting" });
    renderDetail({}, { drafted_with: { provider: "gemini", model: "gemini-3.8-flash" } });
    await screen.findByRole("button", { name: /^Notes model, / });
    fireEvent.click(await screen.findByRole("button", { name: "Redraft" }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalledWith("m1", { profile_id: "meeting" }));
  });

  it("is not offered for the same route or for notes drafted before routes were recorded", async () => {
    renderDetail({}, { drafted_with: { provider: "gemini", model: "gemini-3.5-flash-lite" } });
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();

    cleanup();
    renderDetail({}, { drafted_with: null });
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();
  });
});

describe("Drafted by notes model menu", () => {
  it("offers option 1 and Same as Enhancement, and changes only the notes choice", async () => {
    const { onCommitConfig } = renderDetail({ meeting_notes_mode: "model", meeting_notes_provider: "gemini", meeting_notes_model: "gemini-4-hydrogen" });
    const button = await screen.findByRole("button", { name: "Notes model, Gemini 4 Hydrogen" });
    fireEvent.click(button);
    const menu = screen.getByRole("menu", { name: "Notes model" });
    expect(within(menu).getAllByRole("radio")).toHaveLength(2);
    expect(within(menu).queryByRole("radio", { name: /Don't draft notes/ })).toBeNull();
    await act(async () => fireEvent.click(within(menu).getByRole("radio", { name: /Same as Enhancement/ })));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_mode: "enhancement" });
  });
});

describe("draftBlockedTip", () => {
  it("explains notes that can't be drafted", () => {
    const off = { id: "meeting", name: "Meeting notes", kind: "off" as const, provider: "", model: "", usable: false, reason: "notes_off" };
    expect(draftBlockedTip(off)).toBeTruthy();
    expect(draftBlockedTip({ ...off, kind: "local", reason: "enhancement_cannot_draft", model: "stream-1-mini" })).toBe(
      "Stream-1 Mini can't draft notes. Choose another notes model in Meeting settings.",
    );
  });
});
