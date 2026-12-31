import { useEffect, useRef, useState } from "react";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { HoverTooltip } from "../../components/HoverTooltip";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import { CopyGlyph } from "../../components/CopyGlyph";
import { MarkdownText } from "../../components/MarkdownText";
import type { AppConfig } from "../../lib/api/config";
import type { MeetingRecord, NoteItem, NotesModelInfo, NotesProfile, NotesSection, NotesSectionId } from "../../lib/api/meetings";
import { fineTunedLabel, NotesModelPicker, type NotesMode } from "./notesModel";
import { CheckGlyph, ChevronGlyph, InfoGlyph, LinkGlyph, MicGlyph, NoteGlyph, PlusGlyph, SparkleGlyph, WarnGlyph } from "./icons";
import { NotesProfileMenu, profileWhere } from "./NotesProfileMenu";
import { CHANGED_LABEL, SECTION_ORDER, SECTION_TITLES, hasDraftedNotes } from "./meetingClipboard";
import { formatClock, noteSpeakerNames, providerLabel, renderNoteText, resolveSpeakerId, spkFill, spkInk, spkVar, storeNoteText } from "./meetingFormat";
import { Banner, frostInk, smallButton, tileSurface, useDismiss } from "./ui";

// Notes tab: drafted summary, topics, decisions and action items (editable), the
// user's own notes, the "Drafted by" profile control with Redraft, and the
// draft card when nothing is drafted yet. Drafted text names people through
// speaker placeholders ("{s2}"): shown and edited as current names, saved back
// as placeholders. All text here is meeting content.

export type NotesProblem =
  | "needs_customizable_model"
  | "enhancement_unavailable"
  | "notes_model_unavailable"
  | "notes_off"
  | "enhancement_cannot_draft"
  | "insufficient_memory"
  | "no_transcript"
  | "provider_quota"
  | "provider_model_unavailable"
  | "provider_key_rejected"
  | "failed"
  | null;

interface NotesViewProps {
  record: MeetingRecord;
  names: Record<string, string>;
  tints: Record<string, number>;
  profiles: NotesProfile[] | null;
  /** Profile picked in the menu (defaults to the meeting's, then the setting). */
  selectedProfileId: string;
  onSelectProfile: (id: string) => void;
  drafting: boolean;
  /** Nothing was transcribed: no notes to draft. */
  noSpeech?: boolean;
  progress: { done: number; total: number } | null;
  problem: NotesProblem;
  onDraft: () => void;
  onSaveSections: (sections: NotesSection[]) => void;
  onSaveNotes: (notes: string) => void;
  onJump: (seconds: number) => void;
  onManageProfiles: () => void;
  /** Opens the notes profile editor for this profile, in place. */
  onEditStyle?: (profileId: string) => void;
  /** The notes model beside the profile in the Drafted by bar. */
  notesModel?: {
    config: AppConfig;
    info: NotesModelInfo | null;
    onSelect: (mode: NotesMode) => void;
    onChangeModel: () => void;
  };
  /** Don't draft notes is chosen: no Draft notes card or Redraft; Your notes
   *  stands alone with a line pointing to Meeting settings. */
  draftingOff?: boolean;
  onOpenSettings: () => void;
  /** One banner above drafted notes: the Gemma reliability warning (with the
   *  recommended model when one can be offered), or a better notes model to
   *  offer. Never applied by itself. */
  suggestion?: NotesBannerContent | null;
  onUseSuggestion?: () => void;
  onDismissSuggestion?: () => void;
  /** Copies a self-contained notes prompt with the transcript for another AI;
   *  resolves false when it couldn't. Absent when there is no transcript. The
   *  Your notes editor then opens, ready for the reply. */
  onCopyPrompt?: () => Promise<boolean>;
}

/** Quiet frost text button for "Copy a prompt" in the Notes card and bar. */
export const COPY_PROMPT_LABEL = "Copy AI prompt";
export const COPY_PROMPT_TIP = "Copies the transcript with instructions. Paste it into any AI to get meeting notes.";

/** The one "Copy AI prompt" control, wherever Notes offers it: a small
 *  secondary button like Copy transcript, with the tooltip that explains it. */
function CopyPromptButton({ onClick, className = smallButton }: { onClick: () => void; className?: string }) {
  return (
    <HoverTooltip content={COPY_PROMPT_TIP} side="auto" width="w-60">
      <SecondaryButton type="button" onClick={onClick} className={className}>
        <CopyGlyph size={13} />
        {COPY_PROMPT_LABEL}
      </SecondaryButton>
    </HoverTooltip>
  );
}

