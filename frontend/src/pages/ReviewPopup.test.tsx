import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { AppEvent } from "../lib/socket/events";
import { COUNT_AFTER_MS, HIDE_AFTER_MS, ReviewPopup } from "./ReviewPopup";

const mocks = vi.hoisted(() => ({
  lifecycle: vi.fn(async () => true),
  dismissReview: vi.fn(async (_reason: string) => {}),
  open: vi.fn(async (_url: string) => {}),
  getLockdownStatus: vi.fn(async () => ({ enabled: false, managed: false })),
  tauri: false,
  otherOpen: vi.fn(async () => false),
  socket: new Set<(event: AppEvent) => void>(),
  handlers: new Map<string, (event: { payload?: unknown }) => void>(),
}));
vi.mock("../lib/windowLifecycle", () => ({ applyWindowLifecycle: mocks.lifecycle, publishPopupVisibility: vi.fn() }));
vi.mock("../lib/api/feedback", () => ({ dismissReview: mocks.dismissReview }));
vi.mock("../lib/api/lockdown", () => ({ getLockdownStatus: mocks.getLockdownStatus }));
vi.mock("../lib/socket/connection", () => {
  const subscribe = (handler: (event: AppEvent) => void) => {
    mocks.socket.add(handler);
    return () => mocks.socket.delete(handler);
  };
  return { useAppSocket: () => ({ subscribe }) };
});
vi.mock("../lib/starPrompt", async (original) => ({
  ...(await original<typeof import("../lib/starPrompt")>()),
  somethingElseIsOpen: mocks.otherOpen,
}));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => mocks.tauri, invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/window", () => {
  const monitor = {
    name: "main", scaleFactor: 1, position: { x: 0, y: 0 }, size: { width: 1920, height: 1080 },
    workArea: { position: { x: 0, y: 0 }, size: { width: 1920, height: 1040 } },
  };
  return {
    availableMonitors: async () => [monitor], currentMonitor: async () => monitor, primaryMonitor: async () => monitor,
    cursorPosition: async () => ({ x: 10, y: 10 }), PhysicalPosition: class {},
    getCurrentWindow: () => ({ setPosition: async () => {}, hide: async () => {} }),
  };
});
vi.mock("@tauri-apps/plugin-shell", () => ({ open: mocks.open }));
vi.mock("../lib/logCapture", () => ({ flushLogSync: async () => {}, errorType: () => "Error" }));
vi.mock("@tauri-apps/api/event", () => ({
  emit: vi.fn(async () => {}),
  listen: vi.fn(async (name: string, handler: (event: { payload?: unknown }) => void) => {
    mocks.handlers.set(name, handler);
    return () => mocks.handlers.delete(name);
  }),
}));

const send = (name: string, payload?: unknown) =>
  act(async () => { mocks.handlers.get(name)!({ payload }); });
const backend = (event: AppEvent) => act(async () => { for (const handler of [...mocks.socket]) handler(event); });
const wait = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const reasons = () => mocks.dismissReview.mock.calls.map(([reason]) => reason);
async function showCard(ask: "first" | "later" = "first") {
  render(<ReviewPopup />);
  await send("popup-review:show", { ask });
  await send("popup-review:shown");
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.clearAllMocks();
  mocks.handlers.clear();
  mocks.socket.clear();
  mocks.tauri = false;
});

