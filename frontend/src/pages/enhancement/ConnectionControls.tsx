import { useEffect, useRef, useState, type ReactNode, type Ref } from "react";
import type { AppConfig } from "../../lib/api/config";
import { type EnhancementModel, getEnhancementModels } from "../../lib/api/enhancement";
import { errorType } from "../../lib/logCapture";
import { CloudModelPicker } from "../../components/CloudModelPicker";
import { type DropdownOption, Dropdown } from "../../components/Dropdown";
import { ApiKeyField } from "./ApiKeyField";
import { ProviderDropdown } from "./ProviderDropdown";
import { type StatusState } from "./connectionStatus";
import { useProviderCredential } from "./useProviderCredential";
import { useAnthropicWorkspace } from "./useAnthropicWorkspace";
import { type ProviderValue, PROVIDER_HELP, PROVIDERS, isLocalOllamaEndpoint } from "./providerMetadata";
import { getChatGptModels, type ChatGptModel } from "../../lib/api/openaiSignIn";
import type { ChatGptSession } from "./useChatGptSession";
import {
  ChatGptAlert, ChatGptPlanField, ChatGptSignIn, ConnectWithTrack,
  type OpenAiAuth,
} from "./ChatGptConnect";

/**
 * Enhancement's connection controls: Provider dropdown, the provider's primary
 * field (API key, Endpoint or Base URL), the Model picker with custom ids, the
 * Anthropic Workspace ID and the helper lines.
 *
 * The controls read a config-shaped value (`AppConfig`'s `enhancement_*` fields
 * and provider key slots) and report every change as an `onConfigChange` patch
 * in that same shape, so a caller can map the patches onto other storage (the
 * meeting notes settings do). Enhancement wraps them in `ConnectionSection`.
 *
 * Enhancement-only side effects are opt-in: the caller decides what a provider
 * pick does (`onProviderPicked`; the default writes `enhancement_provider`),
 * whether "Remove key" shows, and which local-model actions exist.
 */

export type ConnectionControlsMode = "enhancement" | "notes";

/** The only local model notes mode offers (the Customizable model). */
export const NOTES_LOCAL_MODEL_ID = "gemma4-e2b-instruct";
const NOTES_LOCAL_MODEL_LABEL = "Customizable model (Gemma)";
const NOTES_LOCAL_CAPTION =
  "Meeting notes use the Customizable model. Stream-1 models clean up dictation only.";

/** Which config field holds the model id for each provider with a model picker. */
export const MODEL_FIELD_FOR_PROVIDER: Record<string, keyof AppConfig | undefined> = {
  gemini: "enhancement_gemini_model",
  openai: "enhancement_openai_model",
  anthropic: "enhancement_anthropic_model",
  custom: "enhancement_custom_model",
};

const DEFAULT_OLLAMA_ENDPOINT = "http://localhost:11434";
const DEFAULT_OLLAMA_MODEL = "llama3.2";

/** Hostname of the custom base URL, or "" when unset or unparseable. */
export function customHostFromConfig(config: AppConfig): string {
  const raw = (config.enhancement_custom_base_url || "").trim();
  if (!raw) return "";
  try { return new URL(raw).hostname; } catch { return ""; }
}

/* Text-field recipe shared with Enhancement's Advanced fields. */
export const inputBase =
  "w-full h-11 rounded-[var(--radius-input)] px-5 text-[13px] font-body text-slate placeholder:text-steel/40 outline-none transition-all duration-300";
export const inputBaseStyle: React.CSSProperties = {
  background: "var(--surface-control)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "inset 0 2px 4px rgba(0, 0, 0, 0.02)",
};
export const onInputFocus = (e: React.FocusEvent<HTMLElement>) => {
  // Option 2: focus is the single global :focus-visible outline only. The
  // fill/shadow are NOT changed on focus -- that bg lift (0.5 -> 0.85) was the
  // "dark then lighten" flash on click. outline="" just clears any stale value.
  e.currentTarget.style.outline = "";
};
export const onInputBlur = (e: React.FocusEvent<HTMLElement>) => {
  e.currentTarget.style.background = "var(--surface-control)";
  e.currentTarget.style.boxShadow = "inset 0 2px 4px rgba(0, 0, 0, 0.02)";
  e.currentTarget.style.borderColor = "var(--border-emphasis)";
};

