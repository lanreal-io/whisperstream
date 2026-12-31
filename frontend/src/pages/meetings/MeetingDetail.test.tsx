import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as api from "../../lib/api/meetings";
import type { MeetingRecord, MeetingStateSnapshot } from "../../lib/api/meetings";
import { saveBlob } from "../../lib/saveBlob";
import { parseAppSocketEvent, type AppEvent } from "../../lib/socket/events";
import { MeetingDetail, menuSubtitle } from "./MeetingDetail";
import { splitSpan } from "./TranscriptTurns";
import { notesHtml, notesMarkdown, transcriptPlainText } from "./meetingClipboard";
import { firstSummary, formatMeetingLength, renderNoteText, speakerNames, storeNoteText } from "./meetingFormat";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return {
    ...original,
    getNotesProfiles: vi.fn(),
    draftNotes: vi.fn(),
    recordNotesConsent: vi.fn(),
    patchMeeting: vi.fn(),
    renameSpeaker: vi.fn(),
    mergeSpeakers: vi.fn(),
    undoMerge: vi.fn(),
    reassignTurn: vi.fn(),
    assignWords: vi.fn(),
    editTurn: vi.fn(),
    undoEditTurn: vi.fn(),
    speakerSuggestions: vi.fn(),
    fetchMeetingFile: vi.fn(),
    deleteMeeting: vi.fn(),
    deleteMeetingAudio: vi.fn(),
  };
});
vi.mock("../../lib/saveBlob", () => ({ saveBlob: vi.fn() }));

const mocked = vi.mocked(api);

const CONFIG = {
  meeting_auto_draft_notes: true,
  meeting_notes_profile_id: "meeting",
  enhancement_enabled: true,
} as unknown as AppConfig;

const word = (text: string, start: number, channel = "computer") => ({ text, start, end: start + 0.4, channel });
const turn = (speaker_id: string, start: number, text: string, channel = "computer") => ({
  speaker_id,
  start,
  end: start + 4,
  words: text.split(" ").map((t, i) => word(t, start + i * 0.5, channel)),
});

function record(over: Partial<MeetingRecord> = {}): MeetingRecord {
  return {
    id: "m1",
    created_at: Date.now() - 3_600_000,
    ended_at: Date.now(),
    duration_ms: 32 * 60_000,
    state: "ready",
    failure_reason: null,
    has_audio: true,
    title: "Onboarding flow review",
    notes: "Ask support about timeouts.",
    profile_id: "meeting",
    notes_status: "ready",
    speakers: [
      { id: "s1", display_name: "You", provisional: false },
      { id: "s2", display_name: "Priya", provisional: false },
      { id: "s3", display_name: null, provisional: false },
    ],
    merges: [],
    sections: [
      { id: "summary", items: [{ text: "Ship in November with a fallback." }], edited: false },
      { id: "decisions", items: [{ text: "Ship the new onboarding in November.", at: 14 }], edited: false },
      { id: "action_items", items: [{ text: "Build the download fallback", owner_speaker_id: "s2", at: 29 }], edited: false },
    ],
    turns: [
      turn("s1", 0, "Okay everyone is here", "mic"),
      turn("s2", 14, "I would push for November"),
      turn("s3", 29, "On older laptops it times out"),
    ],
    ...over,
  };
}

