import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { Badge } from "../../components/Badge";
import { HoverTooltip } from "../../components/HoverTooltip";
import { PrivacyModal } from "../../components/PrivacyModal";
import { SecondaryButton } from "../../components/SecondaryButton";
import { getBYOKConsentContext, recordBYOKConsent } from "../../lib/api/consent";
import type { AppConfig } from "../../lib/api/config";
import { getNotesProfiles, recordNotesConsent, type NotesModelInfo, type NotesProfilesResponse } from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { getStoredKeyForProvider } from "../enhancement/providerMetadata";
import { ChevronGlyph, WarnGlyph } from "./icons";
import { NotesConsentDialog } from "./MeetingDialogs";
import { NotesModelDialog } from "./NotesModelDialog";
import { WhereBadge } from "./NotesProfileMenu";
import { popSurface, useDismiss } from "./ui";

// Who drafts meeting notes, separate from dictation: the notes model (option 1,
// Gemini 4 Helium until changed), Same as Enhancement (option 2) or Don't
// draft notes (option 3). Shared by the first-visit setup, Meeting settings and
// the Drafted by chip. Page-private to Meetings.

export type NotesMode = "model" | "enhancement" | "off";

/** Option 1's model. `endpoint` is Ollama/custom only; "" uses Enhancement's. */
export interface NotesTarget {
  provider: string;
  model: string;
  endpoint?: string;
}

export const CUSTOMIZABLE_LABEL = "Customizable model (Gemma)";
export const SAME_LABEL = "Same as Enhancement";
export const OFF_LABEL = "Don't draft notes";
const DEFAULT_TARGET: NotesTarget = { provider: "gemini", model: "gemini-4-helium" };

/** Providers whose model needs an API key in its own slot. */
const KEYED = new Set(["gemini", "openai", "anthropic"]);
const OWNER: Record<string, string> = { gemini: "Google", openai: "OpenAI", anthropic: "Anthropic" };
const SHORT: Record<string, string> = { gemini: "Gemini", openai: "OpenAI", anthropic: "Anthropic", ollama: "Ollama" };
const FINE_TUNED_LABEL: Record<string, string> = { "stream-1-mini": "Stream-1 Mini", "stream-1": "Stream-1" };

/** "Stream-1 Mini" or "Stream-1" for a fine-tuned local model id. */
export function fineTunedLabel(modelId: string): string {
  return FINE_TUNED_LABEL[modelId] ?? "Stream-1";
}

/** "Gemini", "OpenAI", "Ollama"; a custom endpoint is named as one. */
export function providerShortName(provider: string): string {
  if (provider === "custom") return "your custom endpoint";
  return SHORT[provider] ?? provider;
}

/** The chosen option: the stored mode, else the backend's, else following Enhancement. */
export function notesMode(config: Pick<AppConfig, "meeting_notes_mode">, info: NotesModelInfo | null): NotesMode {
  return config.meeting_notes_mode ?? info?.mode ?? "enhancement";
}

/** Option 1's model: the stored notes model, or the recommended one. */
export function notesTarget(
  config: Pick<AppConfig, "meeting_notes_provider" | "meeting_notes_model" | "meeting_notes_endpoint">,
  info: NotesModelInfo | null,
): NotesTarget {
  const provider = config.meeting_notes_provider ?? "";
  if (!provider) {
    const rec = info?.recommended;
    return rec ? { provider: rec.provider, model: rec.model } : DEFAULT_TARGET;
  }
  return {
    provider,
    model: provider === "local" ? "" : (config.meeting_notes_model ?? ""),
    endpoint: provider === "ollama" || provider === "custom" ? (config.meeting_notes_endpoint ?? "") : "",
  };
}

/** Config patch that saves option 1's model (and, unless `mode` is null, selects it). */
export function notesTargetPatch(target: NotesTarget, mode: NotesMode | null = "model"): Partial<AppConfig> {
  const endpointed = target.provider === "ollama" || target.provider === "custom";
  return {
    ...(mode ? { meeting_notes_mode: mode } : {}),
    meeting_notes_provider: target.provider,
    meeting_notes_model: target.provider === "local" ? "" : target.model,
    meeting_notes_endpoint: endpointed ? (target.endpoint ?? "") : "",
  };
}