const ORDER: NotesSectionId[] = SECTION_ORDER;

/** Why a profile can't draft at all (button disabled), by the route's reason. */
const BLOCKED_TIP: Record<string, string> = {
  needs_customizable_model: "Stream-1 Mini can't draft notes. Download the Customizable model, or use a cloud model.",
  enhancement_unavailable: "To draft notes, turn on Enhancement and connect a provider.",
  notes_off: "Notes drafting is off. Change in Meeting settings.",
};

export function draftBlockedTip(profile: NotesProfile | null): string | null {
  if (!profile || profile.usable) return null;
  // A notes model chosen in Meeting settings names its own fix.
  if (profile.reason === "notes_model_unavailable") {
    return `Connect ${providerLabel(profile.provider)} in Enhancement, or choose another notes model in Meeting settings.`;
  }
  if (profile.reason === "needs_customizable_model" && profile.source === "notes") {
    return "Download the Customizable model in Enhancement, or choose another notes model in Meeting settings.";
  }
  if (profile.reason === "enhancement_cannot_draft") {
    return `${fineTunedLabel(profile.model)} can't draft notes. Choose another notes model in Meeting settings.`;
  }
  return BLOCKED_TIP[profile.reason ?? ""] ?? null;
}

export function NotesView(props: NotesViewProps) {
  const { record, profiles, selectedProfileId, drafting, problem, draftingOff = false } = props;
  // Your notes' editor; `copied` after Copy a prompt, ready for the reply.
  const [editor, setEditor] = useState<{ copied: boolean } | null>(null);
  const copyPrompt = props.onCopyPrompt
    ? async () => {
        if (await props.onCopyPrompt?.()) setEditor({ copied: true });
      }
    : undefined;
  const drafted = hasDraftedNotes(record);
  const profile = profiles?.find((p) => p.id === selectedProfileId) ?? null;
  const changedProfile = drafted && !!record.profile_id && selectedProfileId !== record.profile_id;
  // The notes model changed since this draft (Meeting settings, the suggestion,
  // or Enhancement when notes follow it). Older drafts didn't record theirs.
  const draftedWith = record.drafted_with ?? null;
  const changedModel =
    drafted && !!draftedWith && !!profile && (draftedWith.provider !== profile.provider || draftedWith.model !== profile.model);
  const blockedTip = draftBlockedTip(profile);
  // The cloud provider that refused a draft, by name ("Gemini"), when known.
  const provider = profile?.kind === "cloud" ? providerLabel(profile.provider) : null;
  const settingsLink = (
    <button type="button" onClick={props.onOpenSettings} className="underline underline-offset-2 cursor-pointer text-slate">
      Meeting settings
    </button>
  );

  const problemBanner =
    problem === "needs_customizable_model" ? (
      <Banner tone="warn">
        <b>Notes need the Customizable model.</b> Download it in Enhancement, or pick a cloud profile.{" "}
        <button type="button" onClick={props.onManageProfiles} className="underline underline-offset-2 cursor-pointer text-slate">
          Open Enhancement
        </button>
      </Banner>
    ) : problem === "enhancement_unavailable" ? (
      <Banner tone="err">
        This profile can't run right now. Check its connection in Enhancement.{" "}
        <button type="button" onClick={props.onManageProfiles} className="underline underline-offset-2 cursor-pointer text-slate">
          Open Enhancement
        </button>
      </Banner>
    ) : problem === "notes_model_unavailable" ? (
      <Banner tone="err">
        The notes model can't run right now. Check its connection in Enhancement, or choose another notes model in{" "}
        <button type="button" onClick={props.onOpenSettings} className="underline underline-offset-2 cursor-pointer text-slate">
          Meeting settings
        </button>
        .
      </Banner>
    ) : problem === "notes_off" ? (
      <Banner tone="info">
        Notes drafting is off.{" "}
        <button type="button" onClick={props.onOpenSettings} className="underline underline-offset-2 cursor-pointer text-slate">
          Change in Meeting settings
        </button>
      </Banner>
    ) : problem === "enhancement_cannot_draft" ? (
      <Banner tone="warn">
        <b>{fineTunedLabel(profile?.model ?? "")} can't draft notes.</b> Choose another notes model in {settingsLink}.
      </Banner>
    ) : problem === "insufficient_memory" ? (
      <Banner tone="warn">
        <b>Not enough memory to draft notes.</b> Close other apps and try again, or switch your local model to Customizable in
        Enhancement.{" "}
        <button type="button" onClick={props.onManageProfiles} className="underline underline-offset-2 cursor-pointer text-slate">
          Open Enhancement
        </button>
      </Banner>
    ) : problem === "no_transcript" ? (
      <Banner tone="warn">This meeting has no transcript, so there's nothing to draft notes from.</Banner>
    ) : problem === "provider_quota" ? (
      <Banner tone="warn">
        <b>{provider ?? "The notes provider"} has hit its usage limit.</b> Try again later, or choose another notes model in{" "}
        {settingsLink}.
      </Banner>
    ) : problem === "provider_model_unavailable" ? (
      <Banner tone="err">
        <b>Your {provider ? `${provider} ` : ""}key can't use this notes model.</b> It may need a paid plan, or it may have been
        retired. Choose another notes model in {settingsLink}.
      </Banner>
    ) : problem === "provider_key_rejected" ? (
      <Banner tone="err">
        <b>{provider ?? "The notes provider"} didn't accept your API key.</b> Check the key in Enhancement.{" "}
        <button type="button" onClick={props.onManageProfiles} className="underline underline-offset-2 cursor-pointer text-slate">
          Open Enhancement
        </button>
      </Banner>
    ) : problem === "failed" ? (
      <Banner tone="err">Couldn't draft notes. Try again.</Banner>
    ) : null;

  const profileButton = <ProfileButton {...props} profile={profile} />;
  const yoursProps = {
    notes: record.notes,
    onSave: props.onSaveNotes,
    editor,
    onEdit: () => setEditor({ copied: false }),
    onClose: () => setEditor(null),
  };
  const yours = <UserNotes {...yoursProps} />;

  // Don't draft notes: Your notes takes the Draft notes card's place.
  if (draftingOff && !drafted && !drafting && !props.noSpeech) {
    return (
      <div className="space-y-4">
        <UserNotes {...yoursProps} standalone onCopyPrompt={copyPrompt} />
        <div className="flex gap-1.5 items-center justify-center text-[11.5px] text-steel" data-testid="notes-drafting-off">
          <InfoGlyph size={13} />
          <span>
            Notes drafting is off.{" "}
            <button type="button" onClick={props.onOpenSettings} className="font-medium cursor-pointer hover:underline underline-offset-2" style={{ color: frostInk }}>
              Change in Meeting settings
            </button>
          </span>
        </div>
      </div>
    );
  }

  if (props.noSpeech && !drafted && !drafting) {
    return (
      <div className="space-y-4">
        <NoSpeechCard onOpenSettings={props.onOpenSettings} />
        {yours}
      </div>
    );
  }

  if (!drafted && !drafting) {
    return (
      <div className="space-y-4">
        {problemBanner}
        <div className="text-center px-6 pt-[26px] pb-[22px]" style={tileSurface}>
          <div
            className="w-11 h-11 rounded-[14px] mx-auto mb-3 flex items-center justify-center"
            style={{ background: "color-mix(in srgb, var(--color-frost) 14%, transparent)", color: frostInk }}
          >
            <SparkleGlyph size={20} />
          </div>
          <h4 className="text-[14px] font-medium text-slate mb-1.5">Draft notes for this meeting</h4>
          <p className="text-[12.5px] text-steel max-w-[420px] mx-auto leading-relaxed">
            Get a summary, topics, decisions and action items with owners, written from the transcript.
          </p>
          <div className="flex justify-center items-center gap-2 mt-3.5">
            {profileButton}
            {blockedTip ? (
              <HoverTooltip content={blockedTip} side="top">
                <PrimaryButton disabled className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
                  <SparkleGlyph size={14} />
                  Draft notes
                </PrimaryButton>
              </HoverTooltip>
            ) : (
              <PrimaryButton onClick={props.onDraft} className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
                <SparkleGlyph size={14} />
                Draft notes
              </PrimaryButton>
            )}
          </div>
          {copyPrompt && (
            <div className="flex justify-center mt-3">
              <CopyPromptButton onClick={() => void copyPrompt()} />
            </div>
          )}
          {blockedTip && (
            <div className="mt-3.5 text-[11.5px] text-steel">
              <button type="button" onClick={props.onManageProfiles} className="underline underline-offset-2 cursor-pointer" style={{ color: frostInk }}>
                Open Enhancement
              </button>
            </div>
          )}
        </div>
        {yours}
      </div>
    );
  }

  const step =
    props.progress && props.progress.total > 1
      ? ` part ${Math.min(props.progress.done + 1, props.progress.total)} of ${props.progress.total}`
      : "";
  return (
    <div className="space-y-4">
      {problemBanner}
      <div className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-[12px] text-steel" style={{ ...tileSurface, boxShadow: undefined }}>
        <span className="flex items-center gap-2 flex-wrap min-w-0">
          <SparkleGlyph size={14} />
          {drafting ? (
            <span role="status">
              Drafting notes{profile ? ` with ${profile.name}` : ""}...{step}
            </span>
          ) : (
            <>
              <span>Drafted by</span>
              {props.notesModel ? <ProfileButton {...props} profile={profile} hideWhere /> : profileButton}
              {props.notesModel && (
                <>
                  <span>with</span>
                  <NotesModelPicker
                    config={props.notesModel.config}
                    info={props.notesModel.info}
                    onSelect={props.notesModel.onSelect}
                    onChangeModel={props.notesModel.onChangeModel}
                  />
                </>
              )}
              {!props.notesModel && <span>Edit anything. The transcript doesn't change.</span>}
            </>
          )}
        </span>
        <span className="flex items-center gap-2 shrink-0">
          {copyPrompt && !drafting && <CopyPromptButton onClick={() => void copyPrompt()} />}
          {(changedProfile || changedModel) && !drafting && !draftingOff &&
            (blockedTip ? (
              <HoverTooltip content={blockedTip} side="bottom-left">
                <SecondaryButton type="button" disabled className={smallButton}>
                  Redraft
                </SecondaryButton>
              </HoverTooltip>
            ) : (
              <SecondaryButton type="button" onClick={props.onDraft} className={smallButton}>
                Redraft
              </SecondaryButton>
            ))}
        </span>
      </div>

      {!drafting && props.suggestion && (
        <NotesModelBanner
          content={props.suggestion}
          onUse={() => props.onUseSuggestion?.()}
          onDismiss={() => props.onDismissSuggestion?.()}
        />
      )}

      {!drafting && (
        <div>
          {ORDER.map((id) => record.sections.find((s) => s.id === id))
            .filter((s): s is NotesSection => !!s && (s.id === "action_items" || s.items.length > 0))
            .map((section, i) => (
              <SectionBlock key={section.id} section={section} first={i === 0} {...props} />
            ))}
        </div>
      )}
      <div className="pt-[18px]" style={{ borderTop: "1px solid var(--tab-rule)" }}>
        {yours}
      </div>
    </div>
  );
}

export type NotesBannerContent =
  /** Notes drafted by Gemma; `label` is the model to offer, absent under Lockdown. */
  | { kind: "gemma"; label?: string; busy?: boolean }
  /** A better notes model for a route on an older one (Flash-Lite). */
  | { kind: "upgrade"; label: string; busy?: boolean };

/** The one banner slot above drafted notes. Gold warns (Gemma drafted these),
 *  frost offers an upgrade. One action sets only the notes model; dictation is
 *  untouched. */
export function NotesModelBanner({
  content,
  onUse,
  onDismiss,
}: {
  content: NotesBannerContent;
  onUse: () => void;
  onDismiss: () => void;
}) {
  const warn = content.kind === "gemma";
  const busy = !!content.busy;
  return (
    <div
      role="region"
      aria-label={warn ? "Notes model warning" : "Notes model suggestion"}
      data-testid={warn ? "notes-model-warning" : "notes-model-suggestion"}
      className="flex items-center gap-3 px-3.5 py-2.5"
      style={{
        background: warn ? "var(--surface-caution)" : "color-mix(in srgb, var(--color-frost) 9%, transparent)",
        border: warn
          ? "1px solid color-mix(in srgb, var(--color-gold) 40%, transparent)"
          : "1px solid color-mix(in srgb, var(--color-frost) 32%, transparent)",
        borderRadius: "var(--radius-row)",
      }}
    >
      <span className="shrink-0 self-start mt-0.5" style={{ color: warn ? "var(--color-gold-deep)" : frostInk }}>
        {warn ? <WarnGlyph size={15} /> : <SparkleGlyph size={15} />}
      </span>
      <p className="flex-1 min-w-0 text-[12px] leading-[1.55] text-steel">
        <b className="block font-medium text-slate">
          {warn ? "Check these notes against the transcript." : `Try ${content.label} for meeting notes.`}
        </b>
        <span className="block text-[11.5px] leading-[1.5] mt-px [text-wrap:pretty]">
          {warn
            ? "Gemma drafted them, and it isn't reliable for meeting notes yet."
            : "It's the recommended notes model. Dictation keeps its own model."}
        </span>
      </p>
      <span className="flex items-center gap-1.5 shrink-0">
        <button
          type="button"
          onClick={onDismiss}
          disabled={busy}
          className="h-7 px-2.5 rounded-full text-[12px] text-steel cursor-pointer hover:text-slate hover:bg-[var(--surface-hover)] disabled:opacity-50 disabled:cursor-default"
        >
          Not now
        </button>
        {content.label && (
          <SecondaryButton type="button" onClick={onUse} disabled={busy} className={smallButton}>
            {warn ? `Use ${content.label}` : "Use for notes"}
          </SecondaryButton>
        )}
      </span>
    </div>
  );
}

/** A finished meeting with nothing transcribed: shown on both tabs instead of
 *  the draft card or the transcript. */
export function NoSpeechCard({ onOpenSettings }: { onOpenSettings: () => void }) {
  return (
    <div className="text-center px-6 pt-[26px] pb-[22px]" style={tileSurface} data-testid="meeting-no-speech">
      <div
        className="w-11 h-11 rounded-[14px] mx-auto mb-3 flex items-center justify-center"
        style={{ background: "var(--surface-control)", color: "color-mix(in srgb, var(--color-steel) 70%, transparent)" }}
      >
        <MicGlyph size={20} />
      </div>
      <h4 className="text-[14px] font-medium text-slate mb-1.5">No speech was recorded</h4>
      <p className="text-[12.5px] text-steel max-w-[420px] mx-auto leading-relaxed">
        Nothing was transcribed, so there are no notes to draft. If people were talking, check your capture sources in{" "}
        <button type="button" onClick={onOpenSettings} className="underline underline-offset-2 cursor-pointer" style={{ color: frostInk }}>
          Meeting settings
        </button>
        .
      </p>
    </div>
  );
}

function ProfileButton({
  profiles,
  profile,
  selectedProfileId,
  onSelectProfile,
  onManageProfiles,
  onEditStyle,
  hideWhere,
}: NotesViewProps & { profile: NotesProfile | null; hideWhere?: boolean }) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLSpanElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(open, [btnRef, panelRef], () => setOpen(false));
  const name = profile?.name ?? (profiles === null ? "" : "Meeting notes");
  const where = profile && !hideWhere ? profileWhere(profile) : null;
  return (
    <>
      <span ref={btnRef} className="inline-flex">
      <SecondaryButton
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="inline-flex items-center gap-1.5 h-[26px] pl-2.5 pr-2 rounded-full text-[12px] font-medium text-slate whitespace-nowrap"
      >
        {name}
        {where && <span className="font-normal text-steel">· {where}</span>}
        <span className="text-steel"><ChevronGlyph size={11} /></span>
      </SecondaryButton>
      </span>
      {open && (
        <AnchoredPopover anchorRef={btnRef} width={290} gap={6}>
          <NotesProfileMenu
            panelRef={panelRef}
            profiles={profiles}
            selectedId={selectedProfileId}
            onSelect={(id) => {
              onSelectProfile(id);
              setOpen(false);
            }}
            onEdit={
              onEditStyle && profile
                ? () => {
                    setOpen(false);
                    onEditStyle(profile.id);
                  }
                : undefined
            }
            onManage={() => {
              setOpen(false);
              onManageProfiles();
            }}
          />
        </AnchoredPopover>
      )}
    </>
  );
}