const READY_STATE: MeetingStateSnapshot = {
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

function setup(rec: MeetingRecord = record(), state: MeetingStateSnapshot = READY_STATE) {
  const b = bus();
  const onToast = vi.fn();
  const onRefresh = vi.fn().mockResolvedValue(undefined);
  const onNavigate = vi.fn();
  const onDeleted = vi.fn();
  const utils = render(
    <MeetingDetail
      record={rec}
      state={state}
      config={CONFIG}
      subscribe={b.subscribe}
      onBack={vi.fn()}
      onRefresh={onRefresh}
      onToast={onToast}
      onNavigate={onNavigate}
      onOpenSettings={vi.fn()}
      onDeleted={onDeleted}
    />,
  );
  return { ...utils, bus: b, onToast, onRefresh, onNavigate, onDeleted };
}

const PROFILES = {
  profiles: [
    { id: "meeting", name: "Meeting notes", kind: "local" as const, provider: "local", model: "gemma", usable: true },
    { id: "detailed", name: "Meeting notes (detailed)", kind: "cloud" as const, provider: "gemini", model: "gemini-2.5-flash", usable: true },
  ],
  default_id: "meeting",
};

const clipboard = { writeText: vi.fn().mockResolvedValue(undefined), write: vi.fn().mockResolvedValue(undefined) };

beforeEach(() => {
  mocked.getNotesProfiles.mockResolvedValue(PROFILES);
  mocked.speakerSuggestions.mockResolvedValue([]);
  Object.defineProperty(navigator, "clipboard", { value: clipboard, configurable: true });
  (window as unknown as { HTMLMediaElement: typeof HTMLMediaElement }).HTMLMediaElement.prototype.play = vi.fn().mockResolvedValue(undefined);
  (globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= class {
    observe() {}
    disconnect() {}
  };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  delete (globalThis as { ClipboardItem?: unknown }).ClipboardItem;
});

describe("Notes", () => {
  it("renders drafted sections, owners and the profile", async () => {
    setup();
    expect(screen.getByText("Ship in November with a fallback.")).toBeTruthy();
    expect(screen.getByText("Ship the new onboarding in November.")).toBeTruthy();
    expect(screen.getByText("Build the download fallback")).toBeTruthy();
    expect(screen.getAllByText("Priya").length).toBeGreaterThan(0);
    expect(screen.getByText("Edit anything. The transcript doesn't change.")).toBeTruthy();
    expect(await screen.findByText("· Local")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();
  });

  it("shows Draft notes when nothing is drafted and explains why", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "drafting" });
    render(
      <MeetingDetail
        record={record({ sections: [], notes_status: "none", profile_id: null, notes: "" })}
        state={READY_STATE}
        config={{ ...CONFIG, meeting_auto_draft_notes: false }}
        subscribe={bus().subscribe}
        onBack={vi.fn()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onToast={vi.fn()}
        onNavigate={vi.fn()}
        onOpenSettings={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );
    // With no notes the meeting opens on its transcript; Notes holds the offer.
    expect(screen.getByRole("tab", { name: "Transcript" }).getAttribute("aria-selected")).toBe("true");
    fireEvent.click(screen.getByRole("tab", { name: "Notes" }));
    expect(screen.getByText("Draft notes for this meeting")).toBeTruthy();
    // One clear action: no automatic-drafting or parts footnotes.
    expect(screen.queryByText(/Automatic drafting is off/)).toBeNull();
    expect(screen.queryByText(/Drafts locally/)).toBeNull();
    expect((screen.getByRole("button", { name: /Copy notes/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalledWith("m1", { profile_id: "meeting" }));
    expect(await screen.findByText(/Drafting notes/)).toBeTruthy();
  });

  it("reveals Redraft only after picking a different profile", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "drafting" });
    const { onToast } = setup();
    await screen.findByText("· Local");
    fireEvent.click(screen.getByRole("button", { name: /Meeting notes/ }));
    const menu = await screen.findByRole("menu", { name: "Draft notes with" });
    fireEvent.click(within(menu).getByText("Meeting notes (detailed)"));
    fireEvent.click(await screen.findByRole("button", { name: "Redraft" }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalledWith("m1", { profile_id: "detailed" }));
    expect(onToast).toHaveBeenCalledWith({ message: "Redrafting notes with Meeting notes (detailed)" });
  });

  it("confirms a redraft only when drafted sections were edited", async () => {
    mocked.draftNotes
      .mockResolvedValueOnce({ kind: "edited_sections", sections: ["summary", "action_items"] })
      .mockResolvedValueOnce({ kind: "drafting" });
    setup();
    await screen.findByText("· Local");
    fireEvent.click(screen.getByRole("button", { name: /Meeting notes/ }));
    fireEvent.click(within(await screen.findByRole("menu")).getByText("Meeting notes (detailed)"));
    fireEvent.click(await screen.findByRole("button", { name: "Redraft" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace your edits?" });
    expect(within(dialog).getByText(/replaces your changes to the summary and action items/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Redraft" }));
    await waitFor(() =>
      expect(mocked.draftNotes).toHaveBeenLastCalledWith("m1", { profile_id: "detailed", overwrite_edited: true }),
    );
  });

  const CONSENT_LINES = [
    "Meeting notes privacy",
    "Google Gemini",
    "Endpoint: https://generativelanguage.googleapis.com/v1beta/openai",
    "Model: gemini-2.5-flash",
    "Drafting notes sends the full transcript to Google Gemini, including what other people said.",
    "It also sends speaker names and the notes profile's instructions.",
  ];

  it("asks for meeting consent before the first cloud draft", async () => {
    mocked.draftNotes
      .mockResolvedValueOnce({ kind: "cloud_meeting_consent_required", provider: "gemini", model: "gemini-2.5-flash", lines: CONSENT_LINES })
      .mockResolvedValueOnce({ kind: "drafting" });
    mocked.recordNotesConsent.mockResolvedValue(undefined);
    render(
      <MeetingDetail
        record={record({ sections: [], notes_status: "none", profile_id: "detailed" })}
        state={READY_STATE}
        config={CONFIG}
        subscribe={bus().subscribe}
        onBack={vi.fn()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onToast={vi.fn()}
        onNavigate={vi.fn()}
        onOpenSettings={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    const dialog = await screen.findByRole("dialog", { name: "Send this meeting to Google Gemini?" });
    // Every canonical line appears verbatim; the dialog adds no notice of its own.
    const body = within(dialog).getByTestId("notes-consent-lines");
    for (const line of CONSENT_LINES) expect(within(body).getByText(line)).toBeInTheDocument();
    expect(body.querySelectorAll("p")).toHaveLength(CONSENT_LINES.length - 4);
    fireEvent.click(within(dialog).getByRole("button", { name: "Send and draft" }));
    await waitFor(() => expect(mocked.recordNotesConsent).toHaveBeenCalledWith("gemini", "gemini-2.5-flash"));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalledTimes(2));
  });

  it("explains a missing Customizable model", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "needs_customizable_model" });
    const { onNavigate } = (() => {
      const nav = vi.fn();
      render(
        <MeetingDetail
          record={record({ sections: [], notes_status: "none" })}
          state={READY_STATE}
          config={CONFIG}
          subscribe={bus().subscribe}
          onBack={vi.fn()}
          onRefresh={vi.fn().mockResolvedValue(undefined)}
          onToast={vi.fn()}
          onNavigate={nav}
          onOpenSettings={vi.fn()}
          onDeleted={vi.fn()}
        />,
      );
      return { onNavigate: nav };
    })();
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    expect(await screen.findByText("Notes need the Customizable model.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open Enhancement" }));
    expect(onNavigate).toHaveBeenCalledWith("enhancement");
  });

  it("refreshes and confirms when meeting.notes reports ready", async () => {
    const { bus: b, onRefresh, onToast } = setup(record({ notes_status: "drafting" }));
    expect(screen.getByText(/Drafting notes/)).toBeTruthy();
    await screen.findByText(/Drafting notes with Meeting notes/);
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "ready", progress: null });
    expect(onRefresh).toHaveBeenCalled();
    expect(onToast).toHaveBeenCalledWith({ message: "Notes drafted with Meeting notes" });
  });

  it("saves edits to a drafted item as an edited section", async () => {
    mocked.patchMeeting.mockResolvedValue({ ok: true });
    setup();
    const item = screen.getByText("Build the download fallback");
    item.textContent = "Build the fallback this week";
    fireEvent.blur(item);
    await waitFor(() => expect(mocked.patchMeeting).toHaveBeenCalled());
    const sections = (mocked.patchMeeting.mock.calls[0][1] as { sections: api.NotesSection[] }).sections;
    const actions = sections.find((s) => s.id === "action_items")!;
    expect(actions.items[0].text).toBe("Build the fallback this week");
    expect(actions.edited).toBe(true);
    expect(sections.find((s) => s.id === "summary")!.edited).toBe(false);
  });

  it("jumps from a decision timestamp to the transcript", async () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Show 00:14 in transcript" }));
    expect(await screen.findByText("I would push for November")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Transcript" }).getAttribute("aria-selected")).toBe("true");
  });
});

describe("Copy and export", () => {
  it("copies notes as rich text with a Markdown fallback", async () => {
    const items: Record<string, Blob>[] = [];
    (globalThis as { ClipboardItem?: unknown }).ClipboardItem = class {
      constructor(data: Record<string, Blob>) {
        items.push(data);
      }
    };
    const { onToast } = setup();
    fireEvent.click(screen.getByRole("button", { name: /Copy notes/ }));
    await waitFor(() => expect(clipboard.write).toHaveBeenCalled());
    expect(Object.keys(items[0])).toEqual(["text/html", "text/plain"]);
    expect(onToast).toHaveBeenCalledWith({ message: "Notes copied" });
  });

  it("falls back to Markdown text without ClipboardItem", async () => {
    setup();
    fireEvent.click(screen.getByRole("button", { name: /Copy notes/ }));
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalled());
    const md = clipboard.writeText.mock.calls[0][0] as string;
    expect(md).toContain("## Action items");
    expect(md).toContain("- [ ] Build the download fallback (Priya)");
    expect(md).toContain("## Your notes");
  });

  it("copies the transcript with speaker names and timestamps", async () => {
    const { onToast } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Copy transcript" }));
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalled());
    const text = clipboard.writeText.mock.calls[0][0] as string;
    expect(text).toContain("Priya [00:14]\nI would push for November");
    expect(text).toContain("Speaker 3 [00:29]");
    expect(onToast).toHaveBeenCalledWith({ message: "Transcript copied with speaker names and timestamps" });
  });

  it("copies a prompt for another AI from the Drafted by bar", async () => {
    const { onToast } = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Copy AI prompt" }));
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalled());
    const text = clipboard.writeText.mock.calls[0][0] as string;
    expect(text).toContain("## Action items");
    expect(text).toContain("Meeting: Onboarding flow review");
    expect(text).toContain("Priya [00:14]\nI would push for November");
    // The reply goes in Your notes: the editor opens ready for the paste.
    expect(await screen.findByText("Prompt copied. Paste it into any AI, then paste the notes it writes here.")).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Your notes" })).toBeTruthy();
    expect(onToast).not.toHaveBeenCalled();
  });

  it("offers the prompt under Draft notes before a draft, with the profile's style", async () => {
    const config = { ...CONFIG, profiles: [{ id: "meeting", name: "Meeting notes", prompt: "Keep points short." }] } as unknown as AppConfig;
    render(
      <MeetingDetail
        record={record({ sections: [], notes_status: "none" })}
        state={READY_STATE}
        config={config}
        subscribe={bus().subscribe}
        onBack={vi.fn()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onToast={vi.fn()}
        onNavigate={vi.fn()}
        onOpenSettings={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );
    // No notes: the meeting opens on its transcript; the offer is on Notes.
    fireEvent.click(screen.getByRole("tab", { name: "Notes" }));
    fireEvent.click(screen.getByRole("button", { name: "Copy AI prompt" }));
    await waitFor(() => expect(clipboard.writeText).toHaveBeenCalled());
    expect(clipboard.writeText.mock.calls[0][0] as string).toContain("Style preferences. They shape the wording only, never the sections above:\nKeep points short.");
  });

  it("exports Markdown and audio through the export routes", async () => {
    mocked.fetchMeetingFile.mockResolvedValue(new Blob(["x"]));
    vi.mocked(saveBlob).mockResolvedValue("saved");
    const { onToast } = setup();
    fireEvent.click(screen.getByRole("button", { name: /Export/ }));
    const menu = await screen.findByRole("menu", { name: "Export" });
    expect(within(menu).getByText("Exported files are saved unencrypted and aren't deleted with your transcripts.")).toBeTruthy();
    fireEvent.click(within(menu).getByText("Markdown file"));
    await waitFor(() => expect(mocked.fetchMeetingFile).toHaveBeenCalledWith(expect.stringMatching(/\/api\/meetings\/m1\/export\.md$/)));
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(expect.any(Blob), expect.stringMatching(/\.md$/), "md"));
    expect(onToast).toHaveBeenCalledWith({ message: "Markdown file saved" });

    fireEvent.click(screen.getByRole("button", { name: /Export/ }));
    fireEvent.click(within(await screen.findByRole("menu", { name: "Export" })).getByText("Save audio"));
    await waitFor(() => expect(mocked.fetchMeetingFile).toHaveBeenLastCalledWith(expect.stringMatching(/\/audio\?download=1$/)));
    await waitFor(() => expect(saveBlob).toHaveBeenLastCalledWith(expect.any(Blob), expect.stringMatching(/\.wav$/), "wav"));
  });

  it("builds Markdown and transcript text helpers", () => {
    const rec = record();
    const names = { s1: "You", s2: "Priya", s3: "Speaker 3" };
    expect(notesMarkdown(rec, names)).toContain("# Onboarding flow review");
    expect(transcriptPlainText(rec, names).startsWith("You [00:00]\nOkay everyone is here")).toBe(true);
  });
});

describe("Speaker editing", () => {
  function openTranscript() {
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
  }

  it("renames a speaker everywhere and supports undo", async () => {
    mocked.renameSpeaker.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 3/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "Speaker 3" });
    expect(within(pop).getByText("1 turn · 40% of words · Computer audio")).toBeTruthy();
    fireEvent.change(within(pop).getByLabelText("Name"), { target: { value: "Daniel" } });
    fireEvent.click(within(pop).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m1", "s3", "Daniel"));
    const toast = onToast.mock.calls.find((c) => c[0].message === "Renamed to Daniel in 1 turn")![0];
    toast.undo();
    await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenLastCalledWith("m1", "s3", null));
  });

  it("merges speakers with undo", async () => {
    mocked.mergeSpeakers.mockResolvedValue({ ok: true });
    mocked.undoMerge.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 3/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "Speaker 3" });
    fireEvent.click(within(pop).getByRole("button", { name: "Merge into another speaker" }));
    const dialog = await screen.findByRole("dialog", { name: "Merge Speaker 3 into You?" });
    expect(within(dialog).getByText(/1 turn from Speaker 3 will be labelled You/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Merge speakers" }));
    await waitFor(() => expect(mocked.mergeSpeakers).toHaveBeenCalledWith("m1", "s3", "s1"));
    const toast = onToast.mock.calls.find((c) => c[0].message === "Merged into You")![0];
    toast.undo();
    await waitFor(() => expect(mocked.undoMerge).toHaveBeenCalledWith("m1", "s3"));
  });

  it("says a named speaker's name carries over when merged into an unnamed one", async () => {
    mocked.mergeSpeakers.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Priya/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "Priya" });
    fireEvent.click(within(pop).getByRole("button", { name: "Merge into another speaker" }));
    let dialog = await screen.findByRole("dialog", { name: "Merge Priya into You?" });
    // Both named: the target keeps its name.
    expect(within(dialog).getByText(/1 turn from Priya will be labelled You\./)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Merge into: You" }));
    fireEvent.click(screen.getByRole("option", { name: "Speaker 3" }));
    dialog = await screen.findByRole("dialog", { name: "Merge Priya into Speaker 3?" });
    expect(within(dialog).getByText(/will join Speaker 3, and Speaker 3 will be renamed Priya\./)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Merge speakers" }));
    await waitFor(() => expect(mocked.mergeSpeakers).toHaveBeenCalledWith("m1", "s2", "s3"));
    expect(onToast.mock.calls.some((c) => c[0].message === "Merged into Priya")).toBe(true);
  });

  it("reassigns one turn with undo", async () => {
    mocked.reassignTurn.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByText("Current")).toBeTruthy();
    fireEvent.click(within(menu).getByText("Priya"));
    await waitFor(() => expect(mocked.reassignTurn).toHaveBeenCalledWith("m1", 2, "s2"));
    const toast = onToast.mock.calls.find((c) => c[0].message === "Turn moved to Priya")![0];
    toast.undo();
    await waitFor(() => expect(mocked.reassignTurn).toHaveBeenLastCalledWith("m1", 2, "s3"));
  });

  const editField = () => screen.getByRole("textbox", { name: "Turn text" }) as HTMLTextAreaElement;
  const setCaret = (field: HTMLTextAreaElement, start: number, end = start) => {
    field.setSelectionRange(start, end);
    fireEvent.select(field);
  };

  it("edits a turn as text, saves with Enter and undoes the whole edit", async () => {
    const result = { turn_index: 1, previous_words: [], split: null };
    mocked.editTurn.mockResolvedValue(result);
    mocked.undoEditTurn.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    const field = editField();
    expect(field.value).toBe("I would push for November");
    expect(document.activeElement).toBe(field);
    expect(within(screen.getByTestId("edit-actions")).getAllByRole("button").map((b) => b.textContent)).toEqual(["Split", "Cancel", "Save"]);
    fireEvent.change(field, { target: { value: "I do want to push for November" } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(mocked.editTurn).toHaveBeenCalledWith("m1", 1, "I do want to push for November"));
    const toast = (await waitFor(() => onToast.mock.calls.find((c) => c[0].message === "Text updated")!))[0];
    expect(screen.queryByRole("textbox", { name: "Turn text" })).toBeNull();
    toast.undo();
    await waitFor(() => expect(mocked.undoEditTurn).toHaveBeenCalledWith("m1", result));
  });

  it("splits from the cursor to the end of the turn, saving the edit with it", async () => {
    const result = {
      turn_index: 1, previous_words: [],
      split: { speaker_id: "s3", previous_speaker_id: "s2", turn_index: 2, first_word: 0, last_word: 2, count: 3 },
    };
    mocked.editTurn.mockResolvedValue(result);
    mocked.undoEditTurn.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    const field = editField();
    // The caret starts at the end, where there is nothing to split.
    expect((screen.getByRole("button", { name: "Split" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field, { target: { value: "I'd push for November" } });
    setCaret(field, "I'd ".length);
    fireEvent.click(screen.getByRole("button", { name: "Split" }));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByText("To 3 highlighted words")).toBeTruthy();
    expect(screen.getByTestId("split-preview").querySelector("mark")!.textContent).toBe("push for November");
    fireEvent.click(within(menu).getByText("Speaker 3"));
    await waitFor(() =>
      expect(mocked.editTurn).toHaveBeenCalledWith("m1", 1, "I'd push for November", { start: 4, end: 4, speakerId: "s3" }),
    );
    const toast = (await waitFor(() => onToast.mock.calls.find((c) => c[0].message === "3 words moved to Speaker 3")!))[0];
    toast.undo();
    await waitFor(() => expect(mocked.undoEditTurn).toHaveBeenCalledWith("m1", result));
  });

  it("splits a selection to a new speaker, and closing the menu keeps the draft", async () => {
    mocked.editTurn.mockResolvedValue({
      turn_index: 1, previous_words: [],
      split: { speaker_id: "s4", previous_speaker_id: "s2", turn_index: 2, first_word: 0, last_word: 1, count: 2 },
    });
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    setCaret(editField(), "I would p".length, "I would push fo".length);
    fireEvent.click(screen.getByRole("button", { name: "Split" }));
    let menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByText("To 2 highlighted words")).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    expect(editField().value).toBe("I would push for November");
    fireEvent.click(screen.getByRole("button", { name: "Split" }));
    menu = await screen.findByRole("menu", { name: "Assign speaker" });
    fireEvent.click(within(menu).getByText("New speaker"));
    // An empty name still confirms: the new speaker is just unnamed.
    fireEvent.keyDown(within(menu).getByRole("combobox", { name: "Name for the new speaker" }), { key: "Enter" });
    await waitFor(() =>
      expect(mocked.editTurn).toHaveBeenCalledWith("m1", 1, "I would push for November", { start: 9, end: 15, speakerId: null }),
    );
    expect(mocked.renameSpeaker).not.toHaveBeenCalled();
  });

  it("refuses to empty a turn and leaves unchanged text without saving", async () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    fireEvent.change(editField(), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe("A turn needs at least one word. Type some, or press Esc to keep the original.");
    fireEvent.change(editField(), { target: { value: "I would  push for November " } });
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.keyDown(editField(), { key: "Enter" });
    expect(screen.queryByRole("textbox", { name: "Turn text" })).toBeNull();
    expect(mocked.editTurn).not.toHaveBeenCalled();
  });

  it("maps a cursor or selection to the words a split moves", () => {
    const text = "one two three";
    expect(splitSpan(text, 0, 0)).toEqual({ from: 0, to: 13, count: 3 });
    expect(splitSpan(text, 5, 5)).toEqual({ from: 4, to: 13, count: 2 });
    expect(splitSpan(text, 9, 5)).toEqual({ from: 4, to: 13, count: 2 });
    expect(splitSpan(text, 4, 7)).toEqual({ from: 4, to: 7, count: 1 });
    expect(splitSpan(text, 13, 13)).toBeNull();
  });

  it("renames a speaker from the pencil on its row in the speaker menu", async () => {
    mocked.renameSpeaker.mockResolvedValue({ ok: true });
    setup();
    openTranscript();
    // The turn itself carries no Rename pencil; the name opens the menu.
    expect(within(screen.getAllByTestId("turn-speaker")[2]).queryByRole("button", { name: /^Rename/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = screen.getByRole("menu", { name: "Assign speaker" });
    fireEvent.click(within(menu).getByRole("button", { name: "Rename Speaker 3" }));
    const field = within(menu).getByRole("combobox", { name: "Name for Speaker 3" });
    expect((field as HTMLInputElement).placeholder).toBe("Add a name");
    fireEvent.change(field, { target: { value: "Daniel" } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m1", "s3", "Daniel"));
    // The menu stays open to pick a speaker; the row shows the name again.
    expect(screen.getByRole("menu", { name: "Assign speaker" })).toBeTruthy();
    expect(mocked.assignWords).not.toHaveBeenCalled();
  });

  it("offers Rename in the speaker menu in Edit mode too", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[2]);
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = screen.getByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByRole("button", { name: "Rename Speaker 3" })).toBeTruthy();
  });

  it("moves a whole turn to a new speaker from the speaker name", async () => {
    mocked.assignWords.mockResolvedValue({
      speaker_id: "s4", previous_speaker_id: "s3", turn_index: 2, first_word: 0, last_word: 5,
    });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByText("To this turn only")).toBeTruthy();
    fireEvent.click(within(menu).getByText("New speaker"));
    fireEvent.click(within(menu).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(mocked.assignWords).toHaveBeenCalledWith("m1", 2, 0, 5, null));
    await waitFor(() => expect(onToast.mock.calls.some((c) => c[0].message === "Turn moved to Speaker 4")).toBe(true));
  });

  it("names a new speaker before moving the turn to it", async () => {
    mocked.assignWords.mockResolvedValue({
      speaker_id: "s4", previous_speaker_id: "s3", turn_index: 2, first_word: 0, last_word: 5,
    });
    mocked.renameSpeaker.mockResolvedValue({ ok: true });
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    fireEvent.click(within(menu).getByText("New speaker"));
    const field = within(menu).getByRole("combobox", { name: "Name for the new speaker" });
    expect(document.activeElement).toBe(field);
    fireEvent.change(field, { target: { value: "  Maya  " } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(mocked.assignWords).toHaveBeenCalledWith("m1", 2, 0, 5, null));
    await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m1", "s4", "Maya"));
    await waitFor(() => expect(onToast.mock.calls.some((c) => c[0].message === "Turn moved to Maya")).toBe(true));
  });

  it("leaves New speaker on Esc or blur without creating a speaker", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
    const menu = screen.getByRole("menu", { name: "Assign speaker" });
    fireEvent.click(within(menu).getByText("New speaker"));
    fireEvent.change(within(menu).getByRole("combobox", { name: "Name for the new speaker" }), { target: { value: "Maya" } });
    fireEvent.keyDown(within(menu).getByRole("combobox", { name: "Name for the new speaker" }), { key: "Escape" });
    expect(screen.getByRole("menu", { name: "Assign speaker" })).toBeTruthy();
    expect(within(menu).queryByRole("combobox")).toBeNull();
    fireEvent.click(within(menu).getByText("New speaker"));
    fireEvent.blur(within(menu).getByRole("combobox", { name: "Name for the new speaker" }));
    expect(within(menu).getByText("New speaker")).toBeTruthy();
    expect(mocked.assignWords).not.toHaveBeenCalled();
    expect(mocked.renameSpeaker).not.toHaveBeenCalled();
  });

  describe("past names", () => {
    const PAST = ["Sam Okafor", "Maya Chen", "Mark"];
    beforeEach(() => {
      mocked.speakerSuggestions.mockImplementation(async (_id: string, q = "") =>
        q ? PAST.filter((n) => n.toLowerCase().startsWith(q.toLowerCase())) : PAST.slice(0, 2),
      );
    });

    it("filters as you type and picks one with the arrow keys", async () => {
      mocked.assignWords.mockResolvedValue({
        speaker_id: "s4", previous_speaker_id: "s3", turn_index: 2, first_word: 0, last_word: 5,
      });
      mocked.renameSpeaker.mockResolvedValue({ ok: true });
      setup();
      openTranscript();
      fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
      const menu = await screen.findByRole("menu", { name: "Assign speaker" });
      fireEvent.click(within(menu).getByText("New speaker"));
      const field = within(menu).getByRole("combobox", { name: "Name for the new speaker" });
      // An empty field offers the most recent names.
      const list = await within(menu).findByRole("listbox", { name: "Names from past meetings" });
      expect(within(list).getAllByRole("option").map((o) => o.textContent)).toEqual(["Sam Okafor", "Maya Chen"]);
      fireEvent.change(field, { target: { value: "Ma" } });
      await waitFor(() =>
        expect(within(menu).getAllByRole("option").map((o) => o.textContent)).toEqual(["Maya Chen", "Mark"]),
      );
      expect(mocked.speakerSuggestions).toHaveBeenCalledWith("m1", "Ma");
      expect(field.getAttribute("aria-expanded")).toBe("true");
      // Nothing is highlighted at first, so Enter would keep what was typed.
      expect(within(menu).getAllByRole("option").some((o) => o.getAttribute("aria-selected") === "true")).toBe(false);
      fireEvent.keyDown(field, { key: "ArrowDown" });
      const first = within(menu).getAllByRole("option")[0];
      expect(first.getAttribute("aria-selected")).toBe("true");
      expect(field.getAttribute("aria-activedescendant")).toBe(first.id);
      fireEvent.keyDown(field, { key: "Enter" });
      await waitFor(() => expect(mocked.assignWords).toHaveBeenCalledWith("m1", 2, 0, 5, null));
      await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m1", "s4", "Maya Chen"));
    });

    it("closes the list on the first Esc and the field on the second", async () => {
      setup();
      openTranscript();
      fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
      const menu = await screen.findByRole("menu", { name: "Assign speaker" });
      fireEvent.click(within(menu).getByText("New speaker"));
      const field = within(menu).getByRole("combobox", { name: "Name for the new speaker" });
      fireEvent.change(field, { target: { value: "Ma" } });
      await within(menu).findByRole("listbox");
      fireEvent.keyDown(field, { key: "Escape" });
      expect(within(menu).queryByRole("listbox")).toBeNull();
      expect(within(menu).getByRole("combobox")).toBe(field);
      fireEvent.keyDown(field, { key: "Escape" });
      expect(within(menu).queryByRole("combobox")).toBeNull();
      expect(screen.getByRole("menu", { name: "Assign speaker" })).toBeTruthy();
      expect(mocked.assignWords).not.toHaveBeenCalled();
    });

    it("renames a speaker with a click on a past name", async () => {
      mocked.renameSpeaker.mockResolvedValue({ ok: true });
      setup();
      openTranscript();
      fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
      const menu = await screen.findByRole("menu", { name: "Assign speaker" });
      fireEvent.click(within(menu).getByRole("button", { name: "Rename Speaker 3" }));
      const option = await within(menu).findByRole("option", { name: "Sam Okafor" });
      fireEvent.mouseDown(option);
      fireEvent.click(option);
      await waitFor(() => expect(mocked.renameSpeaker).toHaveBeenCalledWith("m1", "s3", "Sam Okafor"));
    });

    it("offers nothing for a named speaker until the name changes", async () => {
      mocked.renameSpeaker.mockResolvedValue({ ok: true });
      setup();
      openTranscript();
      fireEvent.click(screen.getByRole("button", { name: "Speaker 3, assign speaker" }));
      const menu = await screen.findByRole("menu", { name: "Assign speaker" });
      fireEvent.click(within(menu).getByRole("button", { name: "Rename Priya" }));
      const field = within(menu).getByRole("combobox");
      await new Promise((r) => setTimeout(r, 200));
      expect(within(menu).queryByRole("listbox")).toBeNull();
      fireEvent.change(field, { target: { value: "M" } });
      await within(menu).findByRole("listbox");
    });
  });

  it("offers Assign speaker for selected words", async () => {
    mocked.assignWords.mockResolvedValue({
      speaker_id: "s3", previous_speaker_id: "s2", turn_index: 2, first_word: 0, last_word: 1,
    });
    setup();
    openTranscript();
    const para = screen.getByText("I would push for November");
    const text = para.firstChild!;
    const range = document.createRange();
    range.setStart(text, "I would ".length);
    range.setEnd(text, "I would push for".length);
    range.getBoundingClientRect = () => new DOMRect(10, 100, 50, 16);
    const sel = window.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);
    fireEvent.mouseUp(para);
    fireEvent.click(await screen.findByTestId("selection-change-speaker"));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).getByText("To 2 highlighted words")).toBeTruthy();
    fireEvent.click(within(menu).getByText("Speaker 3"));
    await waitFor(() => expect(mocked.assignWords).toHaveBeenCalledWith("m1", 1, 2, 3, "s3"));
  });

  it("ignores the second click of a double-click on Edit, which lands on Save", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    fireEvent.change(screen.getByRole("textbox", { name: "Turn text" }), { target: { value: "Changed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }), { detail: 2 });
    expect(mocked.editTurn).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Turn text" })).toBeTruthy();
  });

  it("gives Play, Copy and Edit tooltips, and names each turn by its time", () => {
    setup();
    openTranscript();
    expect(screen.getAllByRole("button", { name: /^Copy turn at \d/ }).length).toBeGreaterThan(1);
    expect(screen.getAllByRole("button", { name: /^Edit turn at \d/ }).length).toBeGreaterThan(1);
    const row = screen.getAllByTestId("turn-speaker")[1].closest("[data-turn-index]") as HTMLElement;
    const tips = Array.from(row.querySelectorAll('[role="tooltip"]')).map((t) => t.textContent);
    expect(tips).toEqual(expect.arrayContaining(["Play", "Copy", "Edit"]));
  });

  it("shows no tooltip on Save or Cancel", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[1]);
    const actions = screen.getByTestId("edit-actions");
    const tips = Array.from(actions.querySelectorAll('[role="tooltip"]')).map((t) => t.textContent);
    expect(tips.some((t) => /Save|Cancel/.test(t ?? ""))).toBe(false);
    expect(within(actions).getByRole("button", { name: "Save" }).getAttribute("aria-keyshortcuts")).toBe("Enter");
  });

  it("leaves Edit mode on Esc and Cancel without saving", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[0]);
    fireEvent.change(editField(), { target: { value: "changed" } });
    fireEvent.keyDown(editField(), { key: "Escape" });
    expect(screen.queryByRole("textbox", { name: "Turn text" })).toBeNull();

    fireEvent.click(screen.getAllByRole("button", { name: /^Edit turn/ })[0]);
    expect(editField().value).toBe("Okay everyone is here");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox", { name: "Turn text" })).toBeNull();
    expect(mocked.editTurn).not.toHaveBeenCalled();
  });

  it("counts highlighted words in the menu subtitle", () => {
    expect(menuSubtitle(null)).toBe("To this turn only");
    expect(menuSubtitle(1)).toBe("To 1 highlighted word");
    expect(menuSubtitle(4)).toBe("To 4 highlighted words");
  });

  it("undoes a reassignment that emptied a speaker and keeps its name", async () => {
    mocked.reassignTurn.mockResolvedValue({ ok: true });
    const named = record({
      speakers: [
        { id: "s1", display_name: "You", provisional: false },
        { id: "s2", display_name: "Priya", provisional: false },
        { id: "s3", display_name: "Daniel", provisional: false },
      ],
    });
    const { onToast, onRefresh, rerender } = setup(named);
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Daniel, assign speaker" }));
    fireEvent.click(within(await screen.findByRole("menu", { name: "Assign speaker" })).getByText("Priya"));
    await waitFor(() => expect(mocked.reassignTurn).toHaveBeenCalledWith("m1", 2, "s2"));

    // The backend retires Daniel: the refreshed record no longer lists him.
    const emptied = {
      ...named,
      speakers: named.speakers.slice(0, 2),
      turns: named.turns.map((t, i) => (i === 2 ? { ...t, speaker_id: "s2" } : t)),
    };
    const props = (rec: MeetingRecord) => (
      <MeetingDetail
        record={rec}
        state={READY_STATE}
        config={CONFIG}
        subscribe={() => () => undefined}
        onBack={vi.fn()}
        onRefresh={onRefresh}
        onToast={onToast}
        onNavigate={vi.fn()}
        onOpenSettings={vi.fn()}
        onDeleted={vi.fn()}
      />
    );
    rerender(props(emptied));
    expect(screen.queryByText("Daniel")).toBeNull();

    const toast = onToast.mock.calls.find((c) => c[0].message === "Turn moved to Priya")![0];
    onRefresh.mockClear();
    toast.undo();
    await waitFor(() => expect(mocked.reassignTurn).toHaveBeenLastCalledWith("m1", 2, "s3"));
    await waitFor(() => expect(onRefresh).toHaveBeenCalled());
    expect(onToast).not.toHaveBeenCalledWith({ message: "Couldn't save that change. Try again." });

    // Reassigning back to the retired id restores him with his name.
    rerender(props(named));
    expect(screen.getAllByText("Daniel").length).toBeGreaterThan(0);
  });

  it("disables merge and reassign while the meeting is busy, but still renames", async () => {
    setup(record(), {
      ...READY_STATE,
      phase: "processing",
      meeting_id: "m1",
      processing: { meeting_id: "m1", step: "saving", progress: null, queued: 0 },
    });
    openTranscript();
    for (const b of screen.getAllByRole("button", { name: /^Edit turn/ })) {
      expect((b as HTMLButtonElement).disabled).toBe(true);
    }
    expect(screen.queryByRole("button", { name: /assign speaker$/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Rename Speaker/ })).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 3/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "Speaker 3" });
    const merge = within(pop).getByRole("button", { name: "Merge into another speaker" }) as HTMLButtonElement;
    expect(merge.disabled).toBe(true);
    expect((within(pop).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(pop).getByLabelText("Name"), { target: { value: "Daniel" } });
    expect((within(pop).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows shares and source in the speaker card, without hint lines", async () => {
    setup();
    openTranscript();
    expect(screen.queryByText(/needs a name/)).toBeNull();
    expect(screen.queryByText(/labelled You/)).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: /^You/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "You" });
    expect(within(pop).getByText("1 turn · 27% of words · Microphone")).toBeTruthy();
    // A named speaker saves only a changed name.
    expect((within(pop).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("filters the transcript to one speaker and back to everyone", async () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Priya/ })[0]);
    const pop = await screen.findByRole("dialog", { name: "Priya" });
    fireEvent.click(within(pop).getByRole("button", { name: "Show only their turns" }));
    expect(screen.queryByRole("dialog", { name: "Priya" })).toBeNull();
    const turns = screen.getByTestId("meeting-turns");
    expect(within(turns).getByText("I would push for November")).toBeTruthy();
    expect(within(turns).queryByText("Okay everyone is here")).toBeNull();
    expect(within(turns).queryByText("On older laptops it times out")).toBeNull();
    const filter = screen.getByTestId("speaker-filter");
    expect(within(filter).getByRole("status").textContent).toContain("1 of 3 turns");
    // Playing a kept turn still seeks the player.
    fireEvent.click(within(turns).getByRole("button", { name: "Play from 00:14" }));
    // The card shows the filter as on, and turns it off.
    fireEvent.click(screen.getAllByRole("button", { name: /^Priya/ })[0]);
    const again = await screen.findByRole("dialog", { name: "Priya" });
    const toggle = within(again).getByRole("button", { name: "Show only their turns" });
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(toggle);
    expect(screen.queryByTestId("speaker-filter")).toBeNull();
    expect(within(screen.getByTestId("meeting-turns")).getByText("Okay everyone is here")).toBeTruthy();
  });

  it("shows everyone again from the filter pill", async () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Priya/ })[0]);
    fireEvent.click(within(await screen.findByRole("dialog", { name: "Priya" })).getByRole("button", { name: "Show only their turns" }));
    fireEvent.click(within(screen.getByTestId("speaker-filter")).getByRole("button", { name: "Show everyone" }));
    expect(screen.queryByTestId("speaker-filter")).toBeNull();
    expect(within(screen.getByTestId("meeting-turns")).getByText("On older laptops it times out")).toBeTruthy();
  });

  it("keeps the filter on the merged speaker", async () => {
    mocked.mergeSpeakers.mockResolvedValue({ ok: true });
    setup();
    openTranscript();
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 3/ })[0]);
    fireEvent.click(within(await screen.findByRole("dialog", { name: "Speaker 3" })).getByRole("button", { name: "Show only their turns" }));
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 3/ })[0]);
    fireEvent.click(within(await screen.findByRole("dialog", { name: "Speaker 3" })).getByRole("button", { name: "Merge into another speaker" }));
    const dialog = await screen.findByRole("dialog", { name: "Merge Speaker 3 into You?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Merge speakers" }));
    await waitFor(() => expect(mocked.mergeSpeakers).toHaveBeenCalledWith("m1", "s3", "s1"));
    await waitFor(() => expect(within(screen.getByTestId("speaker-filter")).getByRole("status").textContent).toContain("You"));
  });

  it("seeks the player from a turn", () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Play from 00:14" }));
    const audio = document.querySelector("audio") as HTMLAudioElement;
    expect(audio.currentTime).toBe(14);
  });
});

