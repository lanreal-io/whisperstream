import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { Badge } from "../../components/Badge";
import { SecondaryButton } from "../../components/SecondaryButton";
import { PrivacyModal } from "../../components/PrivacyModal";
import { getBYOKConsentContext, recordBYOKConsent } from "../../lib/api/consent";
import type { AppConfig } from "../../lib/api/config";
import {
  connectNotesProvider,
  getNotesProviderNotice,
  MeetingApiError,
  type NotesModelInfo,
  type NotesProviderNotice,
} from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { ChevronGlyph } from "./icons";
import { WhereBadge } from "./NotesProfileMenu";
import { ConnectNotesProviderDialog, notesProviderKeyLink } from "./MeetingDialogs";
import { providerLabel } from "./meetingFormat";
import { MenuItem, popSurface, useDismiss } from "./ui";

// The notes model setting, separate from dictation: "Same as Enhancement" (the
// default), the Customizable model on this device, or a model from a connected
// cloud provider's packaged catalog. Page-private to Meetings.

export interface NotesModelChoice {
  /** "" follows Enhancement, "local", or a cloud provider id. */
  provider: string;
  model: string;
}

export const CUSTOMIZABLE_LABEL = "Customizable model (Gemma)";
const SAME_LABEL = "Same as Enhancement";

export function notesModelChoice(config: Pick<AppConfig, "meeting_notes_provider" | "meeting_notes_model">): NotesModelChoice {
  const provider = config.meeting_notes_provider ?? "";
  return { provider, model: provider && provider !== "local" ? (config.meeting_notes_model ?? "") : "" };
}

/** A catalog label for a cloud model id, or the id itself when unlisted. */
export function cloudModelLabel(info: NotesModelInfo | null, provider: string, model: string): string {
  const row = info?.providers.find((p) => p.id === provider)?.models.find((m) => m.id === model);
  return row?.label ?? model;
}

/** Where notes go with this choice: Lockdown and "local" stay on the device. */
export function choiceWhere(info: NotesModelInfo | null, choice: NotesModelChoice): "Local" | "Cloud" {
  if (info?.lockdown) return "Local";
  if (choice.provider === "local") return "Local";
  if (choice.provider) return "Cloud";
  return info?.enhancement.kind === "cloud" ? "Cloud" : "Local";
}

export function choiceLabel(info: NotesModelInfo | null, choice: NotesModelChoice): string {
  if (!choice.provider) return SAME_LABEL;
  if (choice.provider === "local") return CUSTOMIZABLE_LABEL;
  return cloudModelLabel(info, choice.provider, choice.model);
}

function WhereTag({ where }: { where: "Local" | "Cloud" }) {
  return <WhereBadge profile={{ kind: where === "Cloud" ? "cloud" : "local" }} />;
}

/**
 * Applies a notes model choice. A cloud model first needs the connection's own
 * privacy permission for that exact provider and model (the same notice and
 * record Enhancement uses); without it, the canonical PrivacyModal asks and
 * nothing changes on Cancel. Only the notes model fields are written: dictation
 * and its connection stay as they are. The meeting-notes consent still comes at
 * the first cloud draft.
 */
export function useNotesModelChooser(apply: (choice: NotesModelChoice) => void | Promise<void>) {
  const [pending, setPending] = useState<NotesModelChoice | null>(null);

  const choose = async (choice: NotesModelChoice) => {
    if (!choice.provider || choice.provider === "local") {
      await apply(choice);
      return;
    }
    try {
      const context = await getBYOKConsentContext({ provider: choice.provider, model: choice.model });
      if (context.has_consent) {
        await apply(choice);
        return;
      }
    } catch (err) {
      // The modal loads the notice itself and shows its own retry.
      console.warn(`[Meetings] notes model consent lookup failed error_type=${errorType(err)}`);
    }
    setPending(choice);
  };

  const consentModal = pending
    ? createPortal(
        <PrivacyModal
          provider={pending.provider}
          model={pending.model}
          onConfirm={async (context) => {
            await recordBYOKConsent(context);
            await apply({ provider: context.provider, model: context.model });
            setPending(null);
          }}
          onCancel={() => setPending(null)}
        />,
        document.body,
      )
    : null;

  return { choose, consentModal };
}