function SectionBlock({ section, first, names, tints, record, onSaveSections, onJump }: NotesViewProps & { section: NotesSection; first: boolean }) {
  const [adding, setAdding] = useState(false);
  // Placeholders show as current names (a merged-away speaker as the one it
  // joined); on save, exact current names turn back into placeholders.
  const noteNames = noteSpeakerNames(names, record.merges);
  const shown = (text: string) => renderNoteText(text, noteNames);
  const stored = (text: string) => storeNoteText(text, names);
  const save = (items: NoteItem[], edited: boolean) => {
    const next = record.sections.map((s) => (s.id === section.id ? { ...s, items, edited: s.edited || edited } : s));
    onSaveSections(next);
  };
  const editItem = (index: number, text: string) => {
    const old = section.items[index];
    if (!old || shown(old.text) === text) return;
    const items = text.trim()
      ? section.items.map((it, i) => (i === index ? { ...it, text: stored(text) } : it))
      : section.items.filter((_, i) => i !== index);
    save(items, true);
  };
  const title = SECTION_TITLES[section.id] ?? section.id;
  const items = section.items;
  const count = section.id === "topics" ? items.filter((i) => i.heading).length : items.length;
  return (
    <div className={first ? undefined : "mt-5 pt-[18px]"} style={first ? undefined : { borderTop: "1px solid var(--tab-rule)" }}>
      <h4 className="text-[13px] font-medium text-slate mb-2 flex items-center gap-2">
        {title}
        {section.id !== "summary" && <span className="text-[11px] text-steel font-normal">{count}</span>}
      </h4>
      {section.id === "summary" ? (
        <EditableText
          className="text-[13px] leading-[1.65] text-slate px-2.5 py-1.5 -mx-2.5"
          text={items.map((i) => shown(i.text)).join("\n\n")}
          label="Summary"
          onCommit={(text) => {
            const paras = text.split(/\n\s*\n/).map((t) => t.trim()).filter(Boolean);
            const prev = items.map((i) => shown(i.text)).join("\n\n");
            if (text.trim() !== prev.trim()) save(paras.map((t) => ({ text: stored(t) })), true);
          }}
        />
      ) : (
        <>
          {items.map((item, i) => {
            const ownerId = item.owner_speaker_id ? resolveSpeakerId(item.owner_speaker_id, record.merges) : null;
            const owner = ownerId && names[ownerId] ? ownerId : null;
            if (section.id === "topics" && item.heading) {
              return (
                <div key={`${i}-${item.text}`} className={`flex items-start gap-2.5 px-2.5 py-1 -mx-2.5 ${i > 0 ? "mt-2" : ""}`}>
                  <EditableText
                    className="flex-1 text-[13px] font-medium leading-[1.55] text-slate"
                    text={shown(item.text)}
                    label="Topic"
                    onCommit={(text) => editItem(i, text)}
                  />
                  {typeof item.at === "number" && (
                    <button
                      type="button"
                      onClick={() => onJump(item.at as number)}
                      className="text-[11px] text-steel whitespace-nowrap inline-flex items-center gap-[3px] px-1.5 py-0.5 rounded-full cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate"
                      aria-label={`Show ${formatClock(item.at)} in transcript`}
                    >
                      {formatClock(item.at)}
                      <LinkGlyph size={10} />
                    </button>
                  )}
                </div>
              );
            }
            return (
              <div key={`${i}-${item.text}`} className="flex items-start gap-2.5 px-2.5 py-1.5 -mx-2.5 rounded-[var(--radius-input)] hover:bg-[var(--surface-tile-hover)]">
                {section.id === "action_items" ? (
                  <button
                    type="button"
                    role="checkbox"
                    aria-checked={!!item.done}
                    aria-label={item.done ? "Mark not done" : "Mark done"}
                    onClick={() => save(items.map((it, k) => (k === i ? { ...it, done: !it.done } : it)), false)}
                    className="w-4 h-4 mt-0.5 rounded-[5px] shrink-0 flex items-center justify-center cursor-pointer text-white"
                    style={
                      item.done
                        ? { background: "var(--accent-fill)", border: "1.5px solid transparent" }
                        : { border: "1.5px solid color-mix(in srgb, var(--color-steel) 60%, transparent)" }
                    }
                  >
                    {item.done && <CheckGlyph size={10} />}
                  </button>
                ) : (
                  <span aria-hidden className="w-1.5 h-1.5 rounded-full mt-2 shrink-0" style={{ background: "var(--color-frost)" }} />
                )}
                <EditableText
                  className={`flex-1 text-[13px] leading-[1.55] ${item.done ? "line-through text-steel" : item.changed ? "text-steel" : "text-slate"}`}
                  text={shown(item.text)}
                  label={title}
                  onCommit={(text) => editItem(i, text)}
                />
                {section.id === "decisions" && item.changed && (
                  <span className="inline-flex items-center h-[22px] px-2 rounded-full text-[11px] font-medium whitespace-nowrap text-steel" style={{ background: "var(--surface-control)" }}>
                    {CHANGED_LABEL}
                  </span>
                )}
                {owner && (
                  <span
                    className="inline-flex items-center gap-[5px] h-[22px] px-2 rounded-full text-[11px] font-medium whitespace-nowrap"
                    style={{ ...spkVar(tints[owner] ?? 1), color: spkInk, background: spkFill }}
                  >
                    <span className="w-1.5 h-1.5 rounded-full" style={{ background: "var(--c)" }} />
                    {names[owner]}
                  </span>
                )}
                {typeof item.at === "number" && (
                  <button
                    type="button"
                    onClick={() => onJump(item.at as number)}
                    className="text-[11px] text-steel whitespace-nowrap inline-flex items-center gap-[3px] px-1.5 py-0.5 rounded-full cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate"
                    aria-label={`Show ${formatClock(item.at)} in transcript`}
                  >
                    {formatClock(item.at)}
                    <LinkGlyph size={10} />
                  </button>
                )}
              </div>
            );
          })}
          {section.id === "action_items" &&
            (adding ? (
              <div className="flex items-start gap-2.5 px-2.5 py-1.5 -mx-2.5">
                <span className="w-4 h-4 mt-0.5 rounded-[5px] shrink-0" style={{ border: "1.5px solid color-mix(in srgb, var(--color-steel) 60%, transparent)" }} />
                <EditableText
                  autoFocus
                  className="flex-1 text-[13px] leading-[1.55] text-slate"
                  text=""
                  label="New action item"
                  onCommit={(text) => {
                    setAdding(false);
                    if (text.trim()) save([...items, { text: stored(text.trim()) }], true);
                  }}
                />
              </div>
            ) : (
              <button type="button" onClick={() => setAdding(true)} className="text-[12px] text-steel inline-flex gap-1.5 items-center mt-1 py-1 cursor-pointer hover:text-slate">
                <PlusGlyph size={12} />
                Add action item
              </button>
            ))}
        </>
      )}
    </div>
  );
}

