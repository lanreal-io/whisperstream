import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as consent from "../../lib/api/consent";
import * as api from "../../lib/api/meetings";
import type { MeetingRecord, NotesModelInfo, NotesProfilesResponse } from "../../lib/api/meetings";
import { MeetingDetail } from "./MeetingDetail";
import { MeetingSettings } from "./MeetingSettings";
import { draftBlockedTip } from "./NotesView";
import { createRef } from "react";
import { choiceLabel, choiceWhere, NotesModelMenu, notesModelPatch, useConnectNotesProvider } from "./notesModel";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return {
    ...original,
    getNotesProfiles: vi.fn(),
    patchMeeting: vi.fn(),
    speakerSuggestions: vi.fn(),
    computerAudioPermissionAction: vi.fn(),
    draftNotes: vi.fn(),
    getNotesProviderNotice: vi.fn(),
    connectNotesProvider: vi.fn(),
  };
});
vi.mock("../../lib/api/consent", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/consent")>();
  return { ...original, getBYOKConsentContext: vi.fn(), recordBYOKConsent: vi.fn() };
});

const mocked = vi.mocked(api);
const mockedConsent = vi.mocked(consent);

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
        { id: "gemini-3.8-flash", label: "Gemini 3.8 Flash", notes_recommended: true },
      ],
    },
    { id: "openai", models: [{ id: "gpt-5.6-luna", label: "GPT-5.6 Luna" }] },
  ],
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

const SETTINGS_CONFIG = {
  push_to_talk_shortcut: "right shift",
  toggle_shortcut: "ctrl+space",
  paste_last_shortcut: "",
  paste_last_original_shortcut: "",
  profile_hotkeys: {},
  transcript_retention_days: 7,
  meeting_shortcut: "",
  profiles: [{ id: "meeting", name: "Meeting notes", prompt: "" }],
  power_mode_map: {},
  site_map: {},
} as unknown as AppConfig;

function renderSettings(config: Partial<AppConfig> = {}) {
  const onConfigChange = vi.fn();
  const onNavigate = vi.fn();
  render(
    <MeetingSettings
      config={{ ...SETTINGS_CONFIG, ...config }}
      onConfigChange={onConfigChange}
      onBack={vi.fn()}
      onNavigate={onNavigate}
      send={() => true}
      subscribe={() => () => {}}
      connected
      computerAudioAvailable
    />,
  );
  return { onConfigChange, onNavigate };
}

async function openPicker({ more = false } = {}) {
  const button = await screen.findByRole("button", { name: /^Notes model,/ });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  const menu = screen.getByRole("menu", { name: "Notes model" });
  // Catalog models beyond each provider's current one sit under More models.
  if (more) fireEvent.click(screen.getByRole("button", { name: /More models/ }));
  return menu;
}

