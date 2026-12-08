import { describe, expect, it } from "vitest";
import {
  ALL_LANGUAGES,
  LINEUP_COHERE2,
  LINEUP_LEGACY,
  cohereArtifactForModel,
  getPickerChoicesForLanguage,
  isCohereLanguage,
  isLanguageSupportedByArtifact,
  recommendedSttArtifact,
  resolveActiveSttArtifact,
  sttArtifactForChoice,
  sttChoiceBadge,
  sttRoutingPatch,
} from "./languages";

const NANO = "cohere-transcribe-2-nano-int8";
const T2 = "cohere-transcribe-2-int8";
const T1 = "cohere-transcribe-03-2026-int8";

describe("Everyday speech model choices", () => {
  it.each(ALL_LANGUAGES)("curates $label without losing supported Cohere 2", ({ code }) => {
    const options = getPickerChoicesForLanguage(code, false, null, false);
    const cohere = isLanguageSupportedByArtifact("cohere-transcribe-2-nano", code);
    expect(options.includes("cohere-transcribe-2-nano")).toBe(cohere);
    expect(options.includes("cohere-transcribe-2")).toBe(cohere);
    expect(options.includes("cohere-transcribe")).toBe(false);
    expect(options.includes("qwen")).toBe(!isLanguageSupportedByArtifact("parakeet-v3", code));
  });

  it("leads with the Transcribe 2 models in Cohere languages", () => {
    expect(getPickerChoicesForLanguage("en", false, "parakeet", false)).toEqual([
      "cohere-transcribe-2-nano",
      "cohere-transcribe-2",
      "parakeet",
    ]);
    expect(sttArtifactForChoice("parakeet", "en")).toBe("parakeet-v2");
  });

  it("lists Transcribe 1 only while it is downloaded or selected", () => {
    expect(getPickerChoicesForLanguage("en", false, "parakeet", true)).toContain("cohere-transcribe");
    expect(getPickerChoicesForLanguage("en", false, "cohere-transcribe", false)).toContain("cohere-transcribe");
    expect(getPickerChoicesForLanguage("en", false, "parakeet", false)).not.toContain("cohere-transcribe");
  });

  it("retains a selected Qwen and exposes every choice in Advanced", () => {
    expect(getPickerChoicesForLanguage("en", false, "qwen", false)).toEqual([
      "cohere-transcribe-2-nano", "cohere-transcribe-2", "parakeet", "qwen",
    ]);
    expect(getPickerChoicesForLanguage("en", true, "parakeet", false)).toEqual([
      "cohere-transcribe-2-nano", "cohere-transcribe-2", "parakeet", "qwen",
    ]);
  });

  it("keeps Parakeet alone where Cohere does not reach", () => {
    // Bulgarian: Parakeet only.
    expect(isCohereLanguage("bg")).toBe(false);
    expect(getPickerChoicesForLanguage("bg", false, "parakeet", true)).toEqual(["parakeet"]);
  });
});

describe("Picker badges", () => {
  it("marks Nano fastest and Transcribe 2 best quality", () => {
    expect(sttChoiceBadge("cohere-transcribe-2-nano", "en")).toBe("Fastest");
    expect(sttChoiceBadge("cohere-transcribe-2", "en")).toBe("Best quality");
    expect(sttChoiceBadge("cohere-transcribe", "en")).toBeNull();
  });

  it("calls Parakeet Legacy only in Nano's languages", () => {
    expect(sttChoiceBadge("parakeet", "en")).toBe("Legacy");
    expect(sttChoiceBadge("parakeet", "bg")).toBeNull();
  });
});

describe("Automatic lineups", () => {
  it("keeps the legacy recommendation for upgraded installs", () => {
    expect(recommendedSttArtifact("en")).toBe("parakeet-v2");
    expect(recommendedSttArtifact("en", LINEUP_LEGACY)).toBe("parakeet-v2");
    expect(recommendedSttArtifact("de", null)).toBe("parakeet-v3");
  });

  it("recommends Nano for Cohere languages on lineup 2", () => {
    expect(recommendedSttArtifact("en", LINEUP_COHERE2)).toBe("cohere-transcribe-2-nano");
    expect(recommendedSttArtifact("ja", LINEUP_COHERE2)).toBe("cohere-transcribe-2-nano");
    expect(recommendedSttArtifact("bg", LINEUP_COHERE2)).toBe("parakeet-v3");
  });
});

describe("Cohere model identity", () => {
  it("reads a missing cohere_model as Transcribe 1", () => {
    expect(cohereArtifactForModel(undefined)).toBe("cohere-transcribe");
    expect(resolveActiveSttArtifact("cohere", null)).toBe("cohere-transcribe");
    expect(resolveActiveSttArtifact("cohere", null, NANO)).toBe("cohere-transcribe-2-nano");
    expect(resolveActiveSttArtifact("cohere", null, T2)).toBe("cohere-transcribe-2");
  });

  it("writes the picked Cohere model and keeps it while Parakeet is selected", () => {
    const base = { language: "en", mode: "manual" as const, qwenForceLanguage: false, currentParakeetModel: null };
    expect(sttRoutingPatch({ ...base, artifact: "cohere-transcribe-2" }).cohere_model).toBe(T2);
    expect(
      sttRoutingPatch({ ...base, artifact: "parakeet-v2", currentCohereModel: NANO }).cohere_model,
    ).toBe(NANO);
    expect(sttRoutingPatch({ ...base, artifact: "parakeet-v2" }).cohere_model).toBe(T1);
  });
});