/** Plain-text contenteditable that commits on blur (Enter commits single lines). */
function EditableText({
  text,
  onCommit,
  className,
  label,
  autoFocus,
  multiline,
}: {
  text: string;
  onCommit: (text: string) => void;
  className?: string;
  label: string;
  autoFocus?: boolean;
  multiline?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (ref.current && ref.current.textContent !== text) ref.current.textContent = text;
  }, [text]);
  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus]);
  const isSummary = label === "Summary";
  return (
    <div
      ref={ref}
      role="textbox"
      aria-label={label}
      aria-multiline={multiline || isSummary}
      contentEditable="plaintext-only"
      suppressContentEditableWarning
      tabIndex={0}
      onBlur={(e) => onCommit((e.currentTarget.textContent ?? "").replace(/ /g, " ").trimEnd())}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.shiftKey && !isSummary && !multiline) {
          e.preventDefault();
          (e.currentTarget as HTMLDivElement).blur();
        }
        if (e.key === "Escape") {
          (e.currentTarget as HTMLDivElement).textContent = text;
          (e.currentTarget as HTMLDivElement).blur();
        }
      }}
      className={`outline-none rounded-[var(--radius-input)] whitespace-pre-wrap select-text cursor-text hover:bg-[var(--surface-tile-hover)] focus:bg-[var(--surface-control)] focus:[outline:2px_solid_var(--color-frost)] ${className ?? ""}`}
    />
  );
}