const noop = () => {};

export interface UseConnectionControlsOptions {
  config: AppConfig;
  onConfigChange: (patch: Partial<AppConfig>) => void;
  /** Lockdown forces the effective provider to Local; stored values persist. */
  isLockdown?: boolean;
  /** Receives credential status changes (key removal). Default: ignored. */
  setStatus?: (status: StatusState) => void;
  /** Called after a key is removed so consent can be refreshed. */
  onConsentChanged?: () => void;
}

export type ConnectionControlsState = ReturnType<typeof useConnectionControls>;

/**
 * The drafts and catalog behind the controls. Enhancement calls it itself
 * because its connection probe and summary read the same drafts; a caller that
 * only renders the controls can omit it and let `ConnectionControls` own one.
 */
export function useConnectionControls({
  config,
  onConfigChange,
  isLockdown = false,
  setStatus = noop,
  onConsentChanged = noop,
}: UseConnectionControlsOptions) {
  // Under Lockdown the key field still resolves against the STORED provider so
  // the stored key is preserved for restore-on-off.
  const activeProvider = config.enhancement_provider || "local";
  const currentProvider = isLockdown ? "local" : activeProvider;
  const isOllama = currentProvider === "ollama";
  const isCustom = currentProvider === "custom";

  const credential = useProviderCredential({
    config, activeProvider, onConfigChange, onConsentChanged, setStatus,
  });
  const workspace = useAnthropicWorkspace({
    config,
    credentialContext: JSON.stringify([activeProvider, credential.storedKey, credential.storedKeyFingerprint]),
    active: activeProvider === "anthropic" && !isLockdown,
    onConfigChange,
  });

  // Ollama endpoint + model.
  const [ollamaEndpoint, setOllamaEndpoint] = useState(
    config.enhancement_ollama_endpoint || DEFAULT_OLLAMA_ENDPOINT
  );
  const [ollamaModel, setOllamaModel] = useState(
    config.enhancement_ollama_model || DEFAULT_OLLAMA_MODEL
  );
  const ollamaDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Custom provider base URL (free-text, mirrors the Ollama pattern).
  const [customBaseUrl, setCustomBaseUrl] = useState(
    config.enhancement_custom_base_url || ""
  );
  const customDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (customDebounceRef.current) clearTimeout(customDebounceRef.current);
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
  }, []);

  useEffect(() => {
    setOllamaEndpoint(config.enhancement_ollama_endpoint || DEFAULT_OLLAMA_ENDPOINT);
    setOllamaModel(config.enhancement_ollama_model || DEFAULT_OLLAMA_MODEL);
  }, [config.enhancement_ollama_endpoint, config.enhancement_ollama_model]);

  useEffect(() => {
    setCustomBaseUrl(config.enhancement_custom_base_url || "");
  }, [config.enhancement_custom_base_url, config.enhancement_custom_model]);

  const handleOllamaEndpointChange = (value: string) => {
    setOllamaEndpoint(value);
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
    ollamaDebounceRef.current = setTimeout(() => {
      onConfigChange({ enhancement_ollama_endpoint: value });
    }, 1000);
  };
  const handleOllamaModelChange = (value: string) => {
    setOllamaModel(value);
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
    ollamaDebounceRef.current = setTimeout(() => {
      onConfigChange({ enhancement_ollama_model: value });
    }, 1000);
  };
  const handleCustomBaseUrlChange = (value: string) => {
    setCustomBaseUrl(value);
    if (customDebounceRef.current) clearTimeout(customDebounceRef.current);
    customDebounceRef.current = setTimeout(() => {
      onConfigChange({ enhancement_custom_base_url: value });
    }, 1000);
  };
  const commitOllamaEndpoint = () => {
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
    onConfigChange({ enhancement_ollama_endpoint: ollamaEndpoint });
  };
  const commitOllamaModel = () => {
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
    onConfigChange({ enhancement_ollama_model: ollamaModel });
  };
  const commitCustomBaseUrl = () => {
    if (customDebounceRef.current) clearTimeout(customDebounceRef.current);
    onConfigChange({ enhancement_custom_base_url: customBaseUrl });
  };
  /** Flush the active provider's endpoint drafts into one patch now. */
  const flushDrafts = () => {
    if (customDebounceRef.current) clearTimeout(customDebounceRef.current);
    if (ollamaDebounceRef.current) clearTimeout(ollamaDebounceRef.current);
    if (activeProvider === "custom") onConfigChange({ enhancement_custom_base_url: customBaseUrl });
    if (activeProvider === "ollama") onConfigChange({ enhancement_ollama_endpoint: ollamaEndpoint, enhancement_ollama_model: ollamaModel });
  };

  // Typed but not yet saved: the saved connection no longer describes the view.
  const draftsPending = credential.keyDraftPending || workspace.pending
    || (activeProvider === "custom" && customBaseUrl !== (config.enhancement_custom_base_url || ""))
    || (activeProvider === "ollama" && (
      ollamaEndpoint !== (config.enhancement_ollama_endpoint || DEFAULT_OLLAMA_ENDPOINT)
      || ollamaModel !== (config.enhancement_ollama_model || DEFAULT_OLLAMA_MODEL)
    ));

  // Model picker catalog (cloud providers only; Ollama uses its own free-text field).
  const [providerModels, setProviderModels] = useState<EnhancementModel[]>([]);
  useEffect(() => {
    if (currentProvider === "local" || isOllama || isCustom) {
      setProviderModels([]);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const r = await getEnhancementModels(currentProvider as "gemini" | "openai" | "anthropic");
        if (cancelled) return;
        setProviderModels(r.bundled);
      } catch (err) {
        console.warn(`[Enhancement] provider model fetch failed error_type=${errorType(err)}`);
        if (!cancelled) {
          setProviderModels([]);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [currentProvider, isOllama, isCustom]);

  const currentModelField = MODEL_FIELD_FOR_PROVIDER[currentProvider];
  const currentModelValue = currentModelField
    ? ((config[currentModelField] as string | undefined) || "")
    : "";

  return {
    activeProvider,
    currentProvider,
    isLockdown,
    credential,
    workspace,
    ollamaEndpoint,
    ollamaModel,
    customBaseUrl,
    handleOllamaEndpointChange,
    handleOllamaModelChange,
    handleCustomBaseUrlChange,
    commitOllamaEndpoint,
    commitOllamaModel,
    commitCustomBaseUrl,
    flushDrafts,
    draftsPending,
    providerModels,
    currentModelField,
    currentModelValue,
  };
}

/** The Local provider's model picker and Provider-row actions, built by the caller. */
export interface LocalModelControls {
  /** Picker rows. Notes mode keeps only `NOTES_LOCAL_MODEL_ID`'s row (synthesized when absent). */
  options?: DropdownOption<string>[];
  /** Selected local model id. Ignored in notes mode. */
  value?: string;
  /** Row picked. Ignored in notes mode (one row). */
  onSelect?: (id: string) => void;
  /** Show the picker. Default: more than one option. Notes mode always shows it. */
  showSelector?: boolean;
  /** One helper line under the picker (or under Provider when the picker is hidden). */
  auxiliary?: ReactNode;
  /** Per-row download/delete action, as Enhancement's `ModelRowActions`. */
  renderOptionAction?: (option: DropdownOption<string>) => ReactNode;
  /** Bump to open the picker programmatically. */
  openRequest?: number;
  pickerRef?: Ref<HTMLDivElement>;
  panelOverflow?: "auto" | "visible";
  /** The Provider dropdown's Local row: is the model on disk. Default true. */
  installed?: boolean;
  /** Show the Local row's managed download/delete affordance. Default false. */
  managed?: boolean;
  /** Model id the Local row's delete targets. */
  currentModelId?: string;
  onDelete?: (modelId: string) => void;
  /** Local row's download glyph. The dropdown closes first. */
  onDownload?: () => void;
}

export interface ConnectionControlsProps {
  /** Config-shaped value: `enhancement_*` fields and provider key slots. */
  config: AppConfig;
  /** Every change, as a patch in the same shape. Key and workspace patches
   *  target the shared provider slots. */
  onConfigChange: (patch: Partial<AppConfig>) => void;
  /** "notes": Local offers only the Customizable model with its caption, and
   *  the cloud picker's Recommended badge follows `notes_recommended`. */
  mode?: ConnectionControlsMode;
  /** State from `useConnectionControls`, when the caller also reads it.
   *  Omitted: the component owns one built from `config`/`onConfigChange`. */
  connection?: ConnectionControlsState;
  /** Used only when `connection` is omitted. */
  isLockdown?: boolean;
  /** Status channel for credential and dropdown errors. Default: ignored. */
  setStatus?: (status: StatusState) => void;
  /** Used only when `connection` is omitted. */
  onConsentChanged?: () => void;
  /** Provider pick. Default: `onConfigChange({ enhancement_provider })`, with
   *  no DataLeavesDialog, consent or benchmark step. */
  onProviderPicked?: (provider: ProviderValue) => void;
  /** Show "Remove key" under the API key. Default: true in enhancement mode,
   *  false in notes mode (removal clears Enhancement's key and turns it off). */
  allowRemoveKey?: boolean;
  local?: LocalModelControls;
  /** Provider value -> reason the row is unavailable. */
  disabledProviders?: Record<string, string>;
  /** Provider value -> explanation shown on an available row. */
  providerExplanations?: Record<string, string>;
  /** Workspace error for the current credential, shown under the field. */
  workspaceError?: string;
  /** The app's Sign in with ChatGPT session. Present: OpenAI offers Connect
   *  with ChatGPT plan / API key. Omitted: OpenAI shows only the key field. */
  chatgpt?: ChatGptSession;
  /** Sign out was clicked; the caller confirms. Default: sign out at once. */
  onRequestSignOut?: () => void;
}

/** The OpenAI auth choice a config holds. */
export function openAiAuthOf(config: AppConfig): OpenAiAuth {
  return config.enhancement_openai_auth === "chatgpt" ? "chatgpt" : "api_key";
}

export function ConnectionControls(props: ConnectionControlsProps) {
  return props.connection
    ? <ConnectionControlsView {...props} connection={props.connection} />
    : <OwnedConnectionControls {...props} />;
}

function OwnedConnectionControls(props: ConnectionControlsProps) {
  const connection = useConnectionControls({
    config: props.config,
    onConfigChange: props.onConfigChange,
    isLockdown: props.isLockdown,
    setStatus: props.setStatus,
    onConsentChanged: props.onConsentChanged,
  });
  return <ConnectionControlsView {...props} connection={connection} />;
}

function ConnectionControlsView({
  config,
  onConfigChange,
  mode = "enhancement",
  connection,
  setStatus = noop,
  onProviderPicked,
  allowRemoveKey = mode === "enhancement",
  local,
  disabledProviders,
  providerExplanations,
  workspaceError,
  chatgpt,
  onRequestSignOut,
}: ConnectionControlsProps & { connection: ConnectionControlsState }) {
  const notes = mode === "notes";
  const {
    activeProvider, currentProvider, isLockdown, credential, workspace,
    ollamaEndpoint: localOllamaEndpoint, ollamaModel: localOllamaModel,
    customBaseUrl: localCustomBaseUrl, providerModels, currentModelField, currentModelValue,
  } = connection;
  const { storedKey, storedKeyFingerprint, localApiKey, handleApiKeyChange, handleApiKeyBlur, handleRemoveKey } = credential;
  const isOllama = currentProvider === "ollama";
  const isCustom = currentProvider === "custom";
  const customHost = customHostFromConfig(config);
  const ollamaEndpoint = localOllamaEndpoint.trim();
  const providerHelp = PROVIDER_HELP[currentProvider];
  const currentProviderLabel =
    PROVIDERS.find((p) => p.value === currentProvider)?.label ?? currentProvider;

  const [providerDropdownOpen, setProviderDropdownOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);

  // Close dropdown on outside click (same pattern as Audio.tsx).
  useEffect(() => {
    if (!providerDropdownOpen) return;
    const handler = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setProviderDropdownOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [providerDropdownOpen]);

  useEffect(() => {
    if (workspaceError && workspace.visible) {
      workspaceRef.current?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    }
  }, [workspaceError, workspace.visible]);

  // Sign in with ChatGPT: OpenAI only, and only when the caller passes the session.
  const openAiAuth = openAiAuthOf(config);
  const usesPlan = !!chatgpt && currentProvider === "openai" && openAiAuth === "chatgpt";
  const planState = chatgpt?.status.state ?? "signed_out";
  const hasAccount = usesPlan && (planState === "signed_in" || planState === "expired");
  const planSignedIn = usesPlan && planState === "signed_in";
  const [accountModels, setAccountModels] = useState<ChatGptModel[]>([]);
  useEffect(() => {
    if (!planSignedIn) { setAccountModels([]); return; }
    let cancelled = false;
    getChatGptModels()
      .then((models) => { if (!cancelled) setAccountModels(models); })
      .catch(() => { if (!cancelled) setAccountModels([]); });
    return () => { cancelled = true; };
  }, [planSignedIn]);

  // Connecting on the plan keeps only models the account offers: a stale
  // choice (an API-key model, an old default) moves to the plan's pick.
  useEffect(() => {
    if (!planSignedIn || !accountModels.length || !providerModels.length || !currentModelField) return;
    if (accountModels.some((m) => m.id === currentModelValue)) return;
    const plan = accountModels.find((m) => providerModels.find((p) => p.id === m.id)?.plan_recommended);
    onConfigChange({ [currentModelField]: (plan ?? accountModels[0]).id } as Partial<AppConfig>);
  }, [planSignedIn, accountModels, providerModels, currentModelValue]);

  const pickProvider = onProviderPicked
    ?? ((provider: ProviderValue) => onConfigChange({ enhancement_provider: provider }));

  // Local picker rows. Notes mode offers exactly one: the Customizable model.
  const localOptions: DropdownOption<string>[] = notes
    ? [(() => {
        const row = local?.options?.find((option) => option.value === NOTES_LOCAL_MODEL_ID);
        return { ...(row ?? { value: NOTES_LOCAL_MODEL_ID }), label: NOTES_LOCAL_MODEL_LABEL, disabled: false };
      })()]
    : local?.options ?? [];
  const localValue = notes ? NOTES_LOCAL_MODEL_ID : local?.value ?? "";
  const showLocalModelSelector = notes || (local?.showSelector ?? localOptions.length > 1);
  const localModelAuxiliary = currentProvider === "local" ? local?.auxiliary ?? null : null;

  // Curated catalog rows; CloudModelPicker adds the saved custom IDs. Notes
  // mode marks the catalog's notes model instead of the dictation pick.
  const catalogRows: EnhancementModel[] = planSignedIn && accountModels.length
    ? accountModels.map((row) => ({
        ...(providerModels.find((m) => m.id === row.id) ?? {}),
        id: row.id,
        label: providerModels.find((m) => m.id === row.id)?.label ?? row.label,
      }) as EnhancementModel)
    : providerModels;
  const cloudModelOptions: DropdownOption<string>[] = [
    ...catalogRows.map((m) => ({
      value: m.id,
      label: m.label,
      badges: (planSignedIn ? m.plan_recommended : notes ? m.notes_recommended : m.recommended)
        ? [{ label: "Recommended", tone: "frost" as const }]
        : [],
    })),
  ];

  const cloudPicker = (
    <CloudModelPicker
      key={currentProvider}
      value={currentModelValue}
      catalog={isCustom ? [] : cloudModelOptions}
      saved={config.enhancement_saved_models?.[currentProvider] ?? []}
      onChange={(model, saved) => {
        if (!currentModelField) return;
        onConfigChange({
          [currentModelField]: model,
          enhancement_saved_models: {
            ...config.enhancement_saved_models,
            [currentProvider]: saved,
          },
        } as Partial<AppConfig>);
      }}
    />
  );

  // The API-key label + field + its "Remove key" action, bundled so removal sits
  // WITH the field wherever it lands (round 03): cloud puts the key in the top
  // row, custom in the full-width stack below — the action follows the field
  // rather than floating at the card bottom. Used by both; rendered for neither
  // local (no key) nor ollama (no key).
  const apiKeyBlock = (
    <div>
      <div className="text-[11px] text-steel font-medium mb-1">API key</div>
      <ApiKeyField
        value={localApiKey}
        storedKey={storedKey}
        fingerprint={storedKeyFingerprint}
        provider={activeProvider}
        inputBase={inputBase}
        inputBaseStyle={inputBaseStyle}
        onChange={(value) => { workspace.reset(); handleApiKeyChange(value); }}
        onBlur={handleApiKeyBlur}
        onFocus={onInputFocus}
        onBlurCapture={onInputBlur}
      />
      {allowRemoveKey && localApiKey && (
        <div className="flex justify-end mt-1.5">
          <button
            onClick={() => { workspace.reset(); void handleRemoveKey(); }}
            className="text-[11px] text-steel/70 hover:text-rose transition-colors cursor-pointer"
          >
            Remove key
          </button>
        </div>
      )}
    </div>
  );

  return (
    <>
      <div className="grid grid-cols-[150px_1fr] gap-3 items-start">
        <div>
          <div className="text-[11px] text-steel font-medium mb-1">Provider</div>
          <ProviderDropdown
            purpose={mode === "notes" ? "notes" : "dictation"}
            ref={dropdownRef}
            open={providerDropdownOpen}
            setOpen={setProviderDropdownOpen}
            currentLabel={currentProviderLabel}
            currentValue={currentProvider}
            customHost={customHost}
            ollamaEndpoint={ollamaEndpoint}
            onProviderPicked={pickProvider}
            setStatus={setStatus}
            localModelInstalled={local?.installed ?? true}
            localModelManaged={local?.managed ?? false}
            currentLocalModelId={local?.currentModelId ?? localValue}
            onDeleteLocalModel={local?.onDelete ?? noop}
            lockdown={isLockdown}
            onDownloadLocal={() => {
              setProviderDropdownOpen(false);
              local?.onDownload?.();
            }}
            disabledProviders={disabledProviders}
            providerExplanations={providerExplanations}
          />
          {/* Subtext slot under the dropdown: Cloud/Ollama show their
              PROVIDER_HELP link here. Custom's OpenAI-compatible caption is
              rendered full-width below the grid instead (too long for the
              150px Provider column). Local shows its helper here only when
              there is no model picker. */}
          {!usesPlan && providerHelp?.url && providerHelp?.label ? (
            <p className="text-[11px] leading-relaxed mt-1.5">
              <a
                href={providerHelp.url}
                target="_blank"
                rel="noopener noreferrer"
                className="hover:underline"
                style={{ color: "var(--color-frost-deep)" }}
              >
                {providerHelp.label} →
              </a>
            </p>
          ) : null}
          {!showLocalModelSelector && localModelAuxiliary}
        </div>
        {/* Right column: the provider's PRIMARY connection field. The 1fr cell
            is always reserved so the dropdown width never shifts across
            providers. Cloud's API key here keeps cloud visually unchanged. */}
        <div>
          {isCustom && (
            <div>
              <div className="text-[11px] text-steel font-medium mb-1">Base URL</div>
              <input
                type="text"
                value={localCustomBaseUrl}
                onChange={(e) => connection.handleCustomBaseUrlChange(e.target.value)}
                onBlur={connection.commitCustomBaseUrl}
                placeholder="https://openrouter.ai/api/v1"
                aria-label="Base URL"
                className={inputBase}
                style={inputBaseStyle}
                onFocus={onInputFocus}
                onBlurCapture={onInputBlur}
              />
            </div>
          )}
          {isOllama && (
            <div>
              <div className="text-[11px] text-steel font-medium mb-1">Endpoint</div>
              <input
                type="text"
                value={localOllamaEndpoint}
                onChange={(e) => connection.handleOllamaEndpointChange(e.target.value)}
                onBlur={connection.commitOllamaEndpoint}
                placeholder="http://localhost:11434"
                aria-label="Endpoint"
                className={inputBase}
                style={inputBaseStyle}
                onFocus={onInputFocus}
                onBlurCapture={onInputBlur}
              />
            </div>
          )}
          {chatgpt && currentProvider === "openai" && !planSignedIn && (
            <ConnectWithTrack
              value={openAiAuth}
              onChange={(value) => onConfigChange({ enhancement_openai_auth: value })}
            />
          )}
          {planSignedIn && (
            <ChatGptPlanField
              status={chatgpt.status}
              onSignOut={onRequestSignOut ?? (() => { void chatgpt.signOut(); })}
            />
          )}
          {usesPlan && !hasAccount && (
            <ChatGptSignIn
              status={chatgpt.status}
              busy={chatgpt.busy}
              onSignIn={() => { void chatgpt.signIn(); }}
              onReopen={() => { void chatgpt.reopen(); }}
              onCancel={() => { void chatgpt.cancel(); }}
              caption={notes ? "Uses your Plus or Pro plan. Enhancement can use this sign-in too." : undefined}
            />
          )}
          {!usesPlan && !isCustom && !isOllama && currentProvider !== "local" && (
            chatgpt && currentProvider === "openai" ? <div className="mt-3">{apiKeyBlock}</div> : apiKeyBlock
          )}
          {/* Local: the model picker is the primary field (design.md,
              Stream-1 Mini), built on the shared `Dropdown`: a one-line
              trigger, two-line rows in the panel only, and one
              keyboard-reachable download/delete action per row. With a
              single choice the cell stays empty and the helper line sits
              under Provider instead. */}
          {currentProvider === "local" && showLocalModelSelector && (
            <div ref={local?.pickerRef}>
              <div className="text-[11px] text-steel font-medium mb-1">Model</div>
              <Dropdown
                value={localValue}
                options={localOptions}
                onChange={notes ? noop : (local?.onSelect ?? noop)}
                ariaLabel="Local model"
                triggerClassName="w-full relative overflow-hidden"
                optionActionsFocusable
                openRequest={local?.openRequest}
                // Two public rows need room for the Gemma and delete hover bubbles,
                // so the short list may overflow its panel. Developer candidate
                // registries can grow, so they keep internal scrolling.
                panelOverflow={local?.panelOverflow ?? "visible"}
                renderOptionAction={local?.renderOptionAction}
              />
              {localModelAuxiliary}
            </div>
          )}
        </div>
      </div>

      {notes && currentProvider === "local" && <p className="text-[11px] text-steel leading-relaxed mt-1.5">
        {NOTES_LOCAL_CAPTION}
      </p>}

      {(isCustom || isOllama) && <p className="text-[11px] text-steel leading-relaxed mt-1.5">
        Use HTTPS for remote servers. HTTP is allowed only for a server on this device.
      </p>}
      {isOllama && <p className="text-[11px] text-steel leading-relaxed mt-1.5">
        {isLocalOllamaEndpoint(localOllamaEndpoint) ? "Server on this device; may use cloud models" : "Processing depends on the server and model"}
      </p>}

      {/* Custom: the OpenAI-compatible helper spans the FULL width under the
          Provider + Base URL row, so it fits the longer caption (it was being
          trimmed in the narrow 150px Provider column). */}
      {isCustom && (
        <p className="text-[11px] text-steel leading-relaxed mt-1.5">
          <a
            href="https://platform.openai.com/docs/api-reference/chat"
            target="_blank"
            rel="noopener noreferrer"
            className="hover:underline"
            style={{ color: "var(--color-frost-deep)" }}
          >
            OpenAI-compatible Chat Completions
          </a>
        </p>
      )}

      {/* Full-width fields below the grid (round 03). Ollama and Custom shed
          their old cramped narrow-column stacks: every field beyond the primary
          one stretches the full content width (matching cloud's Model picker).
          Cloud is unchanged (its API key stays in the grid; its Model <select>
          is already the full-width block below). */}
      {isOllama && (
        <div className="mt-2">
          <div className="text-[11px] text-steel font-medium mb-1">Model</div>
          <input
            type="text"
            value={localOllamaModel}
            onChange={(e) => connection.handleOllamaModelChange(e.target.value)}
            onBlur={connection.commitOllamaModel}
            placeholder="llama3.2"
            aria-label="Model"
            className={inputBase}
            style={inputBaseStyle}
            onFocus={onInputFocus}
            onBlurCapture={onInputBlur}
          />
        </div>
      )}
      {isCustom && (
        <div className="space-y-2 mt-2">
          <div>
            <div className="text-[11px] text-steel font-medium mb-1">Model</div>
            {cloudPicker}
          </div>
          {apiKeyBlock}
        </div>
      )}

      {usesPlan && (
        <ChatGptAlert
          status={chatgpt.status}
          busy={chatgpt.busy}
          onSignIn={() => { void chatgpt.signIn(); }}
          onUseApiKey={() => onConfigChange({ enhancement_openai_auth: "api_key" })}
        />
      )}

      {/* Cloud model picker for non-Ollama, non-local providers. */}
      {!isOllama && !isCustom && currentProvider !== "local" && (
        <div className="mt-3">
          <div className="text-[11px] text-steel font-medium mb-2">Model</div>
          {usesPlan && !hasAccount ? (
            <div
              aria-disabled="true"
              className={`${inputBase} flex items-center text-steel/70 opacity-60 cursor-default`}
              style={inputBaseStyle}
            >
              Sign in to see your models
            </div>
          ) : cloudPicker}
        </div>
      )}

      {chatgpt && isLockdown && activeProvider === "openai" && openAiAuth === "chatgpt"
        && chatgpt.status.state === "signed_in" && (
        <p className="text-[11px] text-steel leading-relaxed mt-1.5">
          Your ChatGPT sign-in is kept. It's used again when Lockdown Mode is off.
        </p>
      )}

      {workspace.visible && (
        <div className="mt-3" ref={workspaceRef}>
          <label htmlFor="enhancement-workspace" className="block text-[11px] text-steel font-medium mb-1">Workspace ID</label>
          <input
            id="enhancement-workspace"
            type="text"
            value={workspace.draft}
            onChange={(event) => workspace.change(event.target.value)}
            onBlur={() => workspace.flush()}
            onKeyDown={(event) => { if (event.key === "Enter") workspace.flush(); }}
            onFocus={onInputFocus}
            onBlurCapture={onInputBlur}
            placeholder="Paste Workspace ID"
            autoComplete="off"
            spellCheck={false}
            aria-describedby={`enhancement-workspace-help${workspaceError ? " enhancement-workspace-error" : ""}`}
            aria-invalid={workspaceError ? true : undefined}
            className={inputBase}
            style={inputBaseStyle}
          />
          <div className="flex items-start justify-between gap-3 mt-1.5">
            <p id="enhancement-workspace-help" className="text-[11px] text-steel leading-relaxed">
              Find it in Anthropic Console. A workspace-scoped API key does not need this field.
            </p>
            <button type="button" aria-label="Clear Workspace ID" onClick={workspace.clear}
              disabled={!workspace.draft && !config.enhancement_anthropic_workspace_id}
              className="text-[11px] text-steel/70 hover:text-rose transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-default shrink-0">
              Clear
            </button>
          </div>
          {workspaceError && <p id="enhancement-workspace-error" className="text-[11px] text-rose leading-relaxed mt-1.5">{workspaceError}</p>}
        </div>
      )}
    </>
  );
}