/** The provider has a key (or needs none). */
export function targetConnected(config: AppConfig, info: NotesModelInfo | null, provider: string): boolean {
  if (!KEYED.has(provider)) return true;
  return !!getStoredKeyForProvider(config, provider) || !!info?.providers.some((p) => p.id === provider);
}

/** Leaves the device: everything but the Customizable model. Ollama and custom
 *  endpoints are never Local, wherever they run. */
function isRemote(provider: string): boolean {
  return provider !== "local" && provider !== "";
}

/** A catalog label for a model id, or the id itself when unlisted. */
export function cloudModelLabel(info: NotesModelInfo | null, provider: string, model: string): string {
  const row = info?.providers.find((p) => p.id === provider)?.models.find((m) => m.id === model);
  if (row) return row.label;
  if (info?.recommended?.provider === provider && info.recommended.model === model) return info.recommended.label;
  if (provider === "gemini" && model === DEFAULT_TARGET.model) return "Gemini 4 Helium";
  if (provider === "gemini" && model === "gemini-4-hydrogen") return "Gemini 4 Hydrogen";
  return model;
}

function isRecommended(info: NotesModelInfo | null, target: NotesTarget): boolean {
  const rec = info?.recommended;
  if (rec && rec.provider === target.provider && rec.model === target.model) return true;
  return !!info?.providers
    .find((p) => p.id === target.provider)
    ?.models.some((m) => m.id === target.model && m.notes_recommended);
}

export interface OptionView {
  name: string;
  where: "Local" | "Cloud" | null;
  note: string;
  recommended?: boolean;
  gemma?: boolean;
  disabled?: boolean;
}

/** How option 1 reads for its model (locked copy). */
export function describeTarget(config: AppConfig, info: NotesModelInfo | null, target: NotesTarget): OptionView {
  const p = target.provider;
  if (p === "local") return { name: CUSTOMIZABLE_LABEL, where: "Local", note: "Runs on this device.", gemma: true };
  if (p === "ollama") return { name: `${target.model} (Ollama)`, where: "Cloud", note: "Sends the transcript to your Ollama server." };
  if (p === "custom") return { name: target.model, where: "Cloud", note: "Sends the transcript to your custom endpoint." };
  return {
    name: cloudModelLabel(info, p, target.model),
    where: "Cloud",
    recommended: isRecommended(info, target),
    note: targetConnected(config, info, p)
      ? `Sends the transcript to ${OWNER[p] ?? providerShortName(p)} to write notes.`
      : `Add a ${providerShortName(p)} API key to use it.`,
  };
}

/** How Same as Enhancement reads for what Enhancement uses now. */
export function describeSame(info: NotesModelInfo | null): OptionView {
  if (!info) return { name: SAME_LABEL, where: null, note: "" };
  const e = info.enhancement;
  if (e.fine_tuned) {
    const model = fineTunedLabel(e.local_model || e.model);
    return { name: SAME_LABEL, where: null, note: `${model} can't draft notes.`, disabled: true };
  }
  if (e.kind === "local") return { name: SAME_LABEL, where: "Local", note: `Uses ${CUSTOMIZABLE_LABEL} now.`, gemma: true };
  const model =
    e.provider === "ollama"
      ? `${e.model} (Ollama)`
      : e.model
        ? cloudModelLabel(info, e.provider, e.model)
        : providerShortName(e.provider);
  return { name: SAME_LABEL, where: "Cloud", note: `Uses ${model} now.` };
}

/** Dismissal id for the suggestion of one model, kept with other offers. */
export function suggestionDismissId(suggestion: { provider: string; model: string }): string {
  return `meeting-notes-model:${suggestion.provider}:${suggestion.model}`;
}

const GEMMA_TIP_LABEL = "Gemma isn't reliable for meeting notes yet. Check its notes against the transcript.";