/** The person's own notes. With none yet, only a quiet "Add your notes"
 *  action shows; the heading appears once there is something to head. */
const ghostButton =
  "h-7 px-2.5 rounded-full text-[12px] font-medium text-steel cursor-pointer hover:text-slate hover:bg-[var(--surface-hover)]";

/** Your notes: one Markdown text. Raw in a monospace editor while editing,
 *  rendered as written (element-only, no HTML) after Save notes. */
function UserNotes({
  notes,
  onSave,
  editor,
  onEdit,
  onClose,
  standalone,
  onCopyPrompt,
}: {
  notes: string;
  onSave: (notes: string) => void;
  editor: { copied: boolean } | null;
  onEdit: () => void;
  onClose: () => void;
  /** No drafted notes and drafting off: an empty card in Draft notes' place. */
  standalone?: boolean;
  onCopyPrompt?: () => Promise<void>;
}) {
  const has = !!notes.trim();
  if (editor) {
    return <UserNotesEditor notes={notes} copied={editor.copied} onClose={onClose} onSave={onSave} />;
  }
  if (has) {
    return (
      <div data-testid="your-notes">
        <div className="flex items-center justify-between gap-2 mb-2">
          <h4 className="text-[13px] font-medium text-slate">Your notes</h4>
          <button type="button" onClick={onEdit} className={ghostButton} aria-label="Edit your notes">
            Edit
          </button>
        </div>
        <MarkdownText
          text={notes}
          fontSize={13}
          lineHeight={1.65}
          className="notes-markdown"
          style={{ fontFamily: "inherit", fontWeight: 400 }}
        />
      </div>
    );
  }
  if (standalone) {
    return (
      <div className="text-center px-6 pt-[26px] pb-[22px]" style={tileSurface} data-testid="your-notes-empty">
        <div
          className="w-11 h-11 rounded-[14px] mx-auto mb-3 flex items-center justify-center text-steel"
          style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
        >
          <NoteGlyph size={20} />
        </div>
        <h4 className="text-[14px] font-medium text-slate mb-1.5">Add your own notes</h4>
        <p className="text-[12.5px] text-steel max-w-[420px] mx-auto leading-relaxed">
          Write notes, or paste them from another AI. Markdown formatting is kept.
        </p>
        {/* Two equal ways to fill this card: paste from another AI, or write. */}
        <div className="flex justify-center items-center gap-2 mt-3.5">
          {onCopyPrompt && (
            <CopyPromptButton
              onClick={() => void onCopyPrompt()}
              className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-full text-[13px] font-medium text-slate whitespace-nowrap"
            />
          )}
          <PrimaryButton onClick={onEdit} className="inline-flex items-center gap-1.5 h-9 px-3.5 text-[13px]">
            Add notes
          </PrimaryButton>
        </div>
      </div>
    );
  }
  return (
    <button type="button" onClick={onEdit} className="text-[12px] text-steel inline-flex gap-1.5 items-center py-1 cursor-pointer hover:text-slate">
      <PlusGlyph size={12} />
      Add your notes
    </button>
  );
}

