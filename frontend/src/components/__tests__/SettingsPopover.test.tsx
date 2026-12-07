/**
 * Focus contract for the Transcripts settings popup (screen-reader fixes,
 * 2026-12). The panel portals to the end of <body>, so NVDA users could only
 * reach it with object navigation unless focus moves into it on open.
 */
import type { ReactNode } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingsPopover } from "../SettingsPopover";

vi.mock("framer-motion", async () => {
  const React = await import("react");
  const cache = new Map<string, unknown>();
  return {
    useReducedMotion: () => true,
    AnimatePresence: ({ children }: { children: ReactNode }) => <>{children}</>,
    motion: new Proxy({}, { get: (_target, tag: string) => {
      if (!cache.has(tag)) cache.set(tag, React.forwardRef<HTMLElement, Record<string, unknown>>(({ children, ...props }, ref) => {
        for (const key of ["animate", "exit", "initial", "transition", "layout", "whileHover", "whileTap"]) delete props[key];
        return React.createElement(tag, { ...props, ref }, children as ReactNode);
      }));
      return cache.get(tag);
    } }),
  };
});

afterEach(cleanup);

function renderPopover(overrides: Partial<Parameters<typeof SettingsPopover>[0]> = {}) {
  const props = {
    historyEnabled: true,
    historyDisabled: false,
    onHistoryChange: vi.fn(),
    saveAudio: false,
    onSaveAudioChange: vi.fn(),
    retentionDays: 30,
    onRetentionChange: vi.fn(),
    onClearAll: vi.fn(),
    onRecoverySettings: vi.fn(),
    ...overrides,
  };
  render(
    <>
      <SettingsPopover {...props} />
      <button>After gear</button>
    </>,
  );
  return props;
}

const gear = () => screen.getByRole("button", { name: "Transcript settings" });

describe("SettingsPopover focus", () => {
  it("is announced as a dialog and moves focus to its first control on open", () => {
    renderPopover();
    expect(gear()).toHaveAttribute("aria-haspopup", "dialog");
    fireEvent.click(gear());
    expect(gear()).toHaveAttribute("aria-expanded", "true");
    const panel = screen.getByRole("dialog", { name: "Transcript settings" });
    expect(panel).toContainElement(document.activeElement as HTMLElement);
    expect(document.activeElement).toHaveAccessibleName("Save transcripts");
  });

  it("returns focus to the gear on Escape", () => {
    renderPopover();
    fireEvent.click(gear());
    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(gear());
  });

  it("closes and returns to the gear when Tab leaves the last control", () => {
    renderPopover();
    fireEvent.click(gear());
    const last = screen.getByRole("button", { name: "Delete all transcripts" });
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(gear());
  });

  it("closes and returns to the gear when Shift+Tab leaves the first control", () => {
    renderPopover();
    fireEvent.click(gear());
    fireEvent.keyDown(document.activeElement as Element, { key: "Tab", shiftKey: true });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(gear());
  });

  it("says retention applies to dictations only", () => {
    renderPopover();
    fireEvent.click(gear());
    expect(screen.getByText("Older dictations are deleted automatically. Meetings aren't affected.")).toBeTruthy();
  });

  it("keeps its actions as plain buttons, not menu items", () => {
    const props = renderPopover();
    fireEvent.click(gear());
    expect(screen.queryByRole("menuitem")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Recovery settings" }));
    expect(props.onRecoverySettings).toHaveBeenCalledOnce();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