describe("Drafting order", () => {
  function deferred<T>() {
    let resolve!: (v: T) => void;
    const promise = new Promise<T>((r) => {
      resolve = r;
    });
    return { promise, resolve };
  }
  const undrafted = () => record({ sections: [], notes_status: "none", profile_id: null });

  it("keeps a failure that arrives before the 202", async () => {
    const reply = deferred<api.DraftNotesOutcome>();
    mocked.draftNotes.mockReturnValue(reply.promise);
    const { bus: b } = setup(undrafted());
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalled());
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "failed", progress: null, error: "draft_failed" });
    await act(async () => reply.resolve({ kind: "drafting" }));
    expect(screen.getByText("Couldn't draft notes. Try again.")).toBeTruthy();
    expect(screen.queryByText(/Drafting notes/)).toBeNull();
    expect(screen.getByRole("button", { name: /Draft notes/ })).toBeTruthy();
  });

  it("does not return to drafting when ready arrives before the 202", async () => {
    const reply = deferred<api.DraftNotesOutcome>();
    mocked.draftNotes.mockReturnValue(reply.promise);
    const { bus: b } = setup(undrafted());
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    await waitFor(() => expect(mocked.draftNotes).toHaveBeenCalled());
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "ready", progress: null });
    await act(async () => reply.resolve({ kind: "drafting" }));
    expect(screen.queryByText(/Drafting notes/)).toBeNull();
  });

  it("still shows drafting when the 202 comes first", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "drafting" });
    const { bus: b } = setup(undrafted());
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    expect(await screen.findByText(/Drafting notes/)).toBeTruthy();
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "failed", progress: null, error: "draft_failed" });
    expect(screen.queryByText(/Drafting notes/)).toBeNull();
    expect(screen.getByText("Couldn't draft notes. Try again.")).toBeTruthy();
  });
});

