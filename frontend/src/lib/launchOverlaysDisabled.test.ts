import { describe, expect, it } from "vitest";
import { launchOverlaysDisabledFrom } from "./launchOverlaysDisabled";

describe("launchOverlaysDisabledFrom", () => {
  it("is off by default", () => {
    expect(launchOverlaysDisabledFrom(true, "", undefined)).toBe(false);
  });

  it("turns on with the URL parameter", () => {
    expect(launchOverlaysDisabledFrom(true, "?disableSpotlights", undefined)).toBe(true);
    expect(launchOverlaysDisabledFrom(true, "?a=1&disableSpotlights=1", undefined)).toBe(true);
    expect(launchOverlaysDisabledFrom(true, "?disableSpotlights=0", undefined)).toBe(false);
    expect(launchOverlaysDisabledFrom(true, "?disableSpotlights=false", undefined)).toBe(false);
  });

  it("turns on with the Vite env variable", () => {
    expect(launchOverlaysDisabledFrom(true, "", "1")).toBe(true);
    expect(launchOverlaysDisabledFrom(true, "", "0")).toBe(false);
  });

  it("never applies outside dev builds", () => {
    expect(launchOverlaysDisabledFrom(false, "?disableSpotlights", "1")).toBe(false);
  });
});