function UserNotesEditor({
  notes,
  copied,
  onClose,
  onSave,
}: {
  notes: string;
  copied: boolean;
  onClose: () => void;
  onSave: (notes: string) => void;
}) {
  const [text, setText] = useState(notes);
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, []);
  const save = () => {
    const next = text.trimEnd();
    if (next !== notes.trimEnd()) onSave(next);
    onClose();
  };
  return (
    <div data-testid="your-notes-editor">
      <h4 className="text-[13px] font-medium text-slate mb-2">Your notes</h4>
      {copied && (
        <div
          role="status"
          className="flex gap-2.5 items-center px-3.5 py-2.5 mb-2 text-[12px] leading-[1.55] text-steel"
          style={{
            background: "color-mix(in srgb, var(--color-frost) 9%, transparent)",
            border: "1px solid color-mix(in srgb, var(--color-frost) 32%, transparent)",
            borderRadius: "var(--radius-row)",
          }}
        >
          <span className="shrink-0 inline-flex" style={{ color: frostInk }}>
            <CopyGlyph size={14} />
          </span>
          <span>Prompt copied. Paste it into any AI, then paste the notes it writes here.</span>
        </div>
      )}
      <textarea
        ref={ref}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            onClose();
          }
        }}
        aria-label="Your notes"
        placeholder="Write or paste notes. Markdown works: # headings, - lists, **bold**."
        spellCheck
        className="block w-full min-h-[212px] resize-y rounded-[var(--radius-input)] px-3 py-2.5 font-mono text-[12.5px] leading-[1.6] text-slate placeholder:text-[color-mix(in_srgb,var(--color-steel)_60%,transparent)]"
        style={{
          background: "var(--surface-control)",
          border: "1px solid color-mix(in srgb, var(--color-frost) 55%, transparent)",
          whiteSpace: "pre-wrap",
        }}
      />
      <div className="flex items-center gap-2 mt-2">
        <span className="flex-1 text-[11px] text-steel">Markdown works.</span>
        <button type="button" onClick={onClose} className={ghostButton}>
          Cancel
        </button>
        <PrimaryButton onClick={save} className="inline-flex items-center h-7 px-2.5 text-[12px]">
          Save notes
        </PrimaryButton>
      </div>
    </div>
  );
}
