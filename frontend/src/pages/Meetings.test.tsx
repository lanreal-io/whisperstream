import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../lib/api/config";
import * as api from "../lib/api/meetings";
import type { MeetingRecord, MeetingStateSnapshot, MeetingSummary } from "../lib/api/meetings";
import { parseAppSocketEvent, type AppEvent } from "../lib/socket/events";
import { Meetings } from "./Meetings";
import type { MeetingStateHandle } from "./meetings/useMeetingState";

vi.mock("../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../lib/api/meetings")>();
  return {
    ...original,
    getMeetingState: vi.fn(),
    startMeeting: vi.fn(),
    endMeeting: vi.fn(),
    listMeetings: vi.fn(),
    getMeeting: vi.fn(),
    patchMeeting: vi.fn(),
    renameSpeaker: vi.fn(),
    speakerSuggestions: vi.fn(),
    getNotesProfiles: vi.fn(),
    recordNotesConsent: vi.fn(),
    deleteMeeting: vi.fn(),
  };
});

const mocked = vi.mocked(api);

function bus() {
  const handlers = new Set<(e: AppEvent) => void>();
  return {
    subscribe: (h: (e: AppEvent) => void) => {
      handlers.add(h);
      return () => handlers.delete(h);
    },
    emit: (raw: Record<string, unknown>) => {
      const event = parseAppSocketEvent(raw);
      if (!event) throw new Error("event did not parse");
      act(() => handlers.forEach((h) => h(event)));
    },
  };
}

const CONFIG = {
  meeting_capture_mic: true,
  meeting_capture_computer: true,
  meeting_keep_audio: true,
  meeting_auto_draft_notes: true,
  meeting_notes_profile_id: "meeting",
  meeting_consent_shown: false,
  enhancement_enabled: true,
  transcript_retention_days: 7,
  audio_input_device: "Jabra Evolve2 65",
  audio_input_device_label: "Jabra Evolve2 65",
  lockdown_mode: false,
} as unknown as AppConfig;

const IDLE: MeetingStateSnapshot = {
  available: true,
  unavailable_reason: null,
  computer_audio_available: true,
  phase: "idle",
  meeting_id: null,
  elapsed_s: null,
  mic: null,
  computer: null,
  processing: null,
};

const RECORDING: MeetingStateSnapshot = {
  ...IDLE,
  phase: "recording",
  meeting_id: "m-live",
  elapsed_s: 1122,
  mic: "active",
  computer: "active",
};

function summary(over: Partial<MeetingSummary>): MeetingSummary {
  return {
    id: "m1",
    created_at: Date.now() - 60_000,
    ended_at: Date.now(),
    duration_ms: 32 * 60_000,
    state: "ready",
    failure_reason: null,
    has_audio: true,
    title: "Onboarding flow review",
    notes: "",
    sections: [{ id: "summary", items: [{ text: "Ship the new onboarding in November." }], edited: false }],
    profile_id: "meeting",
    speakers: [
      { id: "s1", display_name: "You", provisional: false },
      { id: "s2", display_name: "Priya", provisional: false },
      { id: "s3", display_name: null, provisional: false },
    ],
    merges: [],
    ...over,
  };
}

const word = (text: string, start: number, channel = "mic") => ({ text, start, end: start + 0.4, channel });

function liveRecord(): MeetingRecord {
  return {
    ...summary({ id: "m-live", title: "Pricing review", state: "recording", sections: [], speakers: [] }),
    turns: [{ speaker_id: "mic", start: 1, end: 3, words: [word("Any", 1), word("concerns?", 1.5)] }],
  };
}

function handle(state: MeetingStateSnapshot): MeetingStateHandle {
  return { state, receivedAt: Date.now() };
}

function renderMeetings(state: MeetingStateSnapshot, extra: Partial<Parameters<typeof Meetings>[0]> = {}) {
  const b = bus();
  const onConfigChange = vi.fn();
  const onCommitConfig = vi.fn().mockResolvedValue(undefined);
  const onNavigate = vi.fn();
  const utils = render(
    <Meetings
      config={CONFIG}
      onConfigChange={onConfigChange}
      onCommitConfig={onCommitConfig}
      subscribe={b.subscribe}
      send={() => true}
      connected
      meeting={handle(state)}
      onNavigate={onNavigate}
      onOpenRecoverySetup={vi.fn()}
      {...extra}
    />,
  );
  return { ...utils, bus: b, onConfigChange, onCommitConfig, onNavigate };
}

