import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { motion } from "framer-motion";
import { Dropdown } from "../../components/Dropdown";
import type { MeetingSpeaker, NotesSectionId } from "../../lib/api/meetings";
import { SECTION_TITLES } from "./meetingClipboard";

// Meeting confirm dialogs: delete, merge speakers, redraft over edits, and the
// meeting-specific cloud notes consent. Centered-confirm family tokens
// (EnableLocalConfirmDialog), portalled out of main's blur. Names are content.

const shell: CSSProperties = {
  background: "var(--surface-modal)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
};
const backdrop: CSSProperties = {
  background: "var(--backdrop-strong)",
  backdropFilter: "blur(40px)",
  WebkitBackdropFilter: "blur(40px)",
};
const glassPill: CSSProperties = {
  background: "var(--surface-modal)",
  border: "1px solid var(--border-hairline-steel)",
  boxShadow: "inset 0 1px 0 rgb(255 255 255 / calc(0.9 * var(--rim-scale)))",
};
const gradientPill: CSSProperties = { background: "var(--accent-fill)", boxShadow: "var(--shadow-pearl)" };
/* Destructive primary: rose, never the frost gradient (TranscriptConfirmDialog,
   DeleteSttModelDialog). */
const destructivePill: CSSProperties = {
  background: "color-mix(in srgb, var(--color-rose) 18%, transparent)",
  border: "1px solid color-mix(in srgb, var(--color-rose) 45%, transparent)",
  color: "color-mix(in srgb, var(--color-rose) 70%, #3A1515)",
};