/** The gold warning icon wherever Gemma drafts notes; hover and focus show
 *  the Gemma banner's words. */
export function GemmaWarningIcon() {
  return (
    <HoverTooltip
      side="auto"
      width="w-60"
      focusVisibleClassName="group-focus-within:opacity-100"
      content={
        <>
          <b className="font-medium">Gemma isn't reliable for meeting notes yet.</b> Check its notes against the transcript.
        </>
      }
    >
      <span
        role="img"
        tabIndex={0}
        aria-label={GEMMA_TIP_LABEL}
        className="inline-flex cursor-help rounded-full"
        style={{ color: "var(--color-gold-deep)" }}
        data-testid="gemma-warning-icon"
      >
        <WarnGlyph size={14} />
      </span>
    </HoverTooltip>
  );
}

function Radio({ checked }: { checked: boolean }) {
  return (
    <span
      aria-hidden="true"
      className="w-4 h-4 rounded-full shrink-0 flex items-center justify-center"
      style={checked ? { background: "var(--accent-fill)" } : { border: "1.5px solid color-mix(in srgb, var(--color-steel) 55%, transparent)" }}
    >
      {checked && <span className="w-1.5 h-1.5 rounded-full bg-white" />}
    </span>
  );
}

const cardIdle =
  "bg-[var(--surface-control)] border-[var(--border-hairline-steel)] [[data-theme=dark]_&]:bg-[var(--surface-row)]";
const cardHover = "hover:bg-[var(--surface-hover)] [[data-theme=dark]_&]:hover:bg-[var(--surface-row-hover)]";
const cardChecked =
  "bg-[color-mix(in_srgb,var(--color-frost)_13%,transparent)] border-[color-mix(in_srgb,var(--color-frost)_55%,transparent)] [[data-theme=dark]_&]:bg-[color-mix(in_srgb,var(--color-frost)_16%,transparent)] [[data-theme=dark]_&]:border-[color-mix(in_srgb,var(--color-frost)_50%,transparent)]";

/** One radio card. The hit area is the radio itself, so the warning icon and
 *  Change model sit beside it as their own controls. */
function OptionCard({
  view,
  checked,
  onSelect,
  tail,
  after,
  testId,
}: {
  view: OptionView;
  checked: boolean;
  onSelect?: () => void;
  tail?: ReactNode;
  after?: ReactNode;
  testId?: string;
}) {
  const disabled = !!view.disabled;
  const activate = () => {
    if (!disabled) onSelect?.();
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === " " || e.key === "Enter") {
      e.preventDefault();
      activate();
    }
  };
  return (
    <div data-testid={testId}>
      <div
        className={`flex items-center rounded-[14px] border transition-colors duration-150 ${checked ? cardChecked : `${cardIdle} ${disabled ? "" : cardHover}`} ${disabled ? "opacity-55" : ""}`}
      >
        <div
          role="radio"
          tabIndex={disabled ? -1 : 0}
          aria-checked={checked}
          aria-disabled={disabled || undefined}
          onClick={activate}
          onKeyDown={onKey}
          className={`flex-1 min-w-0 flex items-center gap-[11px] text-left py-[9px] pl-3 ${tail ? "" : "pr-3"} rounded-[14px] ${disabled ? "cursor-default" : "cursor-pointer"}`}
        >
          <Radio checked={checked} />
          <span className="flex-1 min-w-0">
            <span className="flex items-center gap-1.5 flex-wrap text-[13px] text-slate">
              <span>{view.name}</span>
              {view.recommended && <Badge label="Recommended" tone="frost" size="sm" />}
              {view.where && <WhereBadge profile={{ kind: view.where === "Cloud" ? "cloud" : "local" }} />}
              {view.gemma && <GemmaWarningIcon />}
            </span>
            {view.note && <span className="block text-[11.5px] text-steel mt-px">{view.note}</span>}
          </span>
        </div>
        {tail && <span className="px-2.5 flex items-center shrink-0">{tail}</span>}
      </div>
      {after}
    </div>
  );
}