describe("Specific notes errors", () => {
  const undrafted = () => record({ sections: [], notes_status: "none", profile_id: null });

  it.each([
    ["provider_quota", /has hit its usage limit/, "Meeting settings"],
    ["provider_model_unavailable", /can't use this notes model/, "Meeting settings"],
    ["provider_key_rejected", /didn't accept your API key/, "Open Enhancement"],
  ])("explains %s from a failed event", (error, text, action) => {
    const { bus: b } = setup(record({ notes_status: "drafting" }));
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "failed", progress: null, error });
    const banner = screen.getByText(text).closest("div") as HTMLElement;
    expect(within(banner.parentElement as HTMLElement).getByRole("button", { name: action })).toBeTruthy();
    expect(screen.queryByText("Couldn't draft notes. Try again.")).toBeNull();
  });

  it("explains insufficient memory from a 409", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "insufficient_memory" });
    setup(undrafted());
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    expect(await screen.findByText("Not enough memory to draft notes.")).toBeTruthy();
    expect(screen.queryByText("Couldn't draft notes. Try again.")).toBeNull();
  });

  it("explains insufficient memory from a failed event", async () => {
    const { bus: b } = setup(record({ notes_status: "drafting" }));
    b.emit({ type: "meeting.notes", meeting_id: "m1", phase: "failed", progress: null, error: "insufficient_memory" });
    expect(screen.getByText("Not enough memory to draft notes.")).toBeTruthy();
    expect(screen.queryByText("Couldn't draft notes. Try again.")).toBeNull();
  });

  it("explains a meeting without a transcript", async () => {
    mocked.draftNotes.mockResolvedValue({ kind: "no_transcript" });
    setup(undrafted());
    fireEvent.click(screen.getByRole("button", { name: /Draft notes/ }));
    expect(await screen.findByText("This meeting has no transcript, so there's nothing to draft notes from.")).toBeTruthy();
  });

  it("disables Draft notes when Stream-1 Mini is the only local model", async () => {
    mocked.getNotesProfiles.mockResolvedValue({
      ...PROFILES,
      profiles: [{ ...PROFILES.profiles[0], usable: false, reason: "needs_customizable_model" }, PROFILES.profiles[1]],
    });
    const { onNavigate } = setup(undrafted());
    await screen.findByText("· Local");
    const draft = screen.getByRole("button", { name: /Draft notes/ }) as HTMLButtonElement;
    expect(draft.disabled).toBe(true);
    fireEvent.click(draft);
    expect(mocked.draftNotes).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Open Enhancement" }));
    expect(onNavigate).toHaveBeenCalledWith("enhancement");
  });

  it("shows topics and marks a decision changed later", async () => {
    setup(record({
      sections: [
        { id: "summary", edited: false, items: [{ text: "Overview." }] },
        { id: "topics", edited: false, items: [
          { text: "Release timing", heading: true, at: 4 },
          { text: "November, not October." },
        ] },
        { id: "decisions", edited: false, items: [
          { text: "Ship in October.", at: 12, changed: true },
          { text: "Ship in November.", at: 91 },
        ] },
        { id: "action_items", edited: false, items: [] },
      ],
      notes_status: "ready",
    }));
    expect(await screen.findByRole("heading", { name: /Topics/ })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Topic" }).textContent).toBe("Release timing");
    expect(screen.getAllByText("Changed later")).toHaveLength(1);
  });

  it("marks a profile that lacks memory in the menu", async () => {
    mocked.getNotesProfiles.mockResolvedValue({
      ...PROFILES,
      profiles: [{ ...PROFILES.profiles[0], usable: false, reason: "insufficient_memory" }, PROFILES.profiles[1]],
    });
    setup();
    await screen.findByText("· Local");
    fireEvent.click(screen.getByRole("button", { name: /Meeting notes/ }));
    const menu = await screen.findByRole("menu", { name: "Draft notes with" });
    expect(within(menu).getByText("Not enough memory right now.")).toBeTruthy();
  });
});