export function Frame({
  labelledBy,
  title,
  children,
  cancelLabel = "Cancel",
  confirmLabel,
  onConfirm,
  onCancel,
  onEscape,
  busy,
  destructive,
  equalButtons,
  width = 440,
  qa = "meeting-dialog",
}: {
  labelledBy: string;
  title: ReactNode;
  children: ReactNode;
  cancelLabel?: string;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  /** Escape and the backdrop. Default: `onCancel`. */
  onEscape?: () => void;
  busy?: boolean;
  /** Rose confirm for an action that can't be undone. */
  destructive?: boolean;
  /** Two equal-width answers side by side, for a choice with no safe default. */
  equalButtons?: boolean;
  width?: number;
  qa?: string;
}) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const escape = onEscape ?? onCancel;
  useEffect(() => {
    cancelRef.current?.focus();
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        escape();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [escape]);
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center" data-ui-qa-floating={qa}>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.4 }} className="absolute inset-0" style={backdrop} onClick={escape} />
      <motion.div
        initial={{ scale: 0.92, opacity: 0, y: 12 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
        className="relative max-w-[calc(100vw-32px)] max-h-[calc(100vh-32px)] overflow-y-auto rounded-[var(--radius-card)] px-[26px] pt-[26px] pb-[22px]"
        style={{ ...shell, width }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
      >
        <h2 id={labelledBy} className="text-[16px] font-medium text-slate mb-1.5">
          {title}
        </h2>
        {children}
        <div className={`flex gap-2 mt-5 ${equalButtons ? "" : "justify-end"}`}>
          <button ref={cancelRef} type="button" onClick={onCancel} className={`h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-slate cursor-pointer ${equalButtons ? "flex-1" : ""}`} style={glassPill}>
            {cancelLabel}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className={`h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium cursor-pointer disabled:opacity-60 disabled:cursor-default ${destructive ? "" : "text-white"} ${equalButtons ? "flex-1" : ""}`}
            style={destructive ? destructivePill : gradientPill}
          >
            {confirmLabel}
          </button>
        </div>
      </motion.div>
    </div>,
    document.body,
  );
}

/** Confirm deleting one meeting. The safe button owns mount focus, so a stray
 *  Enter never deletes. */
export function DeleteMeetingDialog({
  busy,
  onConfirm,
  onCancel,
}: {
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Frame
      labelledBy="delete-meeting-heading"
      title="Delete this meeting?"
      cancelLabel="Keep meeting"
      confirmLabel="Delete meeting"
      destructive
      busy={busy}
      onConfirm={onConfirm}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed">
        This permanently removes its transcript, notes and audio from this device. Files you exported aren't affected.
      </p>
    </Frame>
  );
}

/** Delete one meeting's audio; its transcript and notes stay (locked copy). */
export function DeleteAudioDialog({
  busy,
  onConfirm,
  onCancel,
}: {
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Frame
      labelledBy="delete-audio-heading"
      title="Delete audio?"
      cancelLabel="Keep audio"
      confirmLabel="Delete audio"
      destructive
      busy={busy}
      onConfirm={onConfirm}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed">
        You won't be able to play it back. The transcript and notes stay.
      </p>
    </Frame>
  );
}

/** Delete every finished meeting's audio from Meeting settings (locked copy). */
export function DeleteAllAudioDialog({
  meetings,
  busy,
  onConfirm,
  onCancel,
}: {
  meetings: number;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Frame
      labelledBy="delete-all-audio-heading"
      title="Delete all meeting audio?"
      cancelLabel="Keep audio"
      confirmLabel="Delete all audio"
      destructive
      busy={busy}
      onConfirm={onConfirm}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed">
        {meetings === 1
          ? "You won't be able to play back this meeting. Its transcript and notes stay."
          : `You won't be able to play back ${meetings} meetings. Their transcripts and notes stay.`}
      </p>
    </Frame>
  );
}

export function AutoRecordDialog({
  onConfirm,
  onCancel,
}: {
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Frame
      labelledBy="auto-record-heading"
      title="Record meetings automatically?"
      confirmLabel="Turn on"
      onConfirm={onConfirm}
      onCancel={onCancel}
      qa="auto-record-dialog"
    >
      <p className="text-[12.5px] text-steel leading-relaxed">
        Whisperstream will start recording as soon as a call begins. Some places require everyone
        on a call to agree to be recorded, so let people know.
      </p>
    </Frame>
  );
}

/** The label a merge leaves on the target. Mirrors the backend merge: an
 *  unnamed target takes the source's custom name; a named target keeps its own. */
export function mergedLabel(
  source: MeetingSpeaker | undefined,
  target: MeetingSpeaker | undefined,
  names: Record<string, string>,
): string {
  if (!target) return "";
  if (!target.display_name && source?.display_name) return names[source.id] ?? source.display_name;
  return names[target.id] ?? "";
}

export function MergeSpeakersDialog({
  source,
  speakers,
  names,
  initialTarget,
  turns,
  onMerge,
  onCancel,
}: {
  source: MeetingSpeaker;
  speakers: MeetingSpeaker[];
  names: Record<string, string>;
  initialTarget: string;
  turns: number;
  onMerge: (targetId: string) => void;
  onCancel: () => void;
}) {
  const [target, setTarget] = useState(initialTarget);
  const from = names[source.id];
  const to = names[target] ?? "";
  const result = mergedLabel(source, speakers.find((s) => s.id === target), names);
  const takesName = result !== to;
  return (
    <Frame
      labelledBy="merge-speakers-heading"
      title={`Merge ${from} into ${to}?`}
      confirmLabel="Merge speakers"
      onConfirm={() => onMerge(target)}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed mb-4">
        {takesName
          ? `${turns} ${turns === 1 ? "turn" : "turns"} from ${from} will join ${to}, and ${to} will be renamed ${result}.`
          : `${turns} ${turns === 1 ? "turn" : "turns"} from ${from} will be labelled ${to}.`}{" "}
        Use this when one person shows up as two speakers.
      </p>
      <div className="text-[12px] text-steel mb-[5px]">Merge into</div>
      <Dropdown
        value={target}
        ariaLabel="Merge into"
        triggerClassName="w-full"
        options={speakers.filter((s) => s.id !== source.id).map((s) => ({ value: s.id, label: names[s.id] }))}
        onChange={setTarget}
      />
      <p className="text-[11px] text-steel mt-1.5">You can undo this right after.</p>
    </Frame>
  );
}

export function RedraftConfirmDialog({
  sections,
  profileName,
  onConfirm,
  onCancel,
}: {
  sections: NotesSectionId[];
  profileName: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const list = sections.map((id) => SECTION_TITLES[id]?.toLowerCase() ?? id);
  const named =
    list.length <= 1 ? list[0] ?? "the drafted notes" : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
  return (
    <Frame labelledBy="redraft-heading" title="Replace your edits?" confirmLabel="Redraft" onConfirm={onConfirm} onCancel={onCancel}>
      <p className="text-[12.5px] text-steel leading-relaxed">
        Redrafting with {profileName} replaces your changes to the {named}. Your own notes stay as they are.
      </p>
    </Frame>
  );
}

/** Where the meeting-notes notice is asked, and each place's own title and
 *  answers. Only these strings are the dialog's; the body is canonical.
 *  - `draft`: Draft notes or Redraft without the consent (the fallback).
 *  - `start`: Start meeting; declining still starts the meeting.
 *  - `choice`: right after a cloud notes model is chosen; declining keeps the
 *    choice and records nothing, so Start meeting asks again. */
export const NOTES_CONSENT_COPY = {
  draft: { title: (p: string) => `Send this meeting to ${p}?`, accept: "Send and draft", decline: "Cancel" },
  start: { title: (p: string) => `Let ${p} draft this meeting's notes?`, accept: "Allow and start", decline: "Start without it" },
  choice: { title: (p: string) => `Let ${p} draft your meeting notes?`, accept: "Allow", decline: "Not now" },
} as const;

export type NotesConsentVariant = keyof typeof NOTES_CONSENT_COPY;

/** Cloud meeting-notes consent. The body is the backend's canonical notice
 *  (`meeting_notes_disclosure_lines`), rendered verbatim because its hash binds
 *  the consent record: a heading, the recipient, endpoint and model, then the
 *  notice paragraphs. Only the title and buttons are the dialog's own. */
export function NotesConsentDialog({
  provider,
  lines,
  busy,
  variant = "draft",
  onAccept,
  onCancel,
  onEscape,
}: {
  provider: string;
  lines: string[];
  busy?: boolean;
  variant?: NotesConsentVariant;
  onAccept: () => void;
  /** The decline button: Cancel, Start without it, or Not now. */
  onCancel: () => void;
  /** Escape and the backdrop. Default: `onCancel`. At Start it goes back to
   *  the Start dialog without starting. */
  onEscape?: () => void;
}) {
  const [heading, recipient, endpoint, model, ...notice] = lines;
  const copy = NOTES_CONSENT_COPY[variant];
  return (
    <Frame
      labelledBy="notes-consent-heading"
      title={copy.title(provider)}
      cancelLabel={copy.decline}
      confirmLabel={copy.accept}
      onConfirm={onAccept}
      onCancel={onCancel}
      onEscape={onEscape}
      equalButtons={variant !== "draft"}
      busy={busy || lines.length === 0}
    >
      <div data-testid="notes-consent-lines">
        {heading && <div className="text-[11px] font-medium uppercase tracking-wider text-steel mt-2 mb-1.5">{heading}</div>}
        {(recipient || endpoint || model) && (
          <div
            className="rounded-[var(--radius-input)] px-3 py-2 mb-3 text-[12px] leading-relaxed"
            style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
          >
            {recipient && <div className="text-slate font-medium">{recipient}</div>}
            {endpoint && <div className="text-steel break-all">{endpoint}</div>}
            {model && <div className="text-steel break-all">{model}</div>}
          </div>
        )}
        <div className="space-y-1.5">
          {notice.map((line, i) => (
            <p key={i} className="text-[12.5px] text-steel leading-relaxed">
              {line}
            </p>
          ))}
        </div>
      </div>
    </Frame>
  );
}