export interface NotesModelOptionsProps {
  config: AppConfig;
  info: NotesModelInfo | null;
  /** The selected option, or null for none (setup with nothing preselected). */
  selected: NotesMode | null;
  onSelect: (mode: NotesMode) => void;
  onChangeModel: () => void;
  labelledBy: string;
  /** The Drafted by menu leaves out Don't draft notes. */
  includeOff?: boolean;
  /** Below option 1 (setup's Gemma download and speed check). */
  modelAfter?: ReactNode;
}

/** The notes options as radio cards: the notes model with Change model,
 *  Same as Enhancement, Don't draft notes. Under Lockdown: the fixed
 *  Customizable model and Don't draft notes. */
export function NotesModelOptions({
  config,
  info,
  selected,
  onSelect,
  onChangeModel,
  labelledBy,
  includeOff = true,
  modelAfter,
}: NotesModelOptionsProps) {
  const off = (
    <OptionCard
      testId="notes-option-off"
      view={{ name: OFF_LABEL, where: null, note: "Keeps the transcript and your own notes. Nothing is sent." }}
      checked={selected === "off"}
      onSelect={() => onSelect("off")}
    />
  );
  if (info?.lockdown) {
    return (
      <div className="flex flex-col gap-1.5 mt-2.5" role="radiogroup" aria-labelledby={labelledBy}>
        <OptionCard
          testId="notes-option-model"
          view={{ name: CUSTOMIZABLE_LABEL, where: "Local", note: "Lockdown keeps notes on this device.", gemma: true }}
          checked={selected !== null && selected !== "off"}
          onSelect={() => onSelect("model")}
          after={modelAfter}
        />
        {includeOff && off}
      </div>
    );
  }
  const target = notesTarget(config, info);
  return (
    <div className="flex flex-col gap-1.5 mt-2.5" role="radiogroup" aria-labelledby={labelledBy}>
      <OptionCard
        testId="notes-option-model"
        view={describeTarget(config, info, target)}
        checked={selected === "model"}
        onSelect={() => onSelect("model")}
        tail={
          <SecondaryButton
            type="button"
            disabled={info === null}
            onClick={onChangeModel}
            className="h-7 px-[11px] rounded-full text-[12px] font-medium text-slate whitespace-nowrap"
          >
            Change model
          </SecondaryButton>
        }
        after={modelAfter}
      />
      <OptionCard
        testId="notes-option-enhancement"
        view={describeSame(info)}
        checked={selected === "enhancement"}
        onSelect={() => onSelect("enhancement")}
      />
      {includeOff && off}
    </div>
  );
}

type Answer<T> = { resolve: (value: T) => void };

/**
 * Applies notes choices with their consents, in the order legal requires:
 * the connection's own privacy permission (PrivacyModal, before any key is
 * saved or checked), then the save, then the meeting-notes notice when the
 * backend reports the saved route needs it ("Allow" records it; "Not now"
 * keeps the choice and records nothing, so Start meeting asks later).
 * Only notes fields and key slots are written: Enhancement's provider, model
 * and on/off never change.
 */
