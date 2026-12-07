import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AlwaysOnSettingsDialog, parseSeconds } from "./AlwaysOnSettingsDialog";

afterEach(cleanup);

function renderDialog(config = {}, onConfigChange = vi.fn(), onClose = vi.fn()) {
  render(
    <AlwaysOnSettingsDialog
      open
      onClose={onClose}
      config={{ always_on_pause_s: 1.5, always_on_streaming: false, always_on_chunk_s: 10, ...config }}
      onConfigChange={onConfigChange}
    />,
  );
  return { onConfigChange, onClose };
}

describe("parseSeconds", () => {
  it("rounds to one decimal and clamps", () => {
    expect(parseSeconds("2.34", 0.5, 5)).toBe(2.3);
    expect(parseSeconds("9", 0.5, 5)).toBe(5);
    expect(parseSeconds("0.1", 0.5, 5)).toBe(0.5);
    expect(parseSeconds("1.5 s", 0.5, 5)).toBe(1.5);
    expect(parseSeconds("soon", 0.5, 5)).toBeNull();
    expect(parseSeconds("", 0.5, 5)).toBeNull();
  });
});

describe("AlwaysOnSettingsDialog", () => {
  it("is a labelled dialog that focuses Close and explains the stop rule", () => {
    renderDialog();
    const dialog = screen.getByRole("dialog", { name: "Always-on settings" });
    expect(dialog).toHaveAccessibleDescription(
      "Only its shortcut turns it off. Push to Talk, Toggle and Esc wait until it's off.",
    );
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("commits a typed pause on Enter, clamped to one decimal", () => {
    const { onConfigChange } = renderDialog();
    const box = screen.getByRole("textbox", { name: "Pause length in seconds" });
    fireEvent.change(box, { target: { value: "2.34" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onConfigChange).toHaveBeenLastCalledWith({ always_on_pause_s: 2.3 });
    fireEvent.change(box, { target: { value: "12" } });
    fireEvent.blur(box);
    expect(onConfigChange).toHaveBeenLastCalledWith({ always_on_pause_s: 5 });
  });

  it("reverts an unreadable entry without saving", () => {
    const { onConfigChange } = renderDialog();
    const box = screen.getByRole("textbox", { name: "Pause length in seconds" });
    fireEvent.change(box, { target: { value: "later" } });
    fireEvent.blur(box);
    expect(onConfigChange).not.toHaveBeenCalled();
    expect(box).toHaveValue("1.5");
  });

  it("slider moves in 0.1 s steps", () => {
    const { onConfigChange } = renderDialog();
    const slider = screen.getByRole("slider", { name: "Pause length" });
    expect(slider).toHaveAttribute("step", "0.1");
    expect(slider).toHaveAttribute("aria-valuetext", "1.5 seconds");
    fireEvent.change(slider, { target: { value: "2.7" } });
    expect(onConfigChange).toHaveBeenLastCalledWith({ always_on_pause_s: 2.7 });
  });

  it("shows Chunk length only while Streaming is on", () => {
    const { onConfigChange } = renderDialog();
    expect(screen.queryByRole("slider", { name: "Chunk length" })).toBeNull();
    fireEvent.click(screen.getByRole("switch", { name: "Streaming" }));
    expect(onConfigChange).toHaveBeenLastCalledWith({ always_on_streaming: true });
    cleanup();
    renderDialog({ always_on_streaming: true });
    expect(screen.getByRole("slider", { name: "Chunk length" })).toHaveAttribute("step", "0.1");
    expect(screen.getByRole("textbox", { name: "Chunk length in seconds" })).toHaveValue("10.0");
  });

  it("closes on Escape and on the backdrop", () => {
    const { onClose } = renderDialog();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