beforeEach(() => {
  mocked.listMeetings.mockResolvedValue({ items: [summary({})], next_cursor: null, decryptable: true, availability: "ready" });
  mocked.speakerSuggestions.mockResolvedValue(["Priya", "Daniel"]);
  mocked.getNotesProfiles.mockResolvedValue({
    profiles: [{ id: "meeting", name: "Meeting notes", kind: "local", provider: "local", model: "gemma", usable: true }],
    default_id: "meeting",
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Meetings list", () => {
  it("renders cards with title, length, summary and speaker chips", async () => {
    renderMeetings(IDLE);
    expect(await screen.findByText("Onboarding flow review")).toBeTruthy();
    expect(screen.getByText("32 min")).toBeTruthy();
    expect(screen.getByText("Ship the new onboarding in November.")).toBeTruthy();
    expect(screen.getByText("Priya")).toBeTruthy();
    expect(screen.getByText("Speaker 3")).toBeTruthy();
    expect(screen.getByPlaceholderText("Search titles and notes...")).toBeTruthy();
  });

  it("shows the first-meeting empty state", async () => {
    mocked.listMeetings.mockResolvedValue({ items: [], next_cursor: null, decryptable: true, availability: "empty" });
    renderMeetings(IDLE, { config: { ...CONFIG, meeting_setup_done: true } as AppConfig });
    expect(await screen.findByText("No meetings yet")).toBeTruthy();
    expect(screen.getByText("Stays on this device")).toBeTruthy();
  });

  it("shows the first-visit setup instead of the empty state until it is done", async () => {
    mocked.listMeetings.mockResolvedValue({ items: [], next_cursor: null, decryptable: true, availability: "empty" });
    renderMeetings(IDLE);
    expect(await screen.findByText("Set up meetings")).toBeTruthy();
    expect(screen.queryByText("No meetings yet")).toBeNull();
    // Done or Skip is the only way forward; Start meeting would read as Done.
    expect(screen.queryByRole("button", { name: /Start meeting/ })).toBeNull();
  });

  it("searches titles and notes through the API", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderMeetings(IDLE);
      await screen.findByText("Onboarding flow review");
      fireEvent.change(screen.getByPlaceholderText("Search titles and notes..."), { target: { value: "pricing" } });
      await act(async () => {
        vi.advanceTimersByTime(300);
      });
      await waitFor(() => expect(mocked.listMeetings).toHaveBeenLastCalledWith(expect.objectContaining({ q: "pricing" })));
    } finally {
      vi.useRealTimers();
    }
  });

  it("refreshes on meetings.changed", async () => {
    const { bus: b } = renderMeetings(IDLE);
    await screen.findByText("Onboarding flow review");
    mocked.listMeetings.mockResolvedValue({
      items: [summary({ id: "m2", title: "Sprint planning" })],
      next_cursor: null,
      decryptable: true,
      availability: "ready",
    });
    b.emit({ type: "meetings.changed", meeting_id: "m2" });
    expect(await screen.findByText("Sprint planning")).toBeTruthy();
  });

  it("shows the recording banner and disables Start meeting while recording", async () => {
    mocked.getMeeting.mockResolvedValue(liveRecord());
    renderMeetings(RECORDING);
    expect(await screen.findByText("Recording now: Pricing review")).toBeTruthy();
    expect(screen.getByText(/Microphone and computer audio/)).toBeTruthy();
    expect(screen.getByText("18:42")).toBeTruthy();
    const start = screen.getAllByRole("button", { name: /Start meeting/ })[0] as HTMLButtonElement;
    expect(start.disabled).toBe(true);
  });

  it("shows a processing card with speaker-pass progress", async () => {
    mocked.listMeetings.mockResolvedValue({
      items: [summary({ id: "m3", title: "Design crit", state: "processing", sections: [] })],
      next_cursor: null,
      decryptable: true,
      availability: "ready",
    });
    renderMeetings({ ...IDLE, phase: "processing", meeting_id: "m3", processing: { meeting_id: "m3", step: "diarizing", progress: { done: 64, total: 100 }, queued: 0 } });
    expect(await screen.findByText("Finding speakers")).toBeTruthy();
  });

  it("opens the Meeting settings seam from the gear", async () => {
    renderMeetings(IDLE);
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: "Meeting settings" }));
    expect(await screen.findByTestId("meeting-settings")).toBeTruthy();
    expect(screen.getByText("Used for every new meeting.")).toBeTruthy();
  });
});

