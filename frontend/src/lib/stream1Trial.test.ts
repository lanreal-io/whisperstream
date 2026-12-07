import { describe, expect, it } from "vitest";
import {
  stream1Available,
  stream1TrialGroup,
  stream1TryUsesFallback,
} from "./stream1Trial";

const cfg = (enabled: boolean, provider: string, model: string) => ({
  enhancement_enabled: enabled,
  enhancement_provider: provider,
  enhancement_local_model: model,
});

describe("stream1TrialGroup", () => {
  it("classifies Mini, no cleanup and other setups", () => {
    expect(stream1TrialGroup(cfg(true, "local", "stream-1-mini"), false)).toBe("mini");
    expect(stream1TrialGroup(cfg(true, "local", ""), false)).toBe("mini");
    expect(stream1TrialGroup(cfg(false, "local", "stream-1-mini"), false)).toBe("none");
    expect(stream1TrialGroup(cfg(false, "gemini", ""), false)).toBe("none");
    expect(stream1TrialGroup(cfg(true, "gemini", "stream-1-mini"), false)).toBe("other");
    expect(stream1TrialGroup(cfg(true, "local", "gemma4-e2b-instruct"), false)).toBe("other");
  });

  it("uses the effective local provider under Lockdown", () => {
    expect(stream1TrialGroup(cfg(true, "gemini", "stream-1-mini"), true)).toBe("mini");
  });
});

describe("stream1TryUsesFallback", () => {
  it("adds Stream-1 Mini only for people without working cleanup", () => {
    expect(stream1TryUsesFallback("none")).toBe(true);
    expect(stream1TryUsesFallback("mini")).toBe(false);
    expect(stream1TryUsesFallback("other")).toBe(false);
  });
});

describe("stream1Available", () => {
  it("requires an available production row", () => {
    expect(stream1Available({ bundled: [{ id: "stream-1-mini" }], available_ids: ["stream-1-mini"] })).toBe(false);
    expect(stream1Available({ bundled: [{ id: "stream-1", source: "production" }], available_ids: [] })).toBe(false);
    expect(stream1Available({ bundled: [{ id: "stream-1", source: "candidate" }], available_ids: ["stream-1"] })).toBe(false);
    expect(stream1Available({ bundled: [{ id: "stream-1", source: "production" }] })).toBe(false);
    expect(stream1Available({ bundled: [{ id: "stream-1", source: "production" }], available_ids: ["stream-1"] })).toBe(true);
  });
});
