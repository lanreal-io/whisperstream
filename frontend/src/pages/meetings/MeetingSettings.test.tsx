import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AppConfig } from "../../lib/api/config";
import * as api from "../../lib/api/meetings";
import { MeetingSettings } from "./MeetingSettings";

vi.mock("../../lib/api/meetings", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../lib/api/meetings")>();
  return {
    ...original,
    getNotesProfiles: vi.fn(),
    computerAudioPermissionAction: vi.fn(),
    getMeetingAudioStorage: vi.fn(),
    deleteAllMeetingAudio: vi.fn(),
  };
});

const mocked = vi.mocked(api);

const CONFIG = {
  push_to_talk_shortcut: "right shift",
  toggle_shortcut: "ctrl+space",
  paste_last_shortcut: "",
  paste_last_original_shortcut: "",
  profile_hotkeys: {},
  audio_input_device_label: "Jabra Evolve2 65",
  transcript_retention_days: 7,
  meeting_auto_draft_notes: true,
  meeting_capture_mic: true,
  meeting_capture_computer: true,
  meeting_keep_audio: true,
  meeting_shortcut: "",
  profiles: [
    { id: "chat", name: "Chat", prompt: "" },
    { id: "meeting", name: "Meeting notes", prompt: "Write clear, neutral meeting notes." },
    { id: "detailed", name: "Meeting notes (detailed)", prompt: "Cover every decision." },
  ],
  default_profile_id: "chat",
  power_mode_map: {},
  site_map: {},
} as unknown as AppConfig;

const PROFILES = {
  default_id: "meeting",
  profiles: [
    { id: "meeting", name: "Meeting notes", kind: "local" as const, provider: "local", model: "gemma", usable: true },
    { id: "detailed", name: "Meeting notes (detailed)", kind: "cloud" as const, provider: "gemini", model: "gemini-2.5-flash", usable: true },
  ],
};

function renderSettings(
  config: Partial<AppConfig> = {},
  extra: { computerAudioAvailable?: boolean; computerAudioPermission?: string; platform?: "mac" | "windows" } = {},
) {
  const onConfigChange = vi.fn();
  const onNavigate = vi.fn();
  const send = vi.fn(() => true);
  render(
    <MeetingSettings
      config={{ ...CONFIG, ...config }}
      onConfigChange={onConfigChange}
      onBack={vi.fn()}
      onNavigate={onNavigate}
      send={send}
      subscribe={() => () => {}}
      connected
      computerAudioAvailable={extra.computerAudioAvailable ?? true}
      computerAudioPermission={extra.computerAudioPermission ?? null}
      platform={extra.platform}
    />,
  );
  return { onConfigChange, onNavigate, send };
}