export function useNotesModelFlow({
  config,
  info,
  commit,
  onInfo,
  onApplied,
}: {
  config: AppConfig;
  info: NotesModelInfo | null;
  commit: (patch: Partial<AppConfig>) => Promise<void> | void;
  /** Fresh notes info after a save. */
  onInfo?: (res: NotesProfilesResponse) => void;
  /** After a choice is saved (and any notice answered). */
  onApplied?: (mode: NotesMode, target: NotesTarget | null) => void;
}) {
  const [privacy, setPrivacy] = useState<(NotesTarget & Answer<boolean>) | null>(null);
  // `name` is for the title; `provider` and `model` bind the record.
  const [notice, setNotice] = useState<({ name: string; provider: string; model: string; lines: string[]; busy: boolean } & Answer<void>) | null>(null);
  const [dialog, setDialog] = useState<{ initial: NotesTarget; selectOnSave: boolean; askNotice: boolean; resolve: (saved: boolean) => void } | null>(null);

  /** The connection permission for a remote target; false when declined. */
  const connectionConsent = async (target: NotesTarget): Promise<boolean> => {
    if (!isRemote(target.provider)) return true;
    try {
      const context = await getBYOKConsentContext({
        provider: target.provider,
        model: target.model,
        ...(target.endpoint ? { endpoint: target.endpoint } : {}),
        source: "notes",
      });
      if (context.has_consent) return true;
    } catch (err) {
      // The modal loads the notice itself and shows its own retry.
      console.warn(`[Meetings] notes connection consent lookup failed error_type=${errorType(err)}`);
    }
    return new Promise<boolean>((resolve) => setPrivacy({ ...target, resolve }));
  };

  /** Ask the meeting-notes notice when the saved route needs it. */
  const askNotice = async (): Promise<void> => {
    let res: NotesProfilesResponse;
    try {
      res = await getNotesProfiles();
    } catch (err) {
      console.error(`[Meetings] notes info refresh failed error_type=${errorType(err)}`);
      return;
    }
    onInfo?.(res);
    const needed = res.notes_model?.meeting_consent;
    if (!needed || res.notes_model?.lockdown) return;
    await new Promise<void>((resolve) =>
      setNotice({ name: providerShortName(needed.provider), provider: needed.provider, model: needed.model, lines: needed.lines, busy: false, resolve }),
    );
  };

  /** Save a choice. Returns false when the connection permission was declined. */
  const apply = async (
    mode: NotesMode,
    target: NotesTarget | null,
    extra: Partial<AppConfig> = {},
    { notice: ask = true }: { notice?: boolean } = {},
  ): Promise<boolean> => {
    if (mode === "model" && target && !info?.lockdown && !(await connectionConsent(target))) return false;
    await commit({
      ...extra,
      ...(mode === "model" && target && !info?.lockdown ? notesTargetPatch(target) : { meeting_notes_mode: mode }),
    });
    if (ask && mode !== "off") await askNotice();
    onApplied?.(mode, mode === "model" ? target : null);
    return true;
  };

  /** Open Change notes model. Resolves true when Use for notes saved. */
  const openDialog = (
    initial: NotesTarget = notesTarget(config, info),
    { selectOnSave = true, askNotice: ask = true }: { selectOnSave?: boolean; askNotice?: boolean } = {},
  ): Promise<boolean> => new Promise((resolve) => setDialog({ initial, selectOnSave, askNotice: ask, resolve }));

  /** Pick an option in settings or the chip: option 1 without its key opens
   *  the dialog with the key field ready. */
  const select = async (mode: NotesMode): Promise<boolean> => {
    if (mode !== "model") return apply(mode, null);
    if (info?.lockdown) {
      return apply(config.meeting_notes_provider ? "model" : "enhancement", null);
    }
    const target = notesTarget(config, info);
    if (!targetConnected(config, info, target.provider)) return openDialog(target);
    return apply("model", target);
  };

  /** Use one model for notes (a suggestion or the Gemma banner's offer). */
  const useTarget = async (target: NotesTarget): Promise<boolean> => {
    if (!targetConnected(config, info, target.provider)) return openDialog(target);
    return apply("model", target);
  };

  const elements = (
    <>
      {dialog && (
        <NotesModelDialog
          config={config}
          info={info}
          initial={dialog.initial}
          connectionConsent={connectionConsent}
          onCancel={() => {
            dialog.resolve(false);
            setDialog(null);
          }}
          onSave={async (target, extra) => {
            const { selectOnSave, askNotice: ask, resolve } = dialog;
            await commit({ ...extra, ...notesTargetPatch(target, selectOnSave ? "model" : null) });
            setDialog(null);
            if (selectOnSave && ask) await askNotice();
            if (selectOnSave) onApplied?.("model", target);
            resolve(true);
          }}
        />
      )}
      {privacy &&
        createPortal(
          <PrivacyModal
            provider={privacy.provider}
            model={privacy.model}
            source="notes"
            ollamaEndpoint={privacy.provider === "ollama" ? privacy.endpoint || undefined : undefined}
            customBaseUrl={privacy.provider === "custom" ? privacy.endpoint || undefined : undefined}
            onConfirm={async (context) => {
              await recordBYOKConsent(context, "notes");
              privacy.resolve(true);
              setPrivacy(null);
            }}
            onCancel={() => {
              privacy.resolve(false);
              setPrivacy(null);
            }}
          />,
          document.body,
        )}
      {notice && (
        <NotesConsentDialog
          variant="choice"
          provider={notice.name}
          lines={notice.lines}
          busy={notice.busy}
          onAccept={async () => {
            setNotice({ ...notice, busy: true });
            try {
              await recordNotesConsent(notice.provider, notice.model);
              onInfo?.(await getNotesProfiles());
            } catch (err) {
              console.error(`[Meetings] notes consent failed error_type=${errorType(err)}`);
            }
            notice.resolve();
            setNotice(null);
          }}
          onCancel={() => {
            // Not now keeps the model choice; nothing is recorded or sent.
            notice.resolve();
            setNotice(null);
          }}
        />
      )}
    </>
  );

  return { apply, select, useTarget, openDialog, elements };
}

