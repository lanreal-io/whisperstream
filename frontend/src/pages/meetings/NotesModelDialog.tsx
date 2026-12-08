import { useState, type CSSProperties } from "react";
import type { AppConfig } from "../../lib/api/config";
import type { NotesModelInfo } from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { ConnectionControls, MODEL_FIELD_FOR_PROVIDER, openAiAuthOf, useConnectionControls } from "../enhancement/ConnectionControls";
import { useChatGptSession } from "../enhancement/useChatGptSession";
import { getStoredKeyForProvider, PROVIDER_KEY_FIELD, type ProviderValue } from "../enhancement/providerMetadata";
import { Frame } from "./MeetingDialogs";
import type { NotesTarget } from "./notesModel";
import { Banner } from "./ui";

// "Change notes model": Enhancement's own connection controls over a draft, so
// Cancel always means no change. Use for notes runs the connection's privacy
// permission for the final target first (before any key is saved or checked),
// then saves only the notes fields and the provider's key slot. Enhancement's
// provider, model and on/off never change.

const DEFAULT_OLLAMA_ENDPOINT = "http://localhost:11434";

/** The controls read Enhancement-shaped fields: seed them with the notes model. */
function draftFor(config: AppConfig, info: NotesModelInfo | null, initial: NotesTarget): AppConfig {
  const provider = initial.provider || "gemini";
  const draft: AppConfig = { ...config, enhancement_provider: provider };
  const field = MODEL_FIELD_FOR_PROVIDER[provider];
  if (field && initial.model) (draft as unknown as Record<string, unknown>)[field] = initial.model;
  if (provider === "ollama") {
    if (initial.model) draft.enhancement_ollama_model = initial.model;
    if (initial.endpoint) draft.enhancement_ollama_endpoint = initial.endpoint;
  }
  if (provider === "custom" && initial.endpoint) draft.enhancement_custom_base_url = initial.endpoint;
  if (provider === "gemini" && !initial.model && info?.recommended?.provider === "gemini") {
    draft.enhancement_gemini_model = info.recommended.model;
  }
  return draft;
}

// Enhancement's fields sit on a tinted card where the white card edge shows;
// on this white dialog they take the pale-popup hairline instead.
const FIELD_EDGES = { "--border-emphasis": "var(--border-hairline-steel)" } as CSSProperties;