beforeEach(() => {
  mocked.getNotesProfiles.mockResolvedValue(PROFILES);
  mocked.getMeetingAudioStorage.mockResolvedValue({ bytes: 4.2 * 1024 ** 3, meetings: 18 });
  mocked.deleteAllMeetingAudio.mockResolvedValue({ deleted: 18 });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("MeetingSettings", () => {
  it("shows the four groups from the prototype", () => {
    renderSettings();
    for (const name of ["Notes", "Capture", "Storage", "Shortcut"]) {
      expect(screen.getByRole("region", { name })).toBeInTheDocument();
    }
    expect(screen.getByText("Jabra Evolve2 65")).toBeInTheDocument();
  });

  it("saves each toggle to its config key", () => {
    const { onConfigChange } = renderSettings();
    fireEvent.click(screen.getByRole("switch", { name: "Draft meeting notes automatically" }));
    fireEvent.click(screen.getByRole("switch", { name: "Microphone" }));
    fireEvent.click(screen.getByRole("switch", { name: "Computer audio" }));
    expect(onConfigChange.mock.calls.map((c) => c[0])).toEqual([
      { meeting_auto_draft_notes: false },
      { meeting_capture_mic: false },
      { meeting_capture_computer: false },
    ]);
  });

  it("maps the audio picker onto keep_audio and the retention window", () => {
    const { onConfigChange } = renderSettings({ meeting_keep_audio: true, meeting_audio_retention_days: 0 });
    const trigger = screen.getByRole("button", { name: /Keep meeting audio/ });
    expect(trigger.textContent).toContain("Forever");
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("option", { name: /90 days/ }));
    fireEvent.click(screen.getByRole("button", { name: /Keep meeting audio/ }));
    fireEvent.click(screen.getByRole("option", { name: /Delete after processing/ }));
    expect(onConfigChange.mock.calls.map((c) => c[0])).toEqual([
      { meeting_keep_audio: true, meeting_audio_retention_days: 90 },
      { meeting_keep_audio: false, meeting_audio_retention_days: 0 },
    ]);
  });

  it("shows Delete after processing when keep_audio is off", () => {
    renderSettings({ meeting_keep_audio: false, meeting_audio_retention_days: 90 });
    expect(screen.getByRole("button", { name: /Keep meeting audio/ }).textContent).toContain("Delete after processing");
  });

  it("shows audio usage and deletes all audio after confirming", async () => {
    renderSettings();
    expect(await screen.findByText(/4\.2 GB · 18 meetings/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete all audio" }));
    const dialog = screen.getByRole("dialog", { name: "Delete all meeting audio?" });
    expect(dialog.textContent).toContain("You won't be able to play back 18 meetings. Their transcripts and notes stay.");
    mocked.getMeetingAudioStorage.mockResolvedValue({ bytes: 0, meetings: 0 });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete all audio" }));
    await waitFor(() => expect(mocked.deleteAllMeetingAudio).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("No meeting audio stored.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete all audio" })).toBeDisabled();
  });

  it("picks the notes profile with its Local or Cloud badge", async () => {
    const { onConfigChange, onNavigate } = renderSettings();
    const trigger = await screen.findByRole("button", { name: "Notes profile, Meeting notes" });
    expect(within(trigger).getByText("Local")).toBeInTheDocument();
    fireEvent.click(trigger);
    const menu = screen.getByRole("menu", { name: "Draft notes with" });
    fireEvent.click(within(menu).getByRole("menuitemradio", { name: /Meeting notes \(detailed\)/ }));
    expect(onConfigChange).toHaveBeenCalledWith({ meeting_notes_profile_id: "detailed" });

    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("menuitem", { name: /Create or manage profiles in Enhancement/ }));
    expect(onNavigate).toHaveBeenCalledWith("enhancement");
  });

  it("opens the style editor from the profile menu", async () => {
    renderSettings({ meeting_notes_profile_id: "detailed" });
    fireEvent.click(await screen.findByRole("button", { name: "Notes profile, Meeting notes (detailed)" }));
    const edit = screen.getByRole("menuitem", { name: /Edit style/ });
    expect(edit).toHaveTextContent("Change how Meeting notes (detailed) writes notes.");
    fireEvent.click(edit);
    expect(screen.queryByRole("menu", { name: "Draft notes with" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Edit Meeting notes (detailed)" })).toBeInTheDocument();
  });

  it("edits the selected notes profile's style in place", async () => {
    const { onConfigChange, onNavigate } = renderSettings({ meeting_notes_profile_id: "detailed" });
    fireEvent.click(await screen.findByRole("button", { name: "Edit Meeting notes (detailed)" }));

    const dialog = screen.getByRole("dialog", { name: "Edit Meeting notes (detailed)" });
    expect(within(dialog).getByText("Notes style")).toBeInTheDocument();
    expect(within(dialog).queryByText("Cleanup prompt")).toBeNull();
    expect(within(dialog).queryByText("Try it")).toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Meeting notes (detailed) notes style"), {
      target: { value: "Cover every decision in one line." },
    });
    const patch = onConfigChange.mock.calls.at(-1)?.[0] as Partial<AppConfig>;
    expect(patch.profiles?.find((p) => p.id === "detailed")?.prompt).toBe("Cover every decision in one line.");
    expect(patch.profiles?.find((p) => p.id === "meeting")?.prompt).toBe("Write clear, neutral meeting notes.");

    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it("shows profile names from the live config", async () => {
    renderSettings({
      profiles: [{ id: "meeting", name: "Team notes", prompt: "" }],
    } as Partial<AppConfig>);
    expect(await screen.findByRole("button", { name: "Notes profile, Team notes" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit Team notes" })).toBeEnabled();
  });

  it("no longer ties meetings to transcript retention", () => {
    renderSettings({ transcript_retention_days: 7 });
    expect(screen.queryByText(/transcript retention/)).not.toBeInTheDocument();
    expect(screen.getByText(/Transcripts and notes stay until you delete them\./)).toBeInTheDocument();
  });

  it("disables computer audio when the output device can't be captured", () => {
    renderSettings({}, { computerAudioAvailable: false });
    const toggle = screen.getByRole("switch", { name: "Computer audio" });
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAttribute("aria-checked", "false");
    expect(screen.getByText("Not available from your current output device.")).toBeInTheDocument();
  });

  it("captures the meeting shortcut and flags a duplicate", () => {
    const { send } = renderSettings({ meeting_shortcut: "ctrl+space" });
    expect(screen.getByText("This key is already used by another shortcut.")).toBeInTheDocument();
    const row = screen.getByRole("region", { name: "Shortcut" });
    fireEvent.click(within(row).getAllByRole("button")[0]);
    expect(send).toHaveBeenCalledWith({ type: "shortcut.capture.start", target: "meeting" });
  });
});


describe("Mac computer audio permission", () => {
  const outcome = (status: api.ComputerAudioPermissionOutcome["status"]) => ({
    kind: "system-audio" as const, action: "request" as const, status, before: "not-determined", after: "granted", failure: null,
  });

  it("shows nothing on Windows or once allowed", () => {
    renderSettings({}, { computerAudioPermission: "not-required" });
    expect(screen.queryByTestId("computer-audio-access")).toBeNull();
    cleanup();
    renderSettings({}, { computerAudioPermission: "granted", platform: "mac" });
    expect(screen.queryByTestId("computer-audio-access")).toBeNull();
  });

  it("asks macOS for access before the first meeting", async () => {
    mocked.computerAudioPermissionAction.mockResolvedValue(outcome("completed"));
    renderSettings({}, { computerAudioPermission: "not-determined", platform: "mac" });
    const row = screen.getByTestId("computer-audio-access");
    expect(row.textContent).toContain("Allow computer audio recording");
    fireEvent.click(within(row).getByRole("button", { name: "Allow access" }));
    expect(mocked.computerAudioPermissionAction).toHaveBeenCalledWith("request");
    expect(await within(row).findByRole("button", { name: "Allow access" })).toBeTruthy();
  });

  it("sends a denied permission to System Settings and explains failures", async () => {
    mocked.computerAudioPermissionAction.mockResolvedValue({ ...outcome("failed"), action: "open-settings", failure: "native-error" });
    renderSettings({}, { computerAudioPermission: "denied", platform: "mac" });
    const row = screen.getByTestId("computer-audio-access");
    expect(row.textContent).toContain("System Audio Recording Only");
    fireEvent.click(within(row).getByRole("button", { name: "Open System Settings" }));
    expect(mocked.computerAudioPermissionAction).toHaveBeenCalledWith("open-settings");
    expect(await within(row).findByText("Couldn't open System Settings. Open it from the Apple menu.")).toBeTruthy();
  });

  it("hides the prompt when computer audio is off, and names the macOS requirement", () => {
    renderSettings({ meeting_capture_computer: false }, { computerAudioPermission: "denied", platform: "mac" });
    expect(screen.queryByTestId("computer-audio-access")).toBeNull();
    cleanup();
    renderSettings({}, { computerAudioAvailable: false, computerAudioPermission: "unsupported", platform: "mac" });
    expect(screen.getByText("Needs macOS 14.2 or later.")).toBeTruthy();
    expect(screen.queryByTestId("computer-audio-access")).toBeNull();
  });

  it("uses no em dashes in the new copy", () => {
    renderSettings({}, { computerAudioPermission: "unknown", platform: "mac" });
    expect(screen.getByTestId("computer-audio-access").textContent).not.toContain("—");
  });
});

describe("When a meeting starts", () => {
  it("defaults to Ask first and saves Do nothing directly with its helper", () => {
    const { onConfigChange } = renderSettings();
    const group = screen.getByRole("group", { name: "When a meeting starts" });
    expect(within(group).getByRole("button", { name: "Ask first" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(group).getByRole("button", { name: "Do nothing" }));
    expect(onConfigChange).toHaveBeenCalledWith({ meeting_detection_mode: "off" });
  });

  it("shows the Do nothing helper", () => {
    renderSettings({ meeting_detection_mode: "off" });
    expect(screen.getByText("Start meetings yourself from the tray or your meeting shortcut.")).toBeInTheDocument();
  });

  it("saves Record automatically only after Turn on", () => {
    const { onConfigChange } = renderSettings();
    const group = screen.getByRole("group", { name: "When a meeting starts" });
    fireEvent.click(within(group).getByRole("button", { name: "Record automatically" }));
    expect(screen.getByRole("dialog", { name: "Record meetings automatically?" })).toBeInTheDocument();
    expect(onConfigChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(onConfigChange).toHaveBeenCalledWith({ meeting_detection_mode: "auto" });
  });

  it("Cancel keeps the previous mode", () => {
    const { onConfigChange } = renderSettings();
    fireEvent.click(screen.getByRole("button", { name: "Record automatically" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onConfigChange).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