/** The Drafted by chip: the notes choice by name, opening a menu with the
 *  notes model and Same as Enhancement. Don't draft notes stays in Meeting
 *  settings, since this meeting is already drafted. */
export function NotesModelPicker({
  config,
  info,
  onSelect,
  onChangeModel,
}: {
  config: AppConfig;
  info: NotesModelInfo | null;
  onSelect: (mode: NotesMode) => void;
  onChangeModel: () => void;
}) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLSpanElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(open, [btnRef, panelRef], () => setOpen(false));
  const view = currentChoiceView(config, info);
  return (
    <>
      <span ref={btnRef} className="inline-flex">
        <SecondaryButton
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={`Notes model, ${view.name}`}
          disabled={info === null}
          onClick={() => setOpen((o) => !o)}
          className="inline-flex items-center gap-1.5 rounded-full font-medium text-slate whitespace-nowrap h-[26px] pl-2.5 pr-2 text-[12px]"
        >
          <span>{view.name}</span>
          {info && view.where && <WhereBadge profile={{ kind: view.where === "Cloud" ? "cloud" : "local" }} />}
          <span className="text-steel">
            <ChevronGlyph size={11} />
          </span>
        </SecondaryButton>
      </span>
      {open && info && (
        <AnchoredPopover anchorRef={btnRef} align="left" width={400} gap={6}>
          <div ref={panelRef} role="menu" aria-label="Notes model" className="p-2" style={popSurface} data-ui-qa-floating="notes-model-menu">
            <div id="notes-model-menu-heading" className="text-[13px] font-medium text-slate px-1.5 pt-1 pb-0">
              Notes model
            </div>
            <NotesModelOptions
              config={config}
              info={info}
              selected={notesMode(config, info)}
              includeOff={false}
              labelledBy="notes-model-menu-heading"
              onSelect={(mode) => {
                setOpen(false);
                onSelect(mode);
              }}
              onChangeModel={() => {
                setOpen(false);
                onChangeModel();
              }}
            />
          </div>
        </AnchoredPopover>
      )}
    </>
  );
}

/** What notes use now, for the chip: Lockdown's device model, Don't draft
 *  notes, Same as Enhancement or the notes model. */
export function currentChoiceView(config: AppConfig, info: NotesModelInfo | null): { name: string; where: "Local" | "Cloud" | null } {
  if (info?.lockdown) return { name: CUSTOMIZABLE_LABEL, where: "Local" };
  const mode = notesMode(config, info);
  if (mode === "off") return { name: OFF_LABEL, where: null };
  if (mode === "enhancement") {
    const where = info?.enhancement.kind === "cloud" ? "Cloud" : info ? "Local" : null;
    return { name: SAME_LABEL, where };
  }
  const v = describeTarget(config, info, notesTarget(config, info));
  return { name: v.name, where: v.where };
}
