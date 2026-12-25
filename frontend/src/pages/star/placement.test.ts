import type { Monitor } from "@tauri-apps/api/window";
import { expect, it } from "vitest";
import { CARD_PAD, cardBounds, monitorAt } from "./placement";

const monitor = (x: number, y: number, width: number, height: number, scaleFactor: number) => ({
  name: null,
  position: { x, y },
  size: { width, height },
  workArea: { position: { x, y: y + 50 }, size: { width, height: height - 150 } },
  scaleFactor,
}) as unknown as Monitor;

it("puts the card 16px from the work area's bottom right at any scale", () => {
  const bounds = cardBounds(monitor(0, 0, 3000, 2000, 2), 360, 180);
  expect(bounds.width).toBe(360 + CARD_PAD * 2);
  expect(bounds.x + bounds.width - CARD_PAD).toBe(1500 - 16);
  expect(bounds.y + bounds.height - CARD_PAD).toBe(950 - 16);
});

it("finds the display under the pointer on both platforms", () => {
  // Windows: one physical space.
  const win = [monitor(0, 0, 1920, 1080, 1), monitor(1920, 0, 3840, 2160, 2)];
  expect(monitorAt(win, { x: 2500, y: 500 }, 1, false)).toBe(win[1]);
  // Mac: a 2x primary (1512pt wide) with a 1x display to its right.
  const mac = [monitor(0, 0, 3024, 1964, 2), monitor(1512, 0, 1920, 1080, 1)];
  expect(monitorAt(mac, { x: 1600 * 2, y: 100 }, 2, true)).toBe(mac[1]);
  expect(monitorAt(mac, { x: 1400 * 2, y: 100 }, 2, true)).toBe(mac[0]);
  expect(monitorAt(mac, { x: -10, y: 0 }, 2, true)).toBeNull();
});
