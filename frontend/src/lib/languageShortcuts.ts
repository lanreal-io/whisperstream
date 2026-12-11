import {
  ALL_LANGUAGES,
  planLanguageChange,
  type ActiveSttArtifact,
} from "./languages";
import type { AppConfig } from "./api/config";

/**
 * Per-language dictation shortcuts (`language_hotkeys`). A press changes the
 * dictation language when the loaded model honours a set language and keeps
 * serving the new one without a swap. Mirrors `plan_language_switch` in
 * `src/whisperstream/main.py`; the backend makes the final decision.
 */

/** Whether the loaded model uses a set language at all. Parakeet, Qwen with
 *  Force selected language off, and Transcribe 2 or Nano with Detect language
 *  automatically on detect the language themselves. */
export type LanguageShortcutSupport = "honoured" | "parakeet" | "qwen-unforced" | "detect-on";

export function languageShortcutSupport(
  artifact: ActiveSttArtifact | null,
  qwenForceLanguage: boolean | undefined,
  cohereDetectLanguage?: boolean,
): LanguageShortcutSupport {
  if (artifact === "parakeet-v2" || artifact === "parakeet-v3") return "parakeet";
  if (artifact === "qwen3-asr" && !qwenForceLanguage) return "qwen-unforced";
  if (
    (artifact === "cohere-transcribe-2" || artifact === "cohere-transcribe-2-nano") &&
    cohereDetectLanguage === true
  ) {
    return "detect-on";
  }
  return "honoured";
}

type RoutingConfig = Pick<
  AppConfig,
  | "language"
  | "stt_model_selection_mode"
  | "stt_backend"
  | "parakeet_model"
  | "cohere_model"
  | "stt_automatic_lineup"
  | "qwen_force_language"
  | "cohere_detect_language"
>;

/** Languages a shortcut can switch to in place, in picker label order. The
 *  current language counts: it is served by definition. */
export function switchableLanguages(
  config: RoutingConfig,
  loadedArtifact: ActiveSttArtifact | null,
): string[] {
  if (loadedArtifact === null) return [];
  if (
    languageShortcutSupport(
      loadedArtifact,
      config.qwen_force_language,
      config.cohere_detect_language,
    ) !== "honoured"
  ) {
    return [];
  }
  return [...ALL_LANGUAGES]
    .sort((a, b) => a.label.localeCompare(b.label))
    .map((language) => language.code)
    .filter((code) => {
      if (code === config.language) return true;
      const plan = planLanguageChange({
        currentLanguage: config.language,
        targetLanguage: code,
        selectionMode: config.stt_model_selection_mode,
        activeBackend: config.stt_backend,
        parakeetModel: config.parakeet_model,
        cohereModel: config.cohere_model,
        lineup: config.stt_automatic_lineup,
        loadedArtifact,
        qwenForceLanguage: config.qwen_force_language ?? false,
      });
      return plan.action === "commit" && plan.artifact === loadedArtifact;
    });
}

/** The gear shows when shortcuts can work, or when some exist to remove. */
export function showLanguageShortcutGear(
  support: LanguageShortcutSupport,
  hotkeys: Record<string, string> | undefined,
): boolean {
  return support === "honoured" || Object.values(hotkeys ?? {}).some(Boolean);
}

export function languageLabel(code: string): string {
  return ALL_LANGUAGES.find((language) => language.code === code)?.label ?? code;
}

function normalize(shortcut: string): string {
  return shortcut
    .split("+")
    .map((part) => part.trim().toLowerCase())
    .join("+");
}

export type LanguageShortcutClash =
  | { kind: "app"; action: string }
  | { kind: "profile"; profile: string }
  | { kind: "language"; code: string };

type ShortcutConfig = Pick<
  AppConfig,
  | "push_to_talk_shortcut"
  | "toggle_shortcut"
  | "paste_last_shortcut"
  | "paste_last_original_shortcut"
  | "profile_hotkeys"
  | "profiles"
> &
  Partial<
    Pick<
      AppConfig,
      | "primary_shortcut"
      | "meeting_shortcut"
      | "always_on_shortcut"
      | "claude_view_shortcut"
      | "agents_toggle_shortcut"
      | "language_hotkeys"
    >
  >;

/** What else already uses *keys*. Another language is not an error: the
 *  shortcut moves. App and profile shortcuts always win (the backend drops a
 *  language entry that collides with them). */
export function languageShortcutClash(
  keys: string,
  code: string,
  config: ShortcutConfig,
): LanguageShortcutClash | null {
  const norm = normalize(keys);
  if (!norm) return null;
  const appShortcuts: [string | undefined, string][] = [
    [config.primary_shortcut, "the primary shortcut"],
    [config.push_to_talk_shortcut, "Push to Talk"],
    [config.toggle_shortcut, "Toggle"],
    [config.paste_last_shortcut, "Paste Last Transcript"],
    [config.paste_last_original_shortcut, "Paste Last Transcript (Original)"],
    [config.meeting_shortcut, "the meeting shortcut"],
    [config.always_on_shortcut, "the Always-on shortcut"],
    [config.claude_view_shortcut, "View full response"],
    [config.agents_toggle_shortcut, "the Agents on/off shortcut"],
  ];
  for (const [shortcut, action] of appShortcuts) {
    if (shortcut && normalize(shortcut) === norm) return { kind: "app", action };
  }
  for (const [profileId, shortcut] of Object.entries(config.profile_hotkeys ?? {})) {
    if (shortcut && normalize(shortcut) === norm) {
      const profile = config.profiles?.find((p) => p.id === profileId)?.name ?? profileId;
      return { kind: "profile", profile };
    }
  }
  for (const [other, shortcut] of Object.entries(config.language_hotkeys ?? {})) {
    if (other !== code && shortcut && normalize(shortcut) === norm) {
      return { kind: "language", code: other };
    }
  }
  return null;
}