beforeEach(() => {
  mocked.getNotesProfiles.mockResolvedValue(profiles());
  mocked.speakerSuggestions.mockResolvedValue([]);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("notes model helpers", () => {
  it("labels the choice and where notes go", () => {
    expect(choiceLabel(INFO, { provider: "", model: "" })).toBe("Same as Enhancement");
    expect(choiceLabel(INFO, { provider: "local", model: "" })).toBe("Customizable model (Gemma)");
    expect(choiceLabel(INFO, { provider: "gemini", model: "gemini-3.8-flash" })).toBe("Gemini 3.8 Flash");
    expect(choiceLabel(INFO, { provider: "gemini", model: "unlisted-id" })).toBe("unlisted-id");
    expect(choiceWhere(INFO, { provider: "", model: "" })).toBe("Cloud");
    expect(choiceWhere({ ...INFO, lockdown: true }, { provider: "openai", model: "x" })).toBe("Local");
    expect(notesModelPatch({ provider: "local", model: "ignored" })).toEqual({ meeting_notes_provider: "local", meeting_notes_model: "" });
  });

  it("names the notes model's own fix when it can't draft", () => {
    const base = { id: "meeting", name: "Meeting notes", kind: "cloud" as const, provider: "openai", model: "gpt", usable: false };
    expect(draftBlockedTip({ ...base, reason: "notes_model_unavailable", source: "notes" })).toBe(
      "Connect OpenAI in Enhancement, or choose another notes model in Meeting settings.",
    );
    expect(draftBlockedTip({ ...base, kind: "local", reason: "needs_customizable_model", source: "notes" })).toMatch(
      /choose another notes model/,
    );
    expect(draftBlockedTip({ ...base, kind: "local", reason: "needs_customizable_model", source: "enhancement" })).toMatch(
      /^Stream-1 Mini can't draft notes/,
    );
  });
});

describe("Meeting settings notes model", () => {
  it("defaults to Enhancement and lists local and connected cloud models", async () => {
    renderSettings();
    expect(screen.getByText("The model that drafts notes. Dictation keeps its own model.")).toBeTruthy();
    const menu = await openPicker({ more: true });
    expect(menu.textContent).toContain("Same as Enhancement (current: Gemini 3.5 Flash-Lite)");
    expect(screen.getByRole("menuitemradio", { name: /Same as Enhancement/ }).getAttribute("style")).toContain("background");
    expect(screen.getByRole("group", { name: "Google Gemini" })).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: /Gemini 3.8 Flash/ })).toBeTruthy();
    expect(screen.getByRole("menuitemradio", { name: /GPT-5.6 Luna/ })).toBeTruthy();
    expect(screen.queryByRole("group", { name: "Anthropic" })).toBeNull();
  });

  it("sets only the notes model, locally without any consent", async () => {
    const { onConfigChange } = renderSettings();
    await openPicker();
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Customizable model/ }));
    await waitFor(() => expect(onConfigChange).toHaveBeenCalledWith({ meeting_notes_provider: "local", meeting_notes_model: "" }));
    expect(mockedConsent.getBYOKConsentContext).not.toHaveBeenCalled();
  });

  it("uses a cloud model at once when its connection is already allowed", async () => {
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("openai", "gpt-5.6-luna", true));
    const { onConfigChange } = renderSettings();
    await openPicker({ more: true });
    fireEvent.click(screen.getByRole("menuitemradio", { name: /GPT-5.6 Luna/ }));
    await waitFor(() =>
      expect(onConfigChange).toHaveBeenCalledWith({ meeting_notes_provider: "openai", meeting_notes_model: "gpt-5.6-luna" }),
    );
    expect(mockedConsent.getBYOKConsentContext).toHaveBeenCalledWith({ provider: "openai", model: "gpt-5.6-luna" });
  });

  it("asks for the connection permission first and changes nothing on Cancel", async () => {
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-3.8-flash", false));
    mockedConsent.recordBYOKConsent.mockResolvedValue({} as consent.BYOKConsentRecord);
    const { onConfigChange } = renderSettings();
    await openPicker({ more: true });
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Gemini 3.8 Flash/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(onConfigChange).not.toHaveBeenCalled();

    await openPicker({ more: true });
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Gemini 3.8 Flash/ }));
    const allow = await screen.findByRole("button", { name: "Allow connection" });
    await waitFor(() => expect((allow as HTMLButtonElement).disabled).toBe(false));
    await act(async () => fireEvent.click(allow));
    expect(mockedConsent.recordBYOKConsent).toHaveBeenCalledTimes(1);
    // Only the notes fields: dictation's provider, model and on/off stay as they are.
    expect(onConfigChange.mock.calls).toEqual([[{ meeting_notes_provider: "gemini", meeting_notes_model: "gemini-3.8-flash" }]]);
  });

  it("keeps notes on the device in Lockdown", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ lockdown: true, providers: [] }));
    renderSettings({ meeting_notes_provider: "openai", meeting_notes_model: "gpt-5.6-luna" });
    expect(await screen.findByText("Lockdown drafts notes on this device.")).toBeTruthy();
    const menu = await openPicker();
    expect(menu.textContent).toContain("Lockdown keeps notes on this device.");
    expect(screen.queryByRole("group")).toBeNull();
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
  const GEMMA = { drafted_with: { provider: "local", model: "gemma4-e2b-instruct" } };
  const REC = { provider: "gemini", model: "gemini-3.8-flash", label: "Gemini 3.8 Flash" };

  it("takes the suggestion's slot and offers the recommended model", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION, recommended: REC }));
    renderDetail({}, GEMMA);
    const banner = await screen.findByTestId("notes-model-warning");
    await screen.findByRole("button", { name: "Use Gemini 3.8 Flash" });
    expect(banner.textContent).toContain("Check these notes against the transcript.");
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });

  it("hides for this meeting only", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ recommended: REC }));
    mocked.patchMeeting.mockResolvedValue({});
    const { onCommitConfig } = renderDetail({}, GEMMA);
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(mocked.patchMeeting).toHaveBeenCalledWith(DRAFTED.id, { notes_warning_dismissed: true });
    expect(onCommitConfig).not.toHaveBeenCalled();
    expect(screen.queryByTestId("notes-model-warning")).toBeNull();

    cleanup();
    renderDetail({}, { ...GEMMA, notes_warning_dismissed: true });
    await screen.findByRole("button", { name: /^Notes model, / });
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
  it("does not show without a recommended notes model", async () => {
    renderDetail();
    await waitFor(() => expect(mocked.getNotesProfiles).toHaveBeenCalled());
    // The Drafted by bar names the notes model once profiles load.
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });

  it("switches only the notes model when the person accepts", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION }));
    mockedConsent.getBYOKConsentContext.mockResolvedValue(context("gemini", "gemini-3.8-flash", true));
    const { onCommitConfig, onToast } = renderDetail();
    const card = await screen.findByTestId("notes-model-suggestion");
    expect(card.textContent).toBe(
      "Try Gemini 3.8 Flash for meeting notes.It's the recommended notes model. Dictation keeps its own model.Not nowUse for notes",
    );
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Use for notes" })));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_provider: "gemini", meeting_notes_model: "gemini-3.8-flash" });
    expect(onToast).toHaveBeenCalledWith({ message: "Notes model set to Gemini 3.8 Flash" });
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
    expect(mocked.getNotesProfiles).toHaveBeenCalledTimes(2);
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
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_provider: "gemini", meeting_notes_model: "gemini-3.8-flash" });
  });

  it("stays dismissed for that model", async () => {
    mocked.getNotesProfiles.mockResolvedValue(profiles({ suggestion: SUGGESTION }));
    const { onCommitConfig } = renderDetail({ dismissed_offer_ids: ["whats-new"] });
    fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(onCommitConfig).toHaveBeenCalledWith({
      dismissed_offer_ids: ["whats-new", "meeting-notes-model:gemini:gemini-3.8-flash"],
    });
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();

    cleanup();
    renderDetail({ dismissed_offer_ids: ["meeting-notes-model:gemini:gemini-3.8-flash"] });
    // The Drafted by bar names the notes model once profiles load.
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByTestId("notes-model-suggestion")).toBeNull();
  });
});