/** Config patch that sets only the notes model. */
export function notesModelPatch(choice: NotesModelChoice): Partial<AppConfig> {
  return {
    meeting_notes_provider: choice.provider,
    meeting_notes_model: choice.provider && choice.provider !== "local" ? choice.model : "",
  };
}

/** Dismissal id for the suggestion of one model, kept with other offers. */
export function suggestionDismissId(suggestion: { provider: string; model: string }): string {
  return `meeting-notes-model:${suggestion.provider}:${suggestion.model}`;
}

/** Shared picker trigger for Meeting settings and the Drafted by bar. */
export function NotesModelPicker({
  info,
  choice,
  onSelect,
  onConnectProvider,
  compact,
}: {
  info: NotesModelInfo | null;
  choice: NotesModelChoice;
  onSelect: (choice: NotesModelChoice) => void;
  /** Connect the recommended model's provider in place. */
  onConnectProvider: (target: { provider: string; model: string; label: string }) => void;
  /** The Drafted by bar's smaller trigger. */
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLSpanElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(open, [btnRef, panelRef], () => setOpen(false));
  const label = choiceLabel(info, choice);
  const where = choiceWhere(info, choice);
  const size = compact ? "h-[26px] pl-2.5 pr-2 text-[12px]" : "h-8 pl-3 pr-2.5 text-[12.5px]";
  return (
    <>
      <span ref={btnRef} className="inline-flex">
        <SecondaryButton
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={`Notes model, ${label}`}
          disabled={info === null}
          onClick={() => setOpen((o) => !o)}
          className={`inline-flex items-center gap-1.5 rounded-full font-medium text-slate whitespace-nowrap ${size}`}
        >
          <span>{label}</span>
          {info && <WhereBadge profile={{ kind: where === "Cloud" ? "cloud" : "local" }} />}
          <span className="text-steel">
            <ChevronGlyph size={11} />
          </span>
        </SecondaryButton>
      </span>
      {open && info && (
        <AnchoredPopover anchorRef={btnRef} align={compact ? "left" : "right"} width={340} gap={6}>
          <NotesModelMenu
            panelRef={panelRef}
            info={info}
            choice={choice}
            onSelect={(next) => {
              setOpen(false);
              onSelect(next);
            }}
            onConnectProvider={(target) => {
              setOpen(false);
              onConnectProvider(target);
            }}
          />
        </AnchoredPopover>
      )}
    </>
  );
}

/** What "Same as Enhancement" uses now: a model label, or the device model. */
export function enhancementCurrent(info: NotesModelInfo): string {
  if (info.lockdown || info.enhancement.kind === "local") return CUSTOMIZABLE_LABEL;
  const { provider, model } = info.enhancement;
  return model ? cloudModelLabel(info, provider, model) : providerLabel(provider);
}

/** The shared Dropdown's `dividerBefore` hairline (Enhancement's local
 *  models use it): groups split by a line, no headings, since every row
 *  carries its Local or Cloud badge. */
function GroupDivider() {
  return <div role="separator" aria-hidden="true" className="mx-3 my-1.5 h-px" style={{ background: "var(--divider)" }} />;
}

const moreClass =
  "w-full flex items-center gap-1.5 px-2 py-1.5 rounded-[10px] text-[12px] text-left text-steel cursor-pointer hover:text-slate hover:bg-[color-mix(in_srgb,var(--color-frost)_12%,transparent)]";

/** The notes model menu: Same as Enhancement; the local model; then cloud:
 *  the recommended model, each connected provider's current model and More
 *  models for the full catalog. A recommended model without a key connects in
 *  place. */
export function NotesModelMenu({
  panelRef,
  info,
  choice,
  onSelect,
  onConnectProvider,
}: {
  panelRef: React.RefObject<HTMLDivElement | null>;
  info: NotesModelInfo;
  choice: NotesModelChoice;
  onSelect: (choice: NotesModelChoice) => void;
  onConnectProvider: (target: { provider: string; model: string; label: string }) => void;
}) {
  const [more, setMore] = useState(false);
  const isSelected = (provider: string, model = "") => choice.provider === provider && choice.model === model;
  const rec = info.lockdown ? null : (info.recommended ?? null);
  const recConnected = !!rec && info.providers.some((p) => p.id === rec.provider);
  // Each connected provider's current model, then the chosen model if it is
  // none of the rows above, so the selection is always visible.
  const shown = new Set<string>(rec ? [`${rec.provider}:${rec.model}`] : []);
  const quick: NotesModelChoice[] = [];
  for (const p of info.lockdown ? [] : info.providers) {
    const model = p.current_model;
    if (model && !shown.has(`${p.id}:${model}`)) {
      shown.add(`${p.id}:${model}`);
      quick.push({ provider: p.id, model });
    }
  }
  if (!info.lockdown && choice.provider && choice.provider !== "local" && !shown.has(`${choice.provider}:${choice.model}`)) {
    quick.push(choice);
  }
  return (
    <div
      ref={panelRef}
      role="menu"
      aria-label="Notes model"
      className="p-2 max-h-[420px] overflow-y-auto"
      style={popSurface}
      data-ui-qa-floating="notes-model-menu"
    >
      <div className="text-[13px] font-medium text-slate px-2 pt-1 pb-1.5">Notes model</div>
      <MenuItem role="menuitemradio" selected={isSelected("")} onClick={() => onSelect({ provider: "", model: "" })}>
        <span className="flex-1 min-w-0">
          Same as Enhancement <span className="text-steel">(current: {enhancementCurrent(info)})</span>
        </span>
        <WhereTag where={choiceWhere(info, { provider: "", model: "" })} />
      </MenuItem>
      <GroupDivider />
      <MenuItem role="menuitemradio" selected={isSelected("local")} onClick={() => onSelect({ provider: "local", model: "" })}>
        <span className="flex-1 min-w-0">
          {CUSTOMIZABLE_LABEL}
          {!info.local_ready && <span className="block text-[11px] text-steel mt-px">Download it in Enhancement first.</span>}
        </span>
        <WhereTag where="Local" />
      </MenuItem>
      {info.lockdown ? (
        <div className="text-[11px] text-steel px-2 pt-1.5 pb-1 leading-relaxed">Lockdown keeps notes on this device.</div>
      ) : (
        <>
          {(rec || quick.length > 0 || info.providers.length > 0) && <GroupDivider />}
          {rec &&
            (recConnected ? (
              <MenuItem
                role="menuitemradio"
                selected={isSelected(rec.provider, rec.model)}
                onClick={() => onSelect({ provider: rec.provider, model: rec.model })}
              >
                <span className="flex-1 min-w-0">{rec.label}</span>
                <Badge label="Recommended" tone="frost" size="sm" />
                <WhereTag where="Cloud" />
              </MenuItem>
            ) : (
              <MenuItem onClick={() => onConnectProvider(rec)}>
                <span className="flex-1 min-w-0">
                  {rec.label}
                  <span className="block text-[11px] text-steel mt-px">Add a {providerShortName(rec.provider)} API key</span>
                </span>
                <Badge label="Recommended" tone="frost" size="sm" />
              </MenuItem>
            ))}
          {quick.map((q) => (
            <MenuItem key={`${q.provider}:${q.model}`} role="menuitemradio" selected={isSelected(q.provider, q.model)} onClick={() => onSelect(q)}>
              <span className="flex-1 min-w-0">{cloudModelLabel(info, q.provider, q.model)}</span>
              <WhereTag where="Cloud" />
            </MenuItem>
          ))}
          {info.providers.length > 0 && (
            <>
              <button type="button" aria-expanded={more} onClick={() => setMore((v) => !v)} className={moreClass}>
                More models...
                <span className={`inline-flex transition-transform duration-150 ${more ? "rotate-180" : ""}`}>
                  <ChevronGlyph size={10} />
                </span>
              </button>
              {more &&
                info.providers.map((provider) => (
                  <div key={provider.id} role="group" aria-label={providerLabel(provider.id)}>
                    {provider.models.map((m) => (
                      <MenuItem
                        key={m.id}
                        role="menuitemradio"
                        selected={isSelected(provider.id, m.id)}
                        onClick={() => onSelect({ provider: provider.id, model: m.id })}
                      >
                        <span className="flex-1 min-w-0">{m.label}</span>
                        <WhereTag where="Cloud" />
                      </MenuItem>
                    ))}
                  </div>
                ))}
            </>
          )}
        </>
      )}
    </div>
  );
}


/** Short provider names for the connect flow ("Gemini", not "Google Gemini"). */
export function providerShortName(provider: string): string {
  return provider === "gemini" ? "Gemini" : providerLabel(provider);
}

const KEY_OWNER: Record<string, string> = { gemini: "Google", openai: "OpenAI", anthropic: "Anthropic" };

/**
 * The in-place connect flow: loads both canonical notices, then one backend
 * call checks and saves the key, records both consents and sets only the
 * notes model. `onConnected` mirrors the new notes model into the page's
 * config.
 */
export function useConnectNotesProvider(onConnected: (choice: NotesModelChoice) => void | Promise<void>) {
  const [target, setTarget] = useState<{ provider: string; model: string; label: string } | null>(null);
  const [notice, setNotice] = useState<NotesProviderNotice | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = (next: { provider: string; model: string; label: string }) => {
    setTarget(next);
    setNotice(null);
    setError(null);
    getNotesProviderNotice(next.provider, next.model)
      .then(setNotice)
      .catch((err) => {
        console.error(`[Meetings] notes provider notice failed error_type=${errorType(err)}`);
        setError("Couldn't load the privacy notice. Close this and try again.");
      });
  };

  const connect = async (apiKey: string) => {
    if (!target) return;
    setBusy(true);
    setError(null);
    try {
      if (!notice) return;
      await connectNotesProvider({
        provider: target.provider,
        model: target.model,
        api_key: apiKey,
        connection_context_token: notice.connection_context_token,
        connection_dialog_text: notice.connection_dialog_text,
        notes_dialog_text: notice.notes_dialog_text,
      });
      await onConnected({ provider: target.provider, model: target.model });
      setTarget(null);
    } catch (err) {
      console.error(`[Meetings] notes provider connect failed error_type=${errorType(err)}`);
      const name = providerShortName(target.provider);
      const code = err instanceof MeetingApiError ? err.code : null;
      setError(
        code === "invalid_key"
          ? `${KEY_OWNER[target.provider] ?? name} didn't accept this key. Check it and try again.`
          : code === "consent_changed"
            ? "The privacy notice changed. Close this and try again."
            : code === "lockdown_active"
              ? "Lockdown keeps notes on this device, so cloud models can't be connected."
              : code === "connection_failed"
                ? `Couldn't reach ${name}. Check your connection and try again.`
                : `Couldn't connect ${name}. Try again.`,
      );
    } finally {
      setBusy(false);
    }
  };

  const dialog = target ? (
    <ConnectNotesProviderDialog
      provider={target.provider}
      providerName={providerShortName(target.provider)}
      modelLabel={target.label}
      keyLink={notesProviderKeyLink(target.provider)}
      notice={notice}
      busy={busy}
      error={error}
      onConnect={(key) => void connect(key)}
      onCancel={() => setTarget(null)}
    />
  ) : null;

  return { open, dialog };
}
