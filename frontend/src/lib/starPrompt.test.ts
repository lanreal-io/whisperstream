import { afterEach, expect, it, vi } from "vitest";
import type { AppEvent } from "./socket/events";
import { answerStarCardChecks, somethingElseIsOpen, takesStarCardAway } from "./starPrompt";

const bus = vi.hoisted(() => ({ visible: new Set<string>(), handlers: new Map<string, (e: { payload: unknown }) => void>() }));
vi.mock("@tauri-apps/api/event", () => ({
  emit: vi.fn(async (name: string, payload?: unknown) => { bus.handlers.get(name)?.({ payload }); }),
  listen: vi.fn(async (name: string, handler: (e: { payload: unknown }) => void) => {
    bus.handlers.set(name, handler);
    return () => bus.handlers.delete(name);
  }),
}));
vi.mock("@tauri-apps/api/webviewWindow", () => ({
  WebviewWindow: { getByLabel: async (label: string) => ({ isVisible: async () => bus.visible.has(label) }) },
}));

afterEach(() => {
  bus.visible.clear();
  bus.handlers.clear();
  document.body.innerHTML = "";
  vi.useRealTimers();
});

it("is clear with the main window closed, without asking it", async () => {
  document.body.innerHTML = '<div role="dialog"></div>';
  answerStarCardChecks();
  expect(await somethingElseIsOpen()).toBe(false);
});

it("is blocked by another popup", async () => {
  bus.visible.add("popup-update");
  expect(await somethingElseIsOpen()).toBe(true);
});

it("asks an open main window about its dialogs", async () => {
  bus.visible.add("main");
  answerStarCardChecks();
  expect(await somethingElseIsOpen()).toBe(false);
  document.body.innerHTML = '<div role="dialog"></div>';
  expect(await somethingElseIsOpen()).toBe(true);
  document.body.innerHTML = '<div class="fixed inset-0 z-50"></div>';
  expect(await somethingElseIsOpen()).toBe(true);
});

it("treats a covered, suspended main window as clear", async () => {
  vi.useFakeTimers();
  bus.visible.add("main");
  const open = somethingElseIsOpen();
  await vi.advanceTimersByTimeAsync(500);
  expect(await open).toBe(false);
});

it("leaves for dictation, a meeting recording and Lockdown only", () => {
  const away = (event: unknown) => takesStarCardAway(event as AppEvent);
  expect(away({ type: "state.arming", active: true })).toBe(true);
  expect(away({ type: "state.recording", recording: true })).toBe(true);
  expect(away({ type: "dictation.state", phase: "recording" })).toBe(true);
  expect(away({ type: "meeting.state", phase: "recording" })).toBe(true);
  expect(away({ type: "lockdown.changed", enabled: true })).toBe(true);
  expect(away({ type: "state.recording", recording: false })).toBe(false);
  expect(away({ type: "meeting.state", phase: "idle" })).toBe(false);
});