describe("Speaker labels and empty speakers", () => {
  it("labels unnamed speakers by id, not position", () => {
    expect(speakerNames([
      { id: "s1", display_name: "Ana", provisional: false },
      { id: "s3", display_name: null, provisional: false },
    ])).toEqual({ s1: "Ana", s3: "Speaker 3" });
    // After a merge removed s1, s2 and s3 keep their numbers.
    expect(speakerNames([
      { id: "s2", display_name: null, provisional: false },
      { id: "s3", display_name: null, provisional: false },
    ])).toEqual({ s2: "Speaker 2", s3: "Speaker 3" });
    // Live channel speakers keep their positional labels.
    expect(speakerNames([
      { id: "mic", display_name: null, provisional: true },
      { id: "computer", display_name: null, provisional: true },
    ])).toEqual({ mic: "Speaker 1", computer: "Speaker 2" });
  });

  it("keeps Speaker 2 after Speaker 1 is named", () => {
    const rec = record({
      speakers: [
        { id: "s1", display_name: "Ana", provisional: false },
        { id: "s2", display_name: null, provisional: false },
        { id: "s3", display_name: "Priya", provisional: false },
      ],
      turns: [turn("s1", 0, "Hello there"), turn("s2", 14, "Hi Ana"), turn("s3", 29, "Morning")],
    });
    setup(rec);
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    expect(screen.getAllByRole("button", { name: /^Speaker 2/ }).length).toBeGreaterThan(0);
    expect(screen.queryByText("Speaker 1")).toBeNull();
  });

  it("hides speakers with no turns from chips, menus and counts", async () => {
    const rec = record({
      speakers: [
        { id: "s1", display_name: "You", provisional: false },
        { id: "s2", display_name: "Priya", provisional: false },
        { id: "s3", display_name: null, provisional: false },
        { id: "s4", display_name: null, provisional: false },
      ],
    });
    setup(rec);
    expect(screen.getByText(/· 3 speakers/)).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    expect(screen.queryByRole("button", { name: /^Speaker 4/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "You, assign speaker" }));
    const menu = await screen.findByRole("menu", { name: "Assign speaker" });
    expect(within(menu).queryByText("Speaker 4")).toBeNull();
  });
});