export function NotesModelDialog({
  config,
  info,
  initial,
  connectionConsent,
  onCancel,
  onSave,
}: {
  config: AppConfig;
  info: NotesModelInfo | null;
  initial: NotesTarget;
  /** The connection's privacy permission for the target; false when declined. */
  connectionConsent: (target: NotesTarget) => Promise<boolean>;
  onCancel: () => void;
  /** Save the target plus any key slot, workspace and custom model changes. */
  onSave: (target: NotesTarget, extra: Partial<AppConfig>) => Promise<void>;
}) {
  const [draft, setDraft] = useState<AppConfig>(() => draftFor(config, info, initial));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const merge = (patch: Partial<AppConfig>) => setDraft((d) => ({ ...d, ...patch }));
  const connection = useConnectionControls({ config: draft, onConfigChange: merge });
  const provider = connection.currentProvider;
  // The app's one ChatGPT sign-in; notes share it with Enhancement.
  const chatgpt = useChatGptSession();
  const usesPlan = provider === "openai" && openAiAuthOf(draft) === "chatgpt";

  const target = (): NotesTarget => {
    if (provider === "local") return { provider: "local", model: "" };
    if (provider === "ollama") {
      return { provider, model: connection.ollamaModel.trim(), endpoint: connection.ollamaEndpoint.trim() };
    }
    if (provider === "custom") {
      return { provider, model: (draft.enhancement_custom_model ?? "").trim(), endpoint: connection.customBaseUrl.trim() };
    }
    return { provider, model: connection.currentModelValue };
  };
  const next = target();
  const typedKey = connection.credential.localApiKey.trim();
  const ready =
    provider === "local" ||
    (provider === "ollama" && !!next.model && !!next.endpoint) ||
    (provider === "custom" && !!next.model && !!next.endpoint) ||
    (usesPlan && chatgpt.status.state === "signed_in" && !!next.model) ||
    (!usesPlan && !!PROVIDER_KEY_FIELD[provider] && !!typedKey && !!next.model);

  const save = async () => {
    if (!ready || saving) return;
    setSaving(true);
    setError(null);
    try {
      if (!(await connectionConsent(next))) {
        // Back to the picker with nothing saved.
        setSaving(false);
        return;
      }
      const extra: Partial<AppConfig> = {};
      const keyField = PROVIDER_KEY_FIELD[provider];
      const keyChanged = !usesPlan && !!keyField && !!typedKey && typedKey !== getStoredKeyForProvider(config, provider);
      // The OpenAI auth choice is shared with Enhancement, like its key slot.
      if (provider === "openai" && openAiAuthOf(draft) !== openAiAuthOf(config)) {
        extra.enhancement_openai_auth = openAiAuthOf(draft);
      }
      if (keyField && keyChanged) (extra as Record<string, unknown>)[keyField] = typedKey;
      if (provider === "anthropic") {
        const workspace = connection.workspace.draft;
        if (keyChanged || workspace !== (config.enhancement_anthropic_workspace_id ?? "")) {
          extra.enhancement_anthropic_workspace_id = workspace;
        }
      }
      if (JSON.stringify(draft.enhancement_saved_models ?? {}) !== JSON.stringify(config.enhancement_saved_models ?? {})) {
        extra.enhancement_saved_models = draft.enhancement_saved_models;
      }
      // An endpoint equal to Enhancement's is stored as "" so it keeps following it.
      const enhancementEndpoint =
        provider === "ollama"
          ? (config.enhancement_ollama_endpoint || DEFAULT_OLLAMA_ENDPOINT)
          : provider === "custom"
            ? (config.enhancement_custom_base_url ?? "")
            : "";
      const saved = next.endpoint && next.endpoint === enhancementEndpoint ? { ...next, endpoint: "" } : next;
      await onSave(saved, extra);
    } catch (err) {
      console.error(`[Meetings] notes model save failed error_type=${errorType(err)}`);
      setError("Couldn't save these settings. Try again.");
      setSaving(false);
    }
  };

  return (
    <Frame
      labelledBy="notes-model-dialog-heading"
      title="Change notes model"
      confirmLabel="Use for notes"
      busy={!ready || saving}
      width={540}
      qa="notes-model-dialog"
      onConfirm={() => void save()}
      onCancel={onCancel}
      // While the privacy notice is open over the picker, Escape belongs to it.
      onEscape={() => {
        if (!saving) onCancel();
      }}
    >
      <p className="text-[12.5px] text-steel leading-[1.55]">Notes use this model. Dictation keeps its own.</p>
      <div className="mt-4" style={FIELD_EDGES}>
        <ConnectionControls
          config={draft}
          onConfigChange={merge}
          mode="notes"
          connection={connection}
          chatgpt={chatgpt}
          onProviderPicked={(picked: ProviderValue) => {
            const patch: Partial<AppConfig> = { enhancement_provider: picked };
            if (picked === "gemini" && info?.recommended?.provider === "gemini") {
              patch.enhancement_gemini_model = info.recommended.model;
            }
            merge(patch);
          }}
        />
      </div>
      {provider === "local" && (
        <div className="mt-3">
          <Banner tone="warn">
            <b>Gemma isn't reliable for meeting notes yet.</b> Check its notes against the transcript.
          </Banner>
        </div>
      )}
      {error && (
        <p role="alert" className="mt-3 text-[11.5px]" style={{ color: "var(--color-rose-text)" }}>
          {error}
        </p>
      )}
    </Frame>
  );
}
