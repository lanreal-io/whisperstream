import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { LanguageShortcutsDialog } from "../LanguageShortcutsDialog";
import type { AppConfig } from "../../lib/api/config";
import type { ActiveSttArtifact } from "../../lib/languages";

function config(overrides: Partial<AppConfig> = {}): AppConfig {
  return {
    language: "en",
    stt_model_selection_mode: "manual",
    stt_backend: "cohere",
    parakeet_model: "nemo-parakeet-tdt-0.6b-v3",
    cohere_model: "cohere-transcribe-2-nano-int8",
    stt_automatic_lineup: 2,
    qwen_force_language: false,
    push_to_talk_shortcut: "ctrl+shift+space",
    toggle_shortcut: "",
    paste_last_shortcut: "ctrl+alt+v",
    paste_last_original_shortcut: "",
    profile_hotkeys: {},
    profiles: [],
    language_hotkeys: { fr: "ctrl+alt+2" },
    ...overrides,
  } as unknown as AppConfig;
}

function renderDialog(artifact: ActiveSttArtifact, cfg = config()) {
  const onConfigChange = vi.fn();
  render(
    <LanguageShortcutsDialog
      open
      onClose={() => {}}
      config={cfg}
      onConfigChange={onConfigChange}
      loadedArtifact={artifact}
      send={() => true}
      subscribe={() => () => {}}
      connected
    />,
  );
  return onConfigChange;
}

afterEach(cleanup);

describe("LanguageShortcutsDialog", () => {
  it("lists saved shortcuts and adds a language from the model's languages", () => {
    renderDialog("cohere-transcribe-2-nano");
    expect(screen.getByRole("button", { name: "French shortcut, Ctrl+Alt+2" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Add language/ }));
    const menu = screen.getByRole("group", { name: "Languages you can add" });
    expect(menu).toHaveTextContent("Japanese");
    expect(menu).not.toHaveTextContent("Russian");
    expect(menu).not.toHaveTextContent("French");
  });

  it("removes a language", () => {
    const onConfigChange = renderDialog("cohere-transcribe-2-nano");
    fireEvent.click(screen.getByRole("button", { name: "Remove French" }));
    expect(onConfigChange).toHaveBeenCalledWith({ language_hotkeys: {} });
  });

  it("on Parakeet, warns and allows removal only", () => {
    renderDialog("parakeet-v3");
    expect(screen.getByTestId("language-shortcuts-caution")).toHaveTextContent(
      "NVIDIA Parakeet detects the language on its own",
    );
    expect(screen.queryByRole("button", { name: /Add language/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Remove French" })).toBeInTheDocument();
  });

  it("with Detect language automatically on, names the setting to turn off", () => {
    renderDialog("cohere-transcribe-2-nano", config({ cohere_detect_language: true }));
    expect(screen.getByTestId("language-shortcuts-caution")).toHaveTextContent(
      "Detect language automatically is on",
    );
    expect(screen.queryByRole("button", { name: /Add language/ })).toBeNull();
  });

  it("on Qwen with force off, names the setting to turn on", () => {
    renderDialog("qwen3-asr");
    expect(screen.getByTestId("language-shortcuts-caution")).toHaveTextContent(
      "while Force selected language is off",
    );
  });
});