describe("Delete", () => {
  it("confirms, deletes and leaves the page", async () => {
    mocked.deleteMeeting.mockResolvedValue({ deleted: true });
    const { onDeleted, onToast } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Delete meeting" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this meeting?" });
    expect(within(dialog).getByText(/removes its transcript, notes and audio/)).toBeTruthy();
    expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Keep meeting" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete meeting" }));
    await waitFor(() => expect(mocked.deleteMeeting).toHaveBeenCalledWith("m1"));
    await waitFor(() => expect(onDeleted).toHaveBeenCalled());
    expect(onToast).toHaveBeenCalledWith({ message: "Meeting deleted" });
  });

  it("explains a busy meeting and stays", async () => {
    mocked.deleteMeeting.mockRejectedValue(new api.MeetingApiError(409, "meeting_busy"));
    const { onDeleted, onToast } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Delete meeting" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this meeting?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete meeting" }));
    await waitFor(() =>
      expect(onToast).toHaveBeenCalledWith({ message: "This meeting is still processing. Try again when it finishes." }),
    );
    expect(onDeleted).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog", { name: "Delete this meeting?" })).toBeNull();
  });
});

describe("Delete audio", () => {
  function openTranscript() {
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
  }

  it("confirms, deletes the audio, refreshes and keeps the meeting", async () => {
    mocked.deleteMeetingAudio.mockResolvedValue(undefined as never);
    const { onDeleted, onToast, onRefresh } = setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete audio?" });
    expect(within(dialog).getByText("You won't be able to play it back. The transcript and notes stay.")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete audio" }));
    await waitFor(() => expect(mocked.deleteMeetingAudio).toHaveBeenCalledWith("m1"));
    await waitFor(() => expect(onToast).toHaveBeenCalledWith({ message: "Audio deleted" }));
    expect(onRefresh).toHaveBeenCalled();
    expect(onDeleted).not.toHaveBeenCalled();
    expect(mocked.deleteMeeting).not.toHaveBeenCalled();
  });

  it("keeps the audio when cancelled", async () => {
    setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete audio?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep audio" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Delete audio?" })).toBeNull());
    expect(mocked.deleteMeetingAudio).not.toHaveBeenCalled();
  });

  it("shows the failure toast", async () => {
    mocked.deleteMeetingAudio.mockRejectedValue(new api.MeetingApiError(500, null));
    const { onToast } = setup();
    openTranscript();
    fireEvent.click(screen.getByRole("button", { name: "Delete audio" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete audio?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete audio" }));
    await waitFor(() => expect(onToast).toHaveBeenCalledWith({ message: "Couldn't delete the audio. Try again." }));
  });

  it("explains missing audio instead of the player", () => {
    setup(record({ has_audio: false }));
    openTranscript();
    expect(screen.getByText("Audio deleted. The transcript and notes are still here.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete audio" })).toBeNull();
    expect(document.querySelector("audio")).toBeNull();
  });

  it("does not claim audio was deleted while recording", () => {
    setup(record({ has_audio: false, state: "recording" }));
    expect(screen.queryByText(/Audio deleted/)).toBeNull();
  });
});