it("shows the first ask without an opt-out, and later asks with one", async () => {
  await showCard();
  expect(screen.getByRole("heading", { name: "Enjoying Whisperstream?" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Don't ask again" })).toBeNull();
  await send("popup-review:show", { ask: "later" });
  expect(screen.getByRole("heading", { name: "Help more people find Whisperstream" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Don't ask again" })).toBeInTheDocument();
});

it("counts after 3 seconds and leaves after 30, as a later", async () => {
  await showCard();
  await wait(COUNT_AFTER_MS - 1);
  expect(reasons()).toEqual([]);
  await wait(1);
  expect(reasons()).toEqual(["shown"]);
  await wait(HIDE_AFTER_MS);
  expect(mocks.lifecycle).toHaveBeenCalledWith("review", "hide");
  expect(reasons()).toEqual(["shown"]);
});

it("doesn't count when a recording takes it away at once", async () => {
  await showCard();
  await wait(1_000);
  await backend({ type: "state.recording", recording: true });
  await wait(HIDE_AFTER_MS);
  expect(mocks.lifecycle).toHaveBeenCalledTimes(1);
  expect(reasons()).toEqual([]);
});

it("counts when a recording takes it away after 3 seconds", async () => {
  await showCard();
  await wait(COUNT_AFTER_MS + 1_000);
  await backend({ type: "state.recording", recording: true });
  expect(reasons()).toEqual(["shown"]);
});

it("pauses the clock while pointed at, from the native event too", async () => {
  await showCard();
  await wait(20_000);
  await send("popup-review-hover", true);
  await wait(60_000);
  expect(mocks.lifecycle).not.toHaveBeenCalled();
  await send("popup-review-hover", false);
  await wait(9_000);
  expect(mocks.lifecycle).not.toHaveBeenCalled();
  await wait(2_000);
  expect(mocks.lifecycle).toHaveBeenCalledWith("review", "hide");
});

it("counts an immediate close once and keeps later asks", async () => {
  await showCard();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await wait(HIDE_AFTER_MS);
  expect(reasons()).toEqual(["shown"]);
  expect(mocks.lifecycle).toHaveBeenCalledTimes(1);
});

it("records Don't ask again", async () => {
  await showCard("later");
  fireEvent.click(screen.getByRole("button", { name: "Don't ask again" }));
  await wait(1_000);
  expect(reasons()).toEqual(["shown", "never"]);
});

it("opens the counted link, then ends the asks", async () => {
  await showCard();
  fireEvent.click(screen.getByRole("button", { name: "Star on GitHub, opens in your browser" }));
  await wait(1_000);
  expect(mocks.open).toHaveBeenCalledWith("https://whisperstream.io/star?from=app_card");
  expect(reasons()).toEqual(["shown", "github"]);
  expect(mocks.lifecycle).toHaveBeenCalledWith("review", "hide");
});

it("stays open with a reason when the browser fails or Lockdown is on", async () => {
  await showCard();
  const button = screen.getByRole("button", { name: "Star on GitHub, opens in your browser" });
  mocks.open.mockRejectedValueOnce(new Error("no browser"));
  fireEvent.click(button);
  await wait(0);
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't open your browser. Try again.");
  mocks.getLockdownStatus.mockResolvedValueOnce({ enabled: true, managed: false });
  fireEvent.click(button);
  await wait(0);
  expect(screen.getByRole("alert")).toHaveTextContent("Unavailable in Lockdown Mode.");
  expect(mocks.open).toHaveBeenCalledTimes(1);
  expect(reasons()).not.toContain("github");
});

it("shows itself when the backend asks, whatever the main window is doing", async () => {
  mocks.tauri = true;
  render(<ReviewPopup />);
  await backend({ type: "review.prompt", ask: "first" });
  await wait(0);
  expect(mocks.lifecycle).toHaveBeenCalledWith("review", "show");
});

it("stays hidden and uncounted while something else is open, and can be asked again", async () => {
  mocks.tauri = true;
  mocks.otherOpen.mockResolvedValueOnce(true);
  render(<ReviewPopup />);
  await backend({ type: "review.prompt", ask: "first" });
  await wait(HIDE_AFTER_MS);
  expect(mocks.lifecycle).not.toHaveBeenCalled();
  expect(reasons()).toEqual([]);
  await backend({ type: "review.prompt", ask: "first" });
  await wait(0);
  expect(mocks.lifecycle).toHaveBeenCalledWith("review", "show");
});

it("isn't shown when a recording starts while it is being placed", async () => {
  mocks.tauri = true;
  let answer = (_open: boolean) => {};
  mocks.otherOpen.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  render(<ReviewPopup />);
  await backend({ type: "review.prompt", ask: "first" });
  await backend({ type: "state.recording", recording: true });
  await act(async () => { answer(false); });
  await wait(0);
  expect(mocks.lifecycle).not.toHaveBeenCalledWith("review", "show");
});