describe("Redraft after a notes model change", () => {
  it("is offered when the notes route differs from the one that drafted the notes", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "drafting" });
    renderDetail({}, { drafted_with: { provider: "gemini", model: "gemini-3.8-flash" } });
    // The Drafted by bar names the notes model once profiles load.
    await screen.findByRole("button", { name: /^Notes model, / });
    fireEvent.click(await screen.findByRole("button", { name: "Redraft" }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalledWith("m1", { profile_id: "meeting" }));
  });

  it("is offered when the provider changed, even with the same profile", async () => {
    renderDetail({}, { drafted_with: { provider: "local", model: "gemma4-e2b-instruct" } });
    expect(await screen.findByRole("button", { name: "Redraft" })).toBeTruthy();
  });

  it("is not offered for the same route or for notes drafted before routes were recorded", async () => {
    renderDetail({}, { drafted_with: { provider: "gemini", model: "gemini-3.5-flash-lite" } });
    // The Drafted by bar names the notes model once profiles load.
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();

    cleanup();
    renderDetail({}, { drafted_with: null });
    // The Drafted by bar names the notes model once profiles load.
    await screen.findByRole("button", { name: /^Notes model, / });
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();
  });
});


describe("Notes model menu and connect in place", () => {
  const HYDROGEN = { provider: "gemini", model: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" };
  const gemini = {
    id: "gemini",
    current_model: "gemini-3.5-flash-lite",
    models: [
      { id: "gemini-3.5-flash-lite", label: "Gemini 3.5 Flash-Lite" },
      { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", notes_recommended: true },
    ],
  };
  const anthropic = { id: "anthropic", current_model: "claude-sonnet-5", models: [{ id: "claude-sonnet-5", label: "Claude Sonnet 5" }] };
  const info = (over: Partial<NotesModelInfo> = {}): NotesModelInfo => ({ ...INFO, providers: [gemini], recommended: HYDROGEN, ...over });

  function menu(i: NotesModelInfo, onSelect = vi.fn(), onConnectProvider = vi.fn()) {
    render(
      <NotesModelMenu
        panelRef={createRef()}
        info={i}
        choice={{ provider: "", model: "" }}
        onSelect={onSelect}
        onConnectProvider={onConnectProvider}
      />,
    );
    return { onSelect, onConnectProvider };
  }

  it("lists the recommended model and each provider's current model, then More models", () => {
    const { onSelect } = menu(info({ providers: [gemini, anthropic] }));
    const rows = screen.getAllByRole("menuitemradio").map((r) => r.textContent ?? "");
    expect(rows[0]).toContain("Same as Enhancement (current: Gemini 3.5 Flash-Lite)");
    expect(rows[1]).toContain("Customizable model");
    expect(rows[2]).toContain("Gemini 4 Hydrogen");
    expect(rows[2]).toContain("Recommended");
    expect(rows.slice(3).map((r) => r.replace(/Cloud$/, ""))).toEqual(["Gemini 3.5 Flash-Lite", "Claude Sonnet 5"]);
    fireEvent.click(screen.getByRole("button", { name: /More models/ }));
    expect(screen.getByRole("group", { name: "Anthropic" })).toBeTruthy();
    fireEvent.click(screen.getAllByRole("menuitemradio", { name: /Gemini 4 Hydrogen/ })[0]);
    expect(onSelect).toHaveBeenCalledWith({ provider: "gemini", model: "gemini-4-hydrogen" });
  });

  it("offers a Gemini key for the recommended model when Gemini isn't connected", () => {
    const { onConnectProvider } = menu(info({ providers: [] }));
    expect(screen.queryByRole("button", { name: /More models/ })).toBeNull();
    const row = screen.getByRole("menuitem", { name: /Gemini 4 Hydrogen/ });
    expect(row).toHaveTextContent("Add a Gemini API key");
    fireEvent.click(row);
    expect(onConnectProvider).toHaveBeenCalledWith(HYDROGEN);
  });

  it("keeps notes on the device under Lockdown", () => {
    menu(info({ lockdown: true }));
    expect(screen.getByText("Lockdown keeps notes on this device.")).toBeTruthy();
    expect(screen.queryByText("Gemini 4 Hydrogen")).toBeNull();
  });

  function ConnectHost({ onConnected }: { onConnected: (c: { provider: string; model: string }) => void }) {
    const flow = useConnectNotesProvider(onConnected);
    return (
      <>
        <button type="button" onClick={() => flow.open(HYDROGEN)}>open</button>
        {flow.dialog}
      </>
    );
  }

  it("connects in place: one notice, the key, then only the notes model", async () => {
    mocked.getNotesProviderNotice.mockResolvedValue({
      connection_lines: ["Privacy notice"],
      connection_dialog_text: "Privacy notice",
      connection_context_token: "token",
      notes_lines: ["Meeting notes privacy"],
      notes_dialog_text: "Meeting notes privacy",
    });
    mocked.connectNotesProvider
      .mockRejectedValueOnce(new api.MeetingApiError(400, "invalid_key"))
      .mockResolvedValueOnce({ provider: "gemini", model: "gemini-4-hydrogen" });
    const onConnected = vi.fn();
    render(<ConnectHost onConnected={onConnected} />);
    fireEvent.click(screen.getByRole("button", { name: "open" }));
    const dialog = await screen.findByRole("dialog", { name: "Connect Gemini for meeting notes" });
    expect(dialog).toHaveTextContent("Notes will use Gemini 4 Hydrogen. Dictation keeps its own model.");
    expect(dialog).toHaveTextContent("On Google's free tier");
    expect(dialog).toHaveTextContent("Make sure everyone in the meeting is comfortable with this.");
    expect(dialog).toHaveTextContent("Don't send personal, sensitive or confidential meetings with a free key.");
    expect(dialog).toHaveTextContent("a project with billing turned on");
    expect(dialog).toHaveTextContent("adults 18 and over");
    expect(dialog).toHaveTextContent("This also lets Enhancement use Gemini 4 Hydrogen if you pick it for dictation later.");
    // Terms come first: no key field until they are accepted.
    expect(screen.queryByLabelText("Gemini API key")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Accept and continue" }));
    expect(dialog).not.toHaveTextContent("On Google's free tier");
    expect(screen.getByRole("link", { name: "Get a key from Google AI Studio" })).toBeTruthy();
    const connect = screen.getByRole("button", { name: "Connect and use for notes" }) as HTMLButtonElement;
    expect(connect.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Gemini API key"), { target: { value: "bad" } });
    await waitFor(() => expect(connect.disabled).toBe(false));
    fireEvent.click(connect);
    expect(await screen.findByRole("alert")).toHaveTextContent("Google didn't accept this key. Check it and try again.");
    expect(onConnected).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Gemini API key"), { target: { value: "good" } });
    fireEvent.click(connect);
    await waitFor(() => expect(onConnected).toHaveBeenCalledWith({ provider: "gemini", model: "gemini-4-hydrogen" }));
    // The exact notice text goes back, so each consent is bound to what was shown.
    expect(mocked.connectNotesProvider).toHaveBeenLastCalledWith({
      provider: "gemini",
      model: "gemini-4-hydrogen",
      api_key: "good",
      connection_context_token: "token",
      connection_dialog_text: "Privacy notice",
      notes_dialog_text: "Meeting notes privacy",
    });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Connect Gemini for meeting notes" })).toBeNull());
  });
});

describe("Notes model in the Drafted by bar", () => {
  it("changes only the notes model from the notes view", async () => {
    const { onCommitConfig, onToast } = renderDetail();
    const button = await screen.findByRole("button", { name: /^Notes model, / });
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await act(async () => fireEvent.click(screen.getByRole("menuitemradio", { name: /Customizable model/ })));
    expect(onCommitConfig).toHaveBeenCalledWith({ meeting_notes_provider: "local", meeting_notes_model: "" });
    expect(onToast).toHaveBeenCalledWith({ message: "Notes model set to Customizable model (Gemma)" });
  });
});