describe("No speech", () => {
  const silent = () =>
    record({ turns: [], speakers: [], sections: [], notes_status: "none", profile_id: null, duration_ms: 8_000, notes: "" });

  it("shows an empty transcript state without Draft notes", () => {
    setup(silent());
    expect(screen.getByText("No speech was recorded")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Draft notes/ })).toBeNull();
    expect(screen.getByText(/· 8 sec$/)).toBeTruthy();
    expect(screen.queryByText(/0 speakers/)).toBeNull();
    expect((screen.getByRole("button", { name: "Copy transcript" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: /Copy a prompt|Copy AI prompt/ })).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    expect(screen.getByText("No speech was recorded")).toBeTruthy();
  });

  it("formats short meetings in seconds", () => {
    expect(formatMeetingLength(8_000)).toBe("8 sec");
    expect(formatMeetingLength(45_400)).toBe("45 sec");
    expect(formatMeetingLength(60_000)).toBe("1 min");
    expect(formatMeetingLength(32 * 60_000)).toBe("32 min");
  });
});

describe("Notes Markdown", () => {
  it("separates blocks and keeps each list item on its own line", () => {
    const rec = record({
      sections: [
        { id: "summary", items: [{ text: "First paragraph." }, { text: "Second paragraph." }], edited: false },
        { id: "decisions", items: [{ text: "Ship it." }, { text: "Keep the\nfallback." }], edited: false },
        { id: "action_items", items: [{ text: "Build it", owner_speaker_id: "s2" }, { text: "Test it", done: true }], edited: false },
      ],
      notes: "",
    });
    const md = notesMarkdown(rec, { s1: "You", s2: "Priya", s3: "Speaker 3" });
    expect(md).toBe(
      "# Onboarding flow review\n\n## Summary\n\nFirst paragraph.\n\nSecond paragraph.\n\n## Decisions\n\n- Ship it.\n- Keep the fallback.\n\n## Action items\n\n- [ ] Build it (Priya)\n- [x] Test it\n",
    );
  });

  it("writes topics as subheadings and marks changed decisions", () => {
    const rec = record({
      sections: [
        { id: "topics", items: [
          { text: "Timing", heading: true, at: 4 },
          { text: "November." },
          { text: "Docs", heading: true },
          { text: "Thursday." },
        ], edited: false },
        { id: "decisions", items: [{ text: "Ship in October.", changed: true }, { text: "Ship in November." }], edited: false },
      ],
      notes: "",
    });
    const md = notesMarkdown(rec, {});
    expect(md).toBe(
      "# Onboarding flow review\n\n## Topics\n\n### Timing (00:04)\n\n- November.\n\n### Docs\n\n- Thursday.\n\n## Decisions\n\n- Ship in October. (changed later)\n- Ship in November.\n",
    );
    const html = notesHtml(rec, {});
    expect(html).toContain("<h3>Timing (00:04)</h3><ul><li>November.</li></ul><h3>Docs</h3>");
    expect(html).toContain("<li>Ship in October. <em>(changed later)</em></li>");
  });

  it("pastes the user's own bullet lines as a list", () => {
    const html = notesHtml(record({ sections: [], notes: "Intro\n- one\n- two" }), {});
    expect(html).toContain("<p>Intro</p><ul><li>one</li><li>two</li></ul>");
  });
});

