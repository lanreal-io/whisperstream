import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../lib/api/meetings";
import type { MeetingRecord, MeetingStateSnapshot } from "../../lib/api/meetings";
import * as systemApi from "../../lib/api/system";
import { LiveMeeting } from "./LiveMeeting";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return { ...original, getMeeting: vi.fn(), computerAudioPermissionAction: vi.fn(), switchMeetingMicrophone: vi.fn() };
});
vi.mock("../../lib/api/system", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/system")>();
  return { ...original, getDevices: vi.fn() };
});

const mocked = vi.mocked(api);

const STATE: MeetingStateSnapshot = {
  available: true,
  unavailable_reason: null,
  computer_audio_available: true,
  computer_audio_permission: "unknown",
  phase: "recording",
  meeting_id: "m1",
  elapsed_s: 30,
  mic: "active",
  computer: "active",
  computer_audio_silent_suspect: false,
  processing: null,
};

function renderLive(state: Partial<MeetingStateSnapshot> = {}) {
  render(
    <LiveMeeting
      meetingId="m1"
      state={{ ...STATE, ...state }}
      elapsed={30}
      micLabel="Built-in microphone"
      subscribe={() => () => {}}
      onEnd={vi.fn()}
      onToast={vi.fn()}
    />,
  );
}

beforeEach(() => {
  mocked.getMeeting.mockResolvedValue({ id: "m1", title: "", turns: [], speakers: [], notes: "" } as unknown as MeetingRecord);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("LiveMeeting silent computer audio hint", () => {
  it("stays hidden while computer audio is not suspected silent", () => {
    renderLive();
    expect(screen.queryByTestId("computer-audio-silent-hint")).not.toBeInTheDocument();
  });

  it("shows a gentle hint that opens System Settings", async () => {
    mocked.computerAudioPermissionAction.mockResolvedValue({
      kind: "system-audio", action: "open-settings", status: "completed", before: "unknown", after: "unknown", failure: null,
    });
    renderLive({ computer_audio_silent_suspect: true });
    const hint = screen.getByTestId("computer-audio-silent-hint");
    expect(hint).toHaveTextContent(
      "Computer audio has been silent. If you can hear the call, allow Whisperstream under System Audio Recording Only.",
    );
    expect(hint.textContent).not.toContain("—");
    // Recording status is untouched: the hint is not an error.
    expect(screen.queryByText("Not recording")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open System Settings" }));
    await waitFor(() => expect(mocked.computerAudioPermissionAction).toHaveBeenCalledWith("open-settings"));
  });

  it("says when System Settings could not be opened", async () => {
    mocked.computerAudioPermissionAction.mockResolvedValue({
      kind: "system-audio", action: "open-settings", status: "failed", before: "unknown", after: "unknown", failure: "native-error",
    });
    renderLive({ computer_audio_silent_suspect: true });
    fireEvent.click(screen.getByRole("button", { name: "Open System Settings" }));
    expect(await screen.findByText("Couldn't open System Settings. Open it from the Apple menu.")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------- live speakers

type Handler = (event: import("../../lib/socket/events").AppEvent) => void;

function renderSubscribed() {
  const handlers: Handler[] = [];
  render(
    <LiveMeeting
      meetingId="m1"
      state={STATE}
      elapsed={30}
      micLabel="Built-in microphone"
      subscribe={(handler) => {
        handlers.push(handler);
        return () => undefined;
      }}
      onEnd={vi.fn()}
      onToast={vi.fn()}
    />,
  );
  return (event: Parameters<Handler>[0]) => act(() => handlers.forEach((h) => h(event)));
}

const word = (text: string, start: number) => ({ text, start, end: start + 0.4, channel: "mic" });
const MIC_TURNS = [
  { speaker_id: "mic", start: 0, end: 2.4, words: [word("Morning", 0), word("all", 1), word("Hi", 2)] },
  { speaker_id: "mic", start: 40, end: 40.4, words: [word("newest", 40)] },
];

function recordWith(live_speakers?: unknown) {
  return { id: "m1", title: "", turns: MIC_TURNS, speakers: [], notes: "", state: "recording", live_speakers } as unknown as MeetingRecord;
}

describe("LiveMeeting streamed speakers", () => {
  it("labels identified words and shows the newest stretch as not identified yet", async () => {
    mocked.getMeeting.mockResolvedValue(
      recordWith({ streaming: true, version: 2, spans: [{ speaker_id: "s1", channel: "mic", start: 0, end: 1.5 }, { speaker_id: "s2", channel: "mic", start: 1.5, end: 3 }] }),
    );
    renderSubscribed();
    expect(await screen.findByTestId("turn-not-identified")).toHaveTextContent("Not identified yet");
    expect(screen.getByTestId("turn-not-identified")).toHaveTextContent("Microphone");
    expect(screen.getAllByRole("button", { name: /Speaker 1/ }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: /Speaker 2/ }).length).toBeGreaterThan(0);
    // The channel is not a person: no chip and nothing to rename.
    expect(screen.queryByRole("button", { name: /Speaker 3/ })).not.toBeInTheDocument();
    // The delay note is only for the empty transcript; lines carry it from here.
    expect(screen.queryByText(/transcript appears about 20 seconds behind/)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("—");
  });

  it("explains both delays only while the transcript is empty", async () => {
    mocked.getMeeting.mockResolvedValue({ ...recordWith({ streaming: true, version: 0, spans: [] }), turns: [] } as MeetingRecord);
    renderSubscribed();
    expect(await screen.findByText(/The transcript appears about 20 seconds behind the conversation, and speakers are named about 30 seconds behind\./)).toBeInTheDocument();
    expect(screen.queryByText(/Dictation still works/)).not.toBeInTheDocument();
  });

  it("keeps channel labels when no stream runs", async () => {
    mocked.getMeeting.mockResolvedValue(recordWith({ streaming: false, version: 0, spans: [] }));
    renderSubscribed();
    expect((await screen.findAllByRole("button", { name: /Speaker 1/ })).length).toBeGreaterThan(0);
    expect(screen.queryByTestId("turn-not-identified")).not.toBeInTheDocument();
    expect(screen.queryByText(/transcript appears about 20 seconds behind/)).not.toBeInTheDocument();
  });

  it("applies streamed speakers from events and ignores older snapshots", async () => {
    mocked.getMeeting.mockResolvedValue(recordWith({ streaming: true, version: 1, spans: [] }));
    const emit = renderSubscribed();
    // Streaming, nothing reported yet: everything is not identified yet.
    expect(await screen.findByTestId("turn-not-identified")).toBeInTheDocument();
    emit({ type: "meeting.speakers", meeting_id: "m1", streaming: true, version: 3, spans: [{ speaker_id: "s1", channel: "mic", start: 0, end: 3 }] });
    expect((await screen.findAllByRole("button", { name: /Speaker 1/ })).length).toBeGreaterThan(0);
    emit({ type: "meeting.speakers", meeting_id: "m1", streaming: true, version: 2, spans: [] });
    expect(screen.getAllByRole("button", { name: /Speaker 1/ }).length).toBeGreaterThan(0);
    emit({ type: "meeting.speakers", meeting_id: "other", streaming: false, version: 9, spans: [] });
    expect(screen.getByTestId("turn-not-identified")).toBeInTheDocument();
  });
});

describe("LiveMeeting speaker model", () => {
  it("says the speaker model is downloading and heads lines with their source only", async () => {
    mocked.getMeeting.mockResolvedValue(recordWith({ streaming: true, version: 1, spans: [], speaker_model: "downloading" }));
    const emit = renderSubscribed();
    expect(
      await screen.findByText("Downloading the speaker model. Speakers are named once it finishes."),
    ).toBeInTheDocument();
    const heading = (await screen.findAllByTestId("turn-not-identified"))[0];
    expect(heading.textContent).not.toContain("Not identified yet");
    expect(screen.queryByRole("button", { name: /Speaker 1/ })).not.toBeInTheDocument();
    // Ready: the banner goes and the usual headings return.
    emit({ type: "meeting.speakers", meeting_id: "m1", streaming: true, version: 2, spans: [], speaker_model: "ready" });
    await waitFor(() => expect(screen.queryByText(/Downloading the speaker model/)).not.toBeInTheDocument());
    expect(screen.getAllByTestId("turn-not-identified")[0].textContent).toContain("Not identified yet");
  });

  it("says the speaker model couldn't download and keeps channel speakers", async () => {
    mocked.getMeeting.mockResolvedValue(recordWith({ streaming: false, version: 2, spans: [], speaker_model: "unavailable" }));
    renderSubscribed();
    expect(
      await screen.findByText(
        "Couldn't download the speaker model, so speakers won't be named during this meeting. Whisperstream tries again when the meeting ends.",
      ),
    ).toBeInTheDocument();
    expect((await screen.findAllByRole("button", { name: /Speaker 1/ })).length).toBeGreaterThan(0);
    expect(screen.queryByTestId("turn-not-identified")).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("—");
  });
});

describe("LiveMeeting layout and following", () => {
  function scrollRegion() {
    const el = screen.getByTestId("live-transcript-scroll");
    let top = 0;
    const metrics = { scrollHeight: 1000, clientHeight: 300 };
    Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => metrics.scrollHeight });
    Object.defineProperty(el, "clientHeight", { configurable: true, get: () => metrics.clientHeight });
    Object.defineProperty(el, "scrollTop", { configurable: true, get: () => top, set: (v: number) => { top = Math.min(v, metrics.scrollHeight - metrics.clientHeight); } });
    return { el, metrics, get top() { return top; }, scrollTo(v: number) { top = v; fireEvent.scroll(el); } };
  }

  it("keeps the note composer outside the transcript's scroll region", async () => {
    renderSubscribed();
    const region = await screen.findByTestId("live-transcript-scroll");
    const composer = screen.getByTestId("live-note-composer");
    expect(region.contains(composer)).toBe(false);
    expect(region).toContainElement(screen.getByTestId("meeting-turns"));
  });

  it("follows new lines at the bottom, stops when scrolled up and resumes at the bottom", async () => {
    mocked.getMeeting.mockResolvedValue(recordWith());
    const emit = renderSubscribed();
    await screen.findByText(/newest/);
    const region = scrollRegion();
    const more = (start: number) =>
      emit({ type: "meeting.transcript", meeting_id: "m1", turns: [{ speaker_id: "mic", start, end: start + 0.4, words: [word(`w${start}`, start)] }] });

    region.scrollTo(700); // at the bottom
    region.metrics.scrollHeight = 1100;
    more(50);
    expect(region.top).toBe(800);

    region.scrollTo(200); // reading earlier lines
    region.metrics.scrollHeight = 1200;
    more(60);
    expect(region.top).toBe(200);

    region.scrollTo(900); // back at the bottom
    region.metrics.scrollHeight = 1300;
    more(70);
    expect(region.top).toBe(1000);
  });
});

describe("LiveMeeting capture sources in the top bar", () => {
  it("names each source with its device and status", () => {
    renderLive();
    expect(screen.getByRole("img", { name: "Microphone, Built-in microphone, recording" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Computer audio, recording" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "" }).textContent ?? "").toBe("");
  });

  it("marks problems and announces them", () => {
    renderLive({ mic: "failed", computer: "disabled", computer_audio_silent_suspect: false });
    expect(screen.getByRole("img", { name: "Microphone, Built-in microphone, not recording" })).toHaveAttribute("data-tone", "bad");
    expect(screen.getByRole("img", { name: "Computer audio, off" })).toHaveAttribute("data-tone", "off");
    expect(screen.getAllByRole("status").some((s) => s.textContent === "Microphone, Built-in microphone, not recording")).toBe(true);
  });

  it("shows silent computer audio as a warning, not an error", () => {
    renderLive({ computer_audio_silent_suspect: true });
    expect(screen.getByRole("img", { name: "Computer audio, silent" })).toHaveAttribute("data-tone", "warn");
  });
});


describe("LiveMeeting microphone switch", () => {
  const devices = [
    { id: "1", name: "Built-in microphone", channels: 1, sample_rate: 48000, is_default: true },
    { id: "2", name: "USB Mic", channels: 1, sample_rate: 48000, is_default: false },
  ];

  function renderWithMic(onSaved = vi.fn().mockResolvedValue(undefined), onToast = vi.fn()) {
    render(
      <LiveMeeting
        meetingId="m1"
        state={STATE}
        elapsed={30}
        micLabel="Built-in microphone"
        mic={{ value: "Built-in microphone", selectionMode: undefined, onSaved }}
        subscribe={() => () => {}}
        onEnd={vi.fn()}
        onToast={onToast}
      />,
    );
    return { onSaved, onToast };
  }

  beforeEach(() => {
    vi.mocked(systemApi.getDevices).mockResolvedValue(devices);
  });

  it("switches the meeting, then saves the app's microphone", async () => {
    mocked.switchMeetingMicrophone.mockResolvedValue(STATE);
    const { onSaved, onToast } = renderWithMic();
    fireEvent.click(screen.getByRole("button", { name: "Microphone, Built-in microphone, recording. Change microphone" }));
    const menu = await screen.findByRole("menu", { name: "Microphone" });
    const current = await screen.findByRole("menuitemradio", { name: /Built-in microphone/ });
    expect(current).toHaveAttribute("aria-checked", "true");
    await waitFor(() => expect(current).toHaveFocus());
    expect(menu).toHaveTextContent("Dictation also switches to this microphone.");
    fireEvent.click(screen.getByRole("menuitemradio", { name: /USB Mic/ }));
    await waitFor(() => expect(mocked.switchMeetingMicrophone).toHaveBeenCalledWith("USB Mic"));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith({ audio_input_device: "USB Mic" }));
    expect(onToast).toHaveBeenCalledWith({ message: "Recording with USB Mic" });
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Microphone" })).not.toBeInTheDocument());
  });

  it("keeps the old microphone and the setting when the switch fails", async () => {
    mocked.switchMeetingMicrophone.mockRejectedValue(new api.MeetingApiError(503, "microphone_switch_failed"));
    const { onSaved } = renderWithMic();
    fireEvent.click(screen.getByRole("button", { name: /Change microphone/ }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /USB Mic/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't open USB Mic. Still recording with Built-in microphone.");
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.getByRole("menu", { name: "Microphone" })).toBeInTheDocument();
  });

  it("chooses the system default as an empty device", async () => {
    mocked.switchMeetingMicrophone.mockResolvedValue(STATE);
    const { onSaved } = renderWithMic();
    fireEvent.click(screen.getByRole("button", { name: /Change microphone/ }));
    fireEvent.click(await screen.findByRole("menuitemradio", { name: /System default/ }));
    await waitFor(() => expect(mocked.switchMeetingMicrophone).toHaveBeenCalledWith(""));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith({ audio_input_device: "" }));
  });

  it("offers no picker when the meeting doesn't record the microphone", () => {
    render(
      <LiveMeeting
        meetingId="m1"
        state={{ ...STATE, mic: "disabled" }}
        elapsed={30}
        micLabel="Built-in microphone"
        mic={{ value: "", selectionMode: undefined, onSaved: vi.fn() }}
        subscribe={() => () => {}}
        onEnd={vi.fn()}
        onToast={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /Change microphone/ })).toBeNull();
    expect(screen.getByRole("img", { name: "Microphone, off" })).toBeInTheDocument();
  });
});
