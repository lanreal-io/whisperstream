import { describe, expect, it } from "vitest";
import {
  languageShortcutClash,
  languageShortcutSupport,
  showLanguageShortcutGear,
  switchableLanguages,
} from "./languageShortcuts";

const nanoAutomatic = {
  language: "en",
  stt_model_selection_mode: "automatic" as const,
  stt_backend: "cohere",
  parakeet_model: "nemo-parakeet-tdt-0.6b-v2",
  cohere_model: "cohere-transcribe-2-nano-int8",
  stt_automatic_lineup: 2,
  qwen_force_language: false,
};

describe("languageShortcutSupport", () => {
  it("honours a set language on Cohere and forced Qwen only", () => {
    expect(languageShortcutSupport("cohere-transcribe-2-nano", false)).toBe("honoured");
    expect(languageShortcutSupport("qwen3-asr", true)).toBe("honoured");
    expect(languageShortcutSupport("qwen3-asr", false)).toBe("qwen-unforced");
    expect(languageShortcutSupport("parakeet-v3", true)).toBe("parakeet");
  });
});

describe("switchableLanguages", () => {
  it("lists Nano's languages and nothing that needs another model", () => {
    const codes = switchableLanguages(nanoAutomatic as never, "cohere-transcribe-2-nano");
    expect(codes).toContain("ja");
    expect(codes).toContain("en");
    expect(codes).not.toContain("ru");
    expect(codes).toHaveLength(14);
  });

  it("is empty when the model detects the language", () => {
    expect(switchableLanguages(nanoAutomatic as never, "parakeet-v3")).toEqual([]);
    expect(switchableLanguages(nanoAutomatic as never, null)).toEqual([]);
  });
});

describe("showLanguageShortcutGear", () => {
  it("hides on detecting models unless shortcuts exist to remove", () => {
    expect(showLanguageShortcutGear("honoured", {})).toBe(true);
    expect(showLanguageShortcutGear("parakeet", {})).toBe(false);
    expect(showLanguageShortcutGear("parakeet", { fr: "ctrl+alt+2" })).toBe(true);
  });
});

describe("languageShortcutClash", () => {
  const config = {
    push_to_talk_shortcut: "right shift",
    toggle_shortcut: "",
    paste_last_shortcut: "ctrl+alt+v",
    paste_last_original_shortcut: "",
    profile_hotkeys: { p1: "ctrl+alt+5" },
    profiles: [{ id: "p1", name: "Email", prompt: "" }],
    language_hotkeys: { fr: "ctrl+alt+2" },
  };

  it("names app, profile and language clashes", () => {
    expect(languageShortcutClash("Ctrl+Alt+V", "es", config)).toEqual({ kind: "app", action: "Paste Last Transcript" });
    expect(languageShortcutClash("ctrl+alt+5", "es", config)).toEqual({ kind: "profile", profile: "Email" });
    expect(languageShortcutClash("ctrl+alt+2", "es", config)).toEqual({ kind: "language", code: "fr" });
  });

  it("ignores the row's own shortcut and free keys", () => {
    expect(languageShortcutClash("ctrl+alt+2", "fr", config)).toBeNull();
    expect(languageShortcutClash("ctrl+alt+9", "es", config)).toBeNull();
  });
});

describe("Detect language automatically", () => {
  it("makes Transcribe 2 and Nano detect, not Transcribe 1", () => {
    expect(languageShortcutSupport("cohere-transcribe-2-nano", false, true)).toBe("detect-on");
    expect(languageShortcutSupport("cohere-transcribe-2", false, true)).toBe("detect-on");
    expect(languageShortcutSupport("cohere-transcribe", false, true)).toBe("honoured");
    expect(
      switchableLanguages({ ...nanoAutomatic, cohere_detect_language: true } as never, "cohere-transcribe-2-nano"),
    ).toEqual([]);
  });
});