describe("Speaker placeholders in notes", () => {
  const placeholderRecord = (over: Partial<MeetingRecord> = {}) =>
    record({
      sections: [
        { id: "summary", items: [{ text: "{s2} proposed November; {s3} raised older laptops." }], edited: false },
        { id: "action_items", items: [{ text: "{s2} sends the plan to {s3}", owner_speaker_id: "s3", at: 29 }], edited: false },
      ],
      ...over,
    });

  it("shows placeholders as current names, unnamed labels and merge targets", () => {
    setup(placeholderRecord());
    expect(screen.getByRole("textbox", { name: "Summary" }).textContent).toBe(
      "Priya proposed November; Speaker 3 raised older laptops.",
    );
    expect(screen.getByText("Priya sends the plan to Speaker 3")).toBeTruthy();
    cleanup();

    // s3 merged into s2: its placeholders and its owner chip show Priya.
    setup(
      placeholderRecord({
        speakers: [
          { id: "s1", display_name: "You", provisional: false },
          { id: "s2", display_name: "Priya", provisional: false },
        ],
        merges: [{ source_id: "s3", target_id: "s2" }],
        turns: [turn("s1", 0, "Okay everyone is here", "mic"), turn("s2", 14, "I would push for November")],
      }),
    );
    expect(screen.getByText("Priya sends the plan to Priya")).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Summary" }).textContent).not.toContain("{s");
  });

  it("copies rendered names in rich text and Markdown", () => {
    const rec = placeholderRecord({ speakers: [...record().speakers.slice(0, 2), { id: "s3", display_name: "Daniel", provisional: false }] });
    const names = { s1: "You", s2: "Priya", s3: "Daniel" };
    const md = notesMarkdown(rec, names);
    expect(md).toContain("Priya proposed November; Daniel raised older laptops.");
    expect(md).toContain("- [ ] Priya sends the plan to Daniel (Daniel)");
    expect(notesHtml(rec, names)).toContain("Priya sends the plan to Daniel <em>(Daniel)</em>");
    expect(md + notesHtml(rec, names)).not.toContain("{s");
  });

  it("renders the list preview with current names", () => {
    expect(firstSummary(placeholderRecord())).toBe("Priya proposed November; Speaker 3 raised older laptops.");
  });

  it("saves edits with names turned back into placeholders", async () => {
    mocked.patchMeeting.mockResolvedValue({ ok: true });
    setup(placeholderRecord());
    const item = screen.getByText("Priya sends the plan to Speaker 3");
    item.textContent = "Priya and Speaker 3 send the plan to Maya";
    fireEvent.blur(item);
    await waitFor(() => expect(mocked.patchMeeting).toHaveBeenCalled());
    const sections = (mocked.patchMeeting.mock.calls[0][1] as { sections: api.NotesSection[] }).sections;
    const actions = sections.find((s) => s.id === "action_items")!;
    expect(actions.items[0].text).toBe("{s2} and {s3} send the plan to Maya");
    // Untouched sections keep their stored placeholders.
    expect(sections.find((s) => s.id === "summary")!.items[0].text).toBe("{s2} proposed November; {s3} raised older laptops.");
  });

  it("leaves an unchanged edit, typed text and old notes alone", () => {
    const names = { s1: "You", s2: "Priya", s3: "Speaker 3", s4: "Sam", s5: "Sam" };
    expect(storeNoteText("You and Priya asked Priyanka; Sam waits.", names)).toBe("You and {s2} asked Priyanka; Sam waits.");
    expect(renderNoteText("Plain text from an older draft {x}.", names)).toBe("Plain text from an older draft {x}.");
    expect(renderNoteText("{s9} joined.", names)).toBe("Speaker 9 joined.");
  });
});

describe("Your notes", () => {
  it("offers Add your notes instead of an empty heading and saves from the editor", async () => {
    mocked.patchMeeting.mockResolvedValue(record());
    setup(record({ notes: "" }));
    expect(screen.queryByText("Your notes")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add your notes" }));
    const box = screen.getByRole("textbox", { name: "Your notes" });
    expect(screen.getByText("Markdown works.")).toBeTruthy();
    fireEvent.change(box, { target: { value: "## Follow up\n- Ask support" } });
    fireEvent.click(screen.getByRole("button", { name: "Save notes" }));
    await waitFor(() => expect(mocked.patchMeeting).toHaveBeenCalledWith("m1", { notes: "## Follow up\n- Ask support" }));
  });

  it("renders Markdown as elements and never interprets HTML", () => {
    const { container } = setup(
      record({ notes: "## Plan\n- **Priya:** ship it\n<img src=x onerror=alert(1)> <b>raw</b>\n<script>bad()</script>" }),
    );
    const notes = container.querySelector(".notes-markdown")!;
    expect(notes.querySelector("h4")?.textContent).toBe("Plan");
    expect(notes.querySelector("li strong")?.textContent).toBe("Priya:");
    expect(notes.querySelector("img, script, b")).toBeNull();
    expect(notes.textContent).toContain("<b>raw</b>");
    expect(notes.textContent).toContain("<script>bad()</script>");
    expect(screen.getByRole("button", { name: "Edit your notes" })).toBeTruthy();
  });

  it("enables Copy notes for your own notes alone", () => {
    setup(record({ sections: [], notes_status: "none", profile_id: null, notes: "Ask support" }));
    expect((screen.getByRole("button", { name: /Copy notes/ }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("Don't draft notes", () => {
  function renderOff(rec: MeetingRecord) {
    const onOpenSettings = vi.fn();
    render(
      <MeetingDetail
        record={rec}
        state={READY_STATE}
        config={{ ...CONFIG, meeting_notes_mode: "off" }}
        subscribe={bus().subscribe}
        onBack={vi.fn()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onToast={vi.fn()}
        onNavigate={vi.fn()}
        onOpenSettings={onOpenSettings}
        onDeleted={vi.fn()}
      />,
    );
    return { onOpenSettings };
  }

  it("puts the Your notes card where Draft notes was", () => {
    const { onOpenSettings } = renderOff(record({ sections: [], notes_status: "none", profile_id: null, notes: "" }));
    fireEvent.click(screen.getByRole("tab", { name: "Notes" }));
    expect(screen.getByText("Add your own notes")).toBeTruthy();
    expect(screen.queryByText("Draft notes for this meeting")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Draft notes/ })).toBeNull();
    // Copy AI prompt sits beside Add notes, before it, as an equal choice.
    const card = screen.getByTestId("your-notes-empty");
    const pair = within(card).getAllByRole("button").map((b) => b.textContent);
    expect(pair).toEqual(["Copy AI prompt", "Add notes"]);
    const copy = within(card).getByRole("button", { name: "Copy AI prompt" });
    const add = within(card).getByRole("button", { name: "Add notes" });
    expect(copy.closest("div.flex")).toBe(add.closest("div.flex"));
    const line = screen.getByTestId("notes-drafting-off");
    expect(line.textContent).toContain("Notes drafting is off.");
    fireEvent.click(within(line).getByRole("button", { name: "Change in Meeting settings" }));
    expect(onOpenSettings).toHaveBeenCalled();
  });

  it("keeps drafted notes but offers no Redraft", () => {
    renderOff(record({ drafted_with: { provider: "local", model: "gemma4-e2b-instruct" } }));
    expect(screen.getByText("Ship in November with a fallback.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Redraft" })).toBeNull();
  });
});

describe("Compact speaker row", () => {
  const many = () =>
    record({
      speakers: [
        { id: "s1", display_name: "You", provisional: false },
        { id: "s2", display_name: "Priya", provisional: false },
        { id: "s3", display_name: "Jordan Lee", provisional: false },
        { id: "s4", display_name: null, provisional: false },
        { id: "s5", display_name: null, provisional: false },
      ],
      turns: [
        turn("s1", 0, "Okay everyone is here", "mic"),
        turn("s2", 14, "I would push for November"),
        turn("s3", 29, "On older laptops it times out"),
        turn("s4", 44, "How many people"),
        turn("s5", 58, "Right yeah"),
      ],
    });

  it("collapses five speakers into avatars that open the speaker card", async () => {
    setup(many());
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    const group = screen.getByRole("group", { name: "Speakers" });
    expect(within(group).getByRole("button", { name: "Jordan Lee" }).textContent).toBe("JL");
    expect(within(group).getByRole("button", { name: "Speaker 4" }).textContent).toBe("4");
    // Same as a chip: the avatar opens the card, whose Filter filters.
    fireEvent.click(within(group).getByRole("button", { name: "Priya" }));
    const card = await screen.findByRole("dialog", { name: "Priya" });
    fireEvent.click(within(card).getByRole("button", { name: "Show only their turns" }));
    expect(within(screen.getByTestId("meeting-turns")).queryByText("Okay everyone is here")).toBeNull();
    expect(within(group).getByRole("button", { name: "Priya, showing only their turns" })).toBeTruthy();
  });

  it("shows the named chips for renaming", async () => {
    setup(many());
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    const toggle = screen.getByRole("button", { name: "Show names" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(screen.getAllByRole("button", { name: /^Speaker 4/ })[0]);
    expect(await screen.findByRole("dialog", { name: "Speaker 4" })).toBeTruthy();
  });

  it("keeps four speakers as chips", () => {
    setup();
    fireEvent.click(screen.getByRole("tab", { name: "Transcript" }));
    expect(screen.queryByRole("button", { name: "Show names" })).toBeNull();
  });
});


describe("Notes profile menu", () => {
  it("offers Edit style in place and Enhancement as the exception", async () => {
    mocked.getNotesProfiles.mockResolvedValue(PROFILES as never);
    const onNavigate = vi.fn();
    render(
      <MeetingDetail
        record={record()}
        state={READY_STATE}
        config={CONFIG}
        editor={{ onConfigChange: vi.fn(), send: () => true, connected: true }}
        subscribe={bus().subscribe}
        onBack={vi.fn()}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onToast={vi.fn()}
        onNavigate={onNavigate}
        onOpenSettings={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { name: /^Meeting notes/ }));
    const menu = screen.getByRole("menu", { name: "Draft notes with" });
    expect(within(menu).getByRole("menuitem", { name: /Edit style/ })).toBeTruthy();
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Create or manage profiles in Enhancement" }));
    expect(onNavigate).toHaveBeenCalledWith("enhancement");
  });
});
