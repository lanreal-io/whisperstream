import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { StartMeetingDialog } from "./StartMeetingDialog";

function renderDialog(reason?: "output-device" | "macos-version" | "permission") {
  const onOpenSoundSettings = vi.fn();
  const onStart = vi.fn();
  render(
    <StartMeetingDialog
      open
      micLabel="MacBook Pro Microphone"
      initialMic
      initialComputer
      initialKeepAudio
      computerAudioUnavailable
      computerAudioUnavailableReason={reason}
      showConsent={false}
      onStart={onStart}
      onOpenSoundSettings={onOpenSoundSettings}
      onCancel={vi.fn()}
    />,
  );
  return { onOpenSoundSettings, onStart };
}

afterEach(cleanup);

describe("StartMeetingDialog unavailable computer audio", () => {
  it("keeps the Windows output-device wording by default", () => {
    renderDialog();
    expect(screen.getByText("Not available from your current output device.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open sound settings" })).toBeTruthy();
  });

  it("names the macOS version and offers no settings button", () => {
    renderDialog("macos-version");
    expect(screen.getByText("Needs macOS 14.2 or later.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /settings/i })).toBeNull();
    expect(screen.queryByText(/Windows/)).toBeNull();
  });

  it("sends a denied Mac permission to System Settings", () => {
    const { onOpenSoundSettings, onStart } = renderDialog("permission");
    expect(screen.getByText("Not allowed in System Settings.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open System Settings" }));
    expect(onOpenSoundSettings).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Record mic only" }));
    expect(onStart).toHaveBeenCalledWith(expect.objectContaining({ mic: true, computer: false }));
  });
});

describe("StartMeetingDialog under the meeting-notes notice", () => {
  function renderCovered(covered: boolean) {
    const onCancel = vi.fn();
    render(
      <StartMeetingDialog
        open
        micLabel="Studio Mic"
        initialMic
        initialComputer
        initialKeepAudio
        computerAudioUnavailable={false}
        showConsent={false}
        covered={covered}
        onStart={vi.fn()}
        onOpenSoundSettings={vi.fn()}
        onCancel={onCancel}
      />,
    );
    return { onCancel };
  }

  it("leaves Escape to the notice while covered", () => {
    const { onCancel } = renderCovered(true);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("closes on Escape when nothing covers it", () => {
    const { onCancel } = renderCovered(false);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
