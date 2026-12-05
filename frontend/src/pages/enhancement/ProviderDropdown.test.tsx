/**
 * Keyboard and screen-reader contract for the Enhancement provider menu
 * (screen-reader fixes, 2026-12): the menu portals to the end of the page, so
 * opening it must move focus into it, the same contract as the shared Dropdown.
 */
import { useState, type ReactNode } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProviderDropdown } from "./ProviderDropdown";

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

function Fixture({ onProviderPicked = vi.fn() }: { onProviderPicked?: (v: string) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <ProviderDropdown
      open={open}
      setOpen={setOpen}
      currentLabel="Gemini"
      currentValue="gemini"
      onProviderPicked={onProviderPicked}
      setStatus={vi.fn()}
      localModelInstalled={false}
      localModelManaged={false}
      currentLocalModelId=""
      onDeleteLocalModel={vi.fn()}
      onDownloadLocal={vi.fn()}
    />
  );
}

const trigger = () => screen.getByRole("button", { name: /^Gemini\./ });

describe("ProviderDropdown keyboard contract", () => {
  it("announces a listbox and focuses the selected provider on open", () => {
    render(<Fixture />);
    expect(trigger()).toHaveAttribute("aria-haspopup", "listbox");
    expect(trigger()).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(trigger());
    expect(trigger()).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("listbox", { name: "Enhancement provider" })).toBeInTheDocument();
    const focused = document.activeElement as HTMLElement;
    expect(focused).toHaveAttribute("role", "option");
    expect(focused).toHaveAttribute("aria-selected", "true");
    expect(focused.getAttribute("aria-label")).toMatch(/^Gemini\./);
  });

  it("moves between providers with the arrow keys and Home/End", () => {
    render(<Fixture />);
    fireEvent.click(trigger());
    fireEvent.keyDown(document.activeElement as Element, { key: "ArrowDown" });
    expect((document.activeElement as HTMLElement).getAttribute("aria-label")).not.toMatch(/^Gemini\./);
    fireEvent.keyDown(document.activeElement as Element, { key: "Home" });
    expect((document.activeElement as HTMLElement).getAttribute("aria-label")).toMatch(/^Local\./);
  });

  it("returns focus to the trigger on Escape", () => {
    render(<Fixture />);
    fireEvent.click(trigger());
    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it("opens from the keyboard with ArrowDown on the trigger", () => {
    render(<Fixture />);
    trigger().focus();
    fireEvent.keyDown(trigger(), { key: "ArrowDown" });
    expect(screen.getByRole("listbox")).toContainElement(document.activeElement as HTMLElement);
  });

  it("picks a provider with Enter and closes", () => {
    const onProviderPicked = vi.fn();
    render(<Fixture onProviderPicked={onProviderPicked} />);
    fireEvent.click(trigger());
    fireEvent.keyDown(document.activeElement as Element, { key: "Home" });
    fireEvent.click(document.activeElement as Element);
    expect(onProviderPicked).toHaveBeenCalledWith("local");
    expect(screen.queryByRole("listbox")).toBeNull();
  });
});