describe("Start meeting dialog", () => {
  it("shows the consent reminder on the first meeting and starts recording", async () => {
    mocked.startMeeting.mockResolvedValue({ ...RECORDING });
    mocked.getMeeting.mockResolvedValue(liveRecord());
    const { onConfigChange } = renderMeetings(IDLE);
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
    const dialog = await screen.findByRole("dialog", { name: "Start a meeting" });
    expect(within(dialog).getByText(/Let people know you're recording/)).toBeTruthy();
    expect(within(dialog).getByText("Jabra Evolve2 65")).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText("Meeting name"), { target: { value: "Pricing review" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /Start recording/ }));
    await waitFor(() => expect(mocked.startMeeting).toHaveBeenCalledWith("Pricing review", {}));
    expect(onConfigChange).toHaveBeenCalledWith({ meeting_consent_shown: true });
  });

  describe("meeting-notes notice at Start", () => {
    const LINES = ["Meeting notes privacy", "Google Gemini", "Model: gemini-4-hydrogen", "Drafting notes sends the full transcript to Google Gemini, including what other people said."];

    async function openNotice() {
      mocked.startMeeting.mockResolvedValue({ ...RECORDING });
      mocked.getMeeting.mockResolvedValue(liveRecord());
      mocked.recordNotesConsent.mockResolvedValue(undefined);
      mocked.getNotesProfiles.mockResolvedValue({
        profiles: [{ id: "meeting", name: "Meeting notes", kind: "cloud", provider: "gemini", model: "gemini-4-hydrogen", usable: true }],
        default_id: "meeting",
        notes_model: {
          provider: "gemini",
          model: "gemini-4-hydrogen",
          enhancement: { kind: "cloud", provider: "gemini", model: "gemini-3.5-flash-lite" },
          local_ready: true,
          lockdown: false,
          providers: [],
          suggestion: null,
          meeting_consent: { provider: "gemini", model: "gemini-4-hydrogen", lines: LINES },
        },
      });
      renderMeetings(IDLE, { config: { ...CONFIG, meeting_consent_shown: true } as AppConfig });
      await screen.findByText("Onboarding flow review");
      fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
      const start = await screen.findByRole("dialog", { name: "Start a meeting" });
      fireEvent.click(within(start).getByRole("button", { name: /Start recording/ }));
      return screen.findByRole("dialog", { name: "Let Gemini draft this meeting's notes?" });
    }

    it("asks before a meeting whose automatic notes would go to a cloud model without consent", async () => {
      const notice = await openNotice();
      expect(within(notice).getByText("Drafting notes sends the full transcript to Google Gemini, including what other people said.")).toBeTruthy();
      expect(mocked.startMeeting).not.toHaveBeenCalled();
    });

    it("records consent then starts on Allow and start", async () => {
      const notice = await openNotice();
      fireEvent.click(within(notice).getByRole("button", { name: "Allow and start" }));
      await waitFor(() => expect(mocked.startMeeting).toHaveBeenCalledWith("", {}));
      expect(mocked.recordNotesConsent).toHaveBeenCalledWith("gemini", "gemini-4-hydrogen");
    });

    it("starts without automatic cloud notes and records nothing on Start without it", async () => {
      const notice = await openNotice();
      fireEvent.click(within(notice).getByRole("button", { name: "Start without it" }));
      await waitFor(() => expect(mocked.startMeeting).toHaveBeenCalledWith("", { autoCloudNotes: false }));
      expect(mocked.recordNotesConsent).not.toHaveBeenCalled();
    });

    it("goes back to the Start dialog on Escape", async () => {
      await openNotice();
      fireEvent.keyDown(document, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog", { name: "Let Gemini draft this meeting's notes?" })).toBeNull());
      expect(screen.getByRole("dialog", { name: "Start a meeting" })).toBeTruthy();
      expect(mocked.startMeeting).not.toHaveBeenCalled();
      expect(mocked.recordNotesConsent).not.toHaveBeenCalled();
    });
  });

  it("hides the consent reminder after the first meeting", async () => {
    render(
      <Meetings
        config={{ ...CONFIG, meeting_consent_shown: true }}
        onConfigChange={vi.fn()}
        onCommitConfig={vi.fn()}
        subscribe={bus().subscribe}
        send={() => true}
        connected
        meeting={handle(IDLE)}
        onNavigate={vi.fn()}
        onOpenRecoverySetup={vi.fn()}
      />,
    );
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
    const dialog = await screen.findByRole("dialog", { name: "Start a meeting" });
    expect(within(dialog).queryByText(/Let people know you're recording/)).toBeNull();
  });

  it("commits changed capture sources before starting", async () => {
    mocked.startMeeting.mockResolvedValue({ ...RECORDING });
    mocked.getMeeting.mockResolvedValue(liveRecord());
    const { onCommitConfig } = renderMeetings(IDLE);
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
    const dialog = await screen.findByRole("dialog", { name: "Start a meeting" });
    fireEvent.click(within(dialog).getByRole("switch", { name: "Computer audio" }));
    fireEvent.click(within(dialog).getByRole("button", { name: /Start recording/ }));
    await waitFor(() => expect(onCommitConfig).toHaveBeenCalledWith({ meeting_capture_computer: false }));
    expect(mocked.startMeeting).toHaveBeenCalled();
  });

  it("explains when computer audio is unavailable and records the mic only", async () => {
    mocked.startMeeting.mockResolvedValue({ ...RECORDING, computer: "unavailable" });
    mocked.getMeeting.mockResolvedValue(liveRecord());
    const { onCommitConfig } = renderMeetings({ ...IDLE, computer_audio_available: false });
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
    const dialog = await screen.findByRole("dialog", { name: "Start a meeting" });
    expect(within(dialog).getByText("Other people on the call won't be recorded.")).toBeTruthy();
    expect(within(dialog).getByText("Not available from your current output device.")).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: "Open sound settings" })).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Record mic only" }));
    await waitFor(() => expect(mocked.startMeeting).toHaveBeenCalled());
    expect(onCommitConfig).not.toHaveBeenCalled();
  });

  it("shows a typed start error", async () => {
    mocked.startMeeting.mockRejectedValue(new api.MeetingApiError(503, "microphone_unavailable"));
    renderMeetings(IDLE);
    await screen.findByText("Onboarding flow review");
    fireEvent.click(screen.getByRole("button", { name: /Start meeting/ }));
    const dialog = await screen.findByRole("dialog", { name: "Start a meeting" });
    fireEvent.click(within(dialog).getByRole("button", { name: /Start recording/ }));
    expect(await within(dialog).findByText(/Couldn't open your microphone/)).toBeTruthy();
  });
});

describe("Live meeting", () => {
  async function openLive() {
    mocked.getMeeting.mockResolvedValue(liveRecord());
    const utils = renderMeetings(RECORDING, { request: { view: { view: "meeting", id: "m-live" }, nonce: 1 } });
    await screen.findByText("Any concerns?");
    return utils;
  }

  it("shows the clock, provisional speakers and the live transcript", async () => {
    await openLive();
    expect(screen.getByText("Recording")).toBeTruthy();
    expect(screen.getByLabelText("Elapsed time").textContent).toBe("18:42");
    expect(screen.getByText("Speakers so far")).toBeTruthy();
    expect(screen.getAllByText("Speaker 1").length).toBeGreaterThan(0);
    expect(screen.getAllByText("provisional").length).toBeGreaterThan(0);
    // With lines on screen, the delay note is gone (it only explains an empty transcript).
    expect(screen.queryByText(/transcript appears about 20 seconds behind/)).toBeNull();
  });

  it("appends live turns from meeting.transcript", async () => {
    const { bus: b } = await openLive();
    b.emit({
      type: "meeting.transcript",
      meeting_id: "m-live",
      turns: [{ speaker_id: "computer", start: 4, end: 6, words: [word("Just", 4, "computer"), word("one.", 4.5, "computer")] }],
    });
    expect(await screen.findByText("Just one.")).toBeTruthy();
    expect(screen.getAllByText("Speaker 2").length).toBeGreaterThan(0);
    // An event for another meeting is ignored.
    b.emit({
      type: "meeting.transcript",
      meeting_id: "other",
      turns: [{ speaker_id: "mic", start: 9, end: 10, words: [word("Elsewhere", 9)] }],
    });
    expect(screen.queryByText("Elsewhere")).toBeNull();
  });

  it("renames a provisional speaker while recording", async () => {
    mocked.renameSpeaker.mockResolvedValue({ ok: true });
    await openLive();
    const chip = screen.getAllByRole("button", { name: /Speaker 1/ })[0];
    fireEvent.click(chip);
    const pop = await screen.findByRole("dialog", { name: "Speaker 1" });
    expect(within(pop).getByText(/Labels are provisional/)).toBeTruthy();
    expect(within(pop).queryByRole("button", { name: "Merge into another speaker" })).toBeNull();
    expect(within(pop).getByRole("button", { name: "Show only their turns" })).toBeTruthy();
    fireEvent.click(await within(pop).findByRole("button", { name: "Priya" }));
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m-live", "mic", "Priya"));
    expect(await screen.findByText("Renamed to Priya in 1 turn")).toBeTruthy();
  });

  it("ends the meeting", async () => {
    mocked.endMeeting.mockResolvedValue({ ...RECORDING, phase: "processing" });
    await openLive();
    fireEvent.click(screen.getByRole("button", { name: /End meeting/ }));
    await waitFor(() => expect(mocked.endMeeting).toHaveBeenCalled());
  });

  it("adds a note from the dock", async () => {
    mocked.patchMeeting.mockResolvedValue({ ok: true });
    await openLive();
    fireEvent.change(screen.getByLabelText("Meeting note"), { target: { value: "Follow up on pricing" } });
    fireEvent.click(screen.getByRole("button", { name: "Add note" }));
    await waitFor(() => expect(mocked.patchMeeting).toHaveBeenCalledWith("m-live", { notes: "Follow up on pricing" }));
  });
});

describe("Processing view", () => {
  it("shows the speaker pass steps for an ended meeting", async () => {
    mocked.getMeeting.mockResolvedValue({ ...liveRecord(), state: "processing" });
    renderMeetings(
      { ...IDLE, phase: "processing", meeting_id: "m-live", processing: { meeting_id: "m-live", step: "diarizing", progress: { done: 64, total: 100 }, queued: 0 } },
      { request: { view: { view: "meeting", id: "m-live" }, nonce: 1 } },
    );
    expect(await screen.findByText("Finishing your meeting")).toBeTruthy();
    expect(screen.getByText("Transcript and audio saved")).toBeTruthy();
    expect(screen.getByText("Checking who spoke when")).toBeTruthy();
    expect(screen.getByText("64%")).toBeTruthy();
    expect(screen.getByText("Updating speaker labels")).toBeTruthy();
    expect(await screen.findByText("Meeting notes · Local")).toBeTruthy();
    expect(screen.getByText(/Speaker labels may change when this finishes/)).toBeTruthy();
  });
});

describe("Deleting a meeting", () => {
  it("does not refetch the meeting it just deleted", async () => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      mocked.getMeeting.mockResolvedValue({
        ...summary({}),
        turns: [{ speaker_id: "s1", start: 0, end: 2, words: [word("Hello", 0)] }],
      });
      let finishDelete: (value: { deleted: boolean }) => void = () => undefined;
      mocked.deleteMeeting.mockReturnValue(new Promise((resolve) => (finishDelete = resolve)));
      const { bus: b } = renderMeetings(IDLE, { request: { view: { view: "meeting", id: "m1" }, nonce: 1 } });
      fireEvent.click(await screen.findByRole("button", { name: "Delete meeting" }));
      const dialog = await screen.findByRole("dialog", { name: "Delete this meeting?" });
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete meeting" }));
      await waitFor(() => expect(mocked.deleteMeeting).toHaveBeenCalledWith("m1"));
      expect(mocked.getMeeting).toHaveBeenCalledTimes(1);

      // The backend announces the deletion before the DELETE response.
      mocked.getMeeting.mockRejectedValue(new api.MeetingApiError(404, "not_found"));
      b.emit({ type: "meetings.changed", meeting_id: "m1" });
      await act(async () => {
        finishDelete({ deleted: true });
      });
      expect(await screen.findByText("Meeting deleted")).toBeTruthy();
      await waitFor(() => expect(mocked.listMeetings).toHaveBeenCalled());
      expect(mocked.getMeeting).toHaveBeenCalledTimes(1);
      expect(errors.mock.calls.some((c) => String(c[0]).includes("fetch failed"))).toBe(false);
    } finally {
      errors.mockRestore();
    }
  });
});

describe("meeting socket events", () => {
  it("parses meeting.state and rejects malformed events", () => {
    expect(parseAppSocketEvent({ type: "meeting.state", ...RECORDING })).toMatchObject({ type: "meeting.state", phase: "recording" });
    expect(parseAppSocketEvent({ type: "meeting.state", available: true, phase: "bogus", meeting_id: null })).toBeNull();
    expect(parseAppSocketEvent({ type: "meeting.notes", meeting_id: "m1", phase: "ready", progress: null })).toMatchObject({ phase: "ready" });
    expect(parseAppSocketEvent({ type: "meetings.changed", meeting_id: null })).toEqual({ type: "meetings.changed", meeting_id: null });
    expect(parseAppSocketEvent({ type: "meeting.transcript", meeting_id: "m1", turns: [{ speaker_id: "mic" }] })).toBeNull();
  });
});

describe("meeting indicator handoff", () => {
  it("a start request opens the Start dialog", async () => {
    renderMeetings(IDLE, { request: { view: { view: "list" }, nonce: 1, start: true } });
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("an open request shows that meeting", async () => {
    renderMeetings(IDLE, { request: { view: { view: "meeting", id: "m1" }, nonce: 1 } });
    await waitFor(() => expect(mocked.getMeeting).toHaveBeenCalledWith("m1"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("notes model request (Helium spotlight)", () => {
  it("sets only the notes model through the consent path and confirms it", async () => {
    const consent = await import("../lib/api/consent");
    vi.spyOn(consent, "getBYOKConsentContext").mockResolvedValue({ has_consent: true } as never);
    mocked.getNotesProfiles.mockResolvedValue({
      profiles: [{ id: "meeting", name: "Meeting notes", kind: "cloud", provider: "gemini", model: "gemini-4-hydrogen", usable: true }],
      default_id: "meeting",
      notes_model: {
        provider: "gemini",
        model: "gemini-4-hydrogen",
        enhancement: { kind: "cloud", provider: "gemini", model: "gemini-3.5-flash-lite" },
        local_ready: true,
        lockdown: false,
        providers: [{ id: "gemini", models: [{ id: "gemini-4-helium", label: "Gemini 4 Helium", notes_recommended: true }] }],
        recommended: { provider: "gemini", model: "gemini-4-helium", label: "Gemini 4 Helium" },
        suggestion: null,
        meeting_consent: null,
      },
    } as never);
    const { onCommitConfig } = renderMeetings(IDLE, {
      config: { ...CONFIG, meeting_notes_mode: "model", meeting_notes_provider: "gemini", meeting_notes_model: "gemini-4-hydrogen" } as AppConfig,
      request: { view: { view: "list" }, nonce: 1, notesModel: { provider: "gemini", model: "gemini-4-helium" } },
    });
    expect(await screen.findByText("Notes model set to Gemini 4 Helium")).toBeTruthy();
    expect(onCommitConfig).toHaveBeenCalledTimes(1);
    const patch = onCommitConfig.mock.calls[0][0] as Partial<AppConfig>;
    expect(patch.meeting_notes_provider).toBe("gemini");
    expect(patch.meeting_notes_model).toBe("gemini-4-helium");
    expect(Object.keys(patch).every((k) => k.startsWith("meeting_notes_"))).toBe(true);
  });
});
