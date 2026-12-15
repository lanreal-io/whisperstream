import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cancelDownload, startSttQualityUpdate, type SttQualityUpdate } from "../lib/api/models";
import { MODEL_QUALITY_UPDATE_ID, qualityUpdateLinkLabel } from "../lib/modelQualityUpdate";
import type { AppEvent } from "../lib/socket/events";
import { ModelQualityUpdateHost } from "./ModelQualityUpdateHost";

vi.mock("../lib/api/models", () => ({
  cancelDownload: vi.fn(async () => ({ status: "cancelled" })),
  startSttQualityUpdate: vi.fn(async () => {}),
}));

const LARGE: SttQualityUpdate = { id: "cohere-transcribe-2-int8", download_bytes: 3_140_000_000 };
const NANO: SttQualityUpdate = { id: "cohere-transcribe-2-nano-int8", download_bytes: 690_000_000 };

let emit: (event: AppEvent) => void;
beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

function setup(updates: SttQualityUpdate[], configuredId = updates[0].id, overrides = {}) {
  const handlers = new Set<(event: AppEvent) => void>();
  emit = (event) => act(() => handlers.forEach((handler) => handler(event)));
  const props = {
    state: { updates, configuredId }, due: true, gatesClear: true, openRequest: 0,
    subscribe: (handler: (event: AppEvent) => void) => {
      handlers.add(handler);
      return () => { handlers.delete(handler); };
    },
    onShow: vi.fn(), onResolveOffer: vi.fn(), onSettled: vi.fn(), ...overrides,
  };
  return { props, ...render(<ModelQualityUpdateHost {...props} />) };
}

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const event = (type: string, rest = {}) => ({ type, kind: "stt_quality_update", ...rest }) as AppEvent;

describe("model quality update", () => {
  it("waits for the launch gates, then stays open when dictation starts", () => {
    const { props, rerender } = setup([LARGE], LARGE.id, { gatesClear: false });
    expect(screen.queryByRole("dialog")).toBeNull();
    rerender(<ModelQualityUpdateHost {...props} gatesClear />);
    expect(screen.getByRole("dialog", { name: "Update available for Cohere Transcribe 2" })).toBeTruthy();
    expect(props.onShow).toHaveBeenCalled();
    rerender(<ModelQualityUpdateHost {...props} gatesClear={false} due={false} />);
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("focuses Not now, which settles the notice until Home opens it again", () => {
    const { props, rerender } = setup([LARGE]);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Not now" }));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(props.onResolveOffer).toHaveBeenCalledWith(MODEL_QUALITY_UPDATE_ID);
    expect(startSttQualityUpdate).not.toHaveBeenCalled();
    rerender(<ModelQualityUpdateHost {...props} due={false} />);
    expect(screen.queryByRole("dialog")).toBeNull();
    rerender(<ModelQualityUpdateHost {...props} due={false} openRequest={1} />);
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("downloads, installs and confirms the model in use", () => {
    const { props } = setup([LARGE]);
    expect(screen.getByText("About 3.1 GB. You can keep dictating while it downloads.")).toBeTruthy();
    click("Download update");
    expect(startSttQualityUpdate).toHaveBeenCalledWith([LARGE.id]);
    emit({ type: "download.complete" } as AppEvent); // another download's event
    expect(screen.getByRole("dialog", { name: "Updating Cohere Transcribe 2" })).toBeTruthy();
    emit(event("download.progress", { downloaded: 10, total: 10, speed_bps: 0 }));
    expect(screen.getByText("Dictation may pause for a moment.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveProperty("disabled", true);
    emit(event("download.complete"));
    expect(screen.getByText("Your next dictation will use the updated model.")).toBeTruthy();
    expect(props.onSettled).toHaveBeenCalled();
    click("Done");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("updates only the chosen models", () => {
    setup([LARGE, NANO]);
    expect(screen.getByText("About 3.8 GB in total. You can keep dictating while they download.")).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: /^Cohere Transcribe 2In use/ }));
    expect(screen.getByText("About 690 MB in total. You can keep dictating while it downloads.")).toBeTruthy();
    click("Download update");
    expect(startSttQualityUpdate).toHaveBeenCalledWith([NANO.id]);
    expect(screen.getByText("This won't affect the model you're using.")).toBeTruthy();
  });

  it("requires a choice when both are unselected", () => {
    setup([LARGE, NANO]);
    screen.getAllByRole("checkbox").forEach((box) => fireEvent.click(box));
    expect(screen.getByText("Choose at least one model to update.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Download update" })).toHaveProperty("disabled", true);
  });

  it("returns to the notice after a cancel", () => {
    const { props } = setup([NANO], LARGE.id);
    expect(screen.getByText("About 690 MB. You aren't using this model right now.")).toBeTruthy();
    click("Download update");
    click("Cancel");
    expect(cancelDownload).toHaveBeenCalled();
    emit(event("download.cancelled"));
    expect(screen.getByRole("dialog", { name: "Update available for Cohere Transcribe 2 Nano" })).toBeTruthy();
    expect(props.onResolveOffer).not.toHaveBeenCalled();
  });

  it.each([
    [{ reason: "download_failed" }, "Check your internet connection, then try again. Your current model still works."],
    [{ reason: "install_failed", restored: true }, "Your current model still works. Try again, or restart Whisperstream first."],
    [{ reason: "install_failed", restored: false }, "Restart Whisperstream to load your current model again."],
  ])("explains a failed update %o and lets the user retry", (failure, message) => {
    setup([LARGE]);
    click("Download update");
    emit(event("download.error", { message: "raw", ...failure }));
    expect(screen.getByText(message)).toBeTruthy();
    click("Try again");
    expect(startSttQualityUpdate).toHaveBeenCalledTimes(2);
  });

  it("says how much space to free when the start is refused", async () => {
    vi.mocked(startSttQualityUpdate).mockRejectedValueOnce(
      new Error('412: {"reason":"insufficient_disk_space","missing_bytes":1400000000}'),
    );
    setup([LARGE]);
    click("Download update");
    await waitFor(() => expect(screen.getByRole("dialog", { name: "Not enough space for the update" })).toBeTruthy());
    expect(screen.getByText(/Free up about 1\.4 GB/)).toBeTruthy();
  });

  it("names the model on Home only when it isn't the selected one", () => {
    expect(qualityUpdateLinkLabel([LARGE, NANO], NANO.id)).toBe("Update available");
    expect(qualityUpdateLinkLabel([NANO], LARGE.id)).toBe("Update available for Nano");
    expect(qualityUpdateLinkLabel([LARGE, NANO], "nemo-parakeet-tdt-0.6b-v3"))
      .toBe("Update available for Transcribe 2 and Nano");
  });
});
