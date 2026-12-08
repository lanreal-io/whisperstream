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

function Frame({
  labelledBy,
  title,
  children,
  cancelLabel = "Cancel",
  confirmLabel,
  onConfirm,
  onCancel,
  busy,
  destructive,
}: {
  labelledBy: string;
  title: ReactNode;
  children: ReactNode;
  cancelLabel?: string;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  busy?: boolean;
  /** Rose confirm for an action that can't be undone. */
  destructive?: boolean;
}) {
  const cancelRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    cancelRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center" data-ui-qa-floating="meeting-dialog">
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.4 }} className="absolute inset-0" style={backdrop} onClick={onCancel} />
      <motion.div
        initial={{ scale: 0.92, opacity: 0, y: 12 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
        className="relative w-[440px] rounded-[var(--radius-card)] px-[26px] pt-[26px] pb-[22px]"
        style={shell}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
      >
        <h2 id={labelledBy} className="text-[16px] font-medium text-slate mb-1.5">
          {title}
        </h2>
        {children}
        <div className="flex justify-end gap-2 mt-5">
          <button ref={cancelRef} type="button" onClick={onCancel} className="h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-slate cursor-pointer" style={glassPill}>
            {cancelLabel}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className={`h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium cursor-pointer disabled:opacity-60 disabled:cursor-default ${destructive ? "" : "text-white"}`}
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
  return (
    <Frame
      labelledBy="merge-speakers-heading"
      title={`Merge ${from} into ${to}?`}
      confirmLabel="Merge speakers"
      onConfirm={() => onMerge(target)}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed mb-4">
        {turns} {turns === 1 ? "turn" : "turns"} from {from} will be labelled {to}. Use this when one person shows up as two speakers.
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

/** Cloud meeting-notes consent. The body is the backend's canonical notice
 *  (`meeting_notes_disclosure_lines`), rendered verbatim because its hash binds
 *  the consent record: a heading, the recipient, endpoint and model, then the
 *  notice paragraphs. Only the title and buttons are the dialog's own. */
export function NotesConsentDialog({
  provider,
  lines,
  busy,
  onAccept,
  onCancel,
}: {
  provider: string;
  lines: string[];
  busy?: boolean;
  onAccept: () => void;
  onCancel: () => void;
}) {
  const [heading, recipient, endpoint, model, ...notice] = lines;
  return (
    <Frame
      labelledBy="notes-consent-heading"
      title={`Send this meeting to ${provider}?`}
      confirmLabel="Send and draft"
      onConfirm={onAccept}
      onCancel={onCancel}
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

/** Where each provider hands out API keys (Gemini's has a free tier). */
const KEY_LINKS: Record<string, { label: string; url: string }> = {
  gemini: { label: "Get a key from Google AI Studio", url: "https://aistudio.google.com/apikey" },
};

/**
 * Connect a cloud provider for meeting notes without leaving Meetings, in two
 * steps: the terms first (one summary over the connection and meeting-notes
 * consents, with both canonical notices verbatim beneath it because their
 * hashes bind the two consent records), then the key. The terms come first
 * because checking the key already sends a test request to the provider.
 * Saving sets only the notes model; dictation keeps its provider and model.
 */
export function ConnectNotesProviderDialog({
  provider,
  providerName,
  modelLabel,
  keyLink,
  notice,
  busy,
  error,
  onConnect,
  onCancel,
}: {
  provider: string;
  /** "Gemini". */
  providerName: string;
  /** "Gemini 4 Hydrogen". */
  modelLabel: string;
  keyLink?: { label: string; url: string };
  /** The two canonical notices, or null while they load. */
  notice: { connection_lines: string[]; notes_lines: string[] } | null;
  busy?: boolean;
  /** Field error ("Google didn't accept this key..."). */
  error?: string | null;
  onConnect: (apiKey: string) => void;
  onCancel: () => void;
}) {
  const [step, setStep] = useState<"terms" | "key">("terms");
  const [key, setKey] = useState("");
  const [full, setFull] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (step !== "key") return;
    const t = setTimeout(() => inputRef.current?.focus(), 0);
    return () => clearTimeout(t);
  }, [step]);
  const ready = step === "terms" ? !!notice : !!key.trim() && !!notice && !busy;
  const submit = () => {
    if (!ready) return;
    if (step === "terms") setStep("key");
    else onConnect(key.trim());
  };
  return (
    <Frame
      labelledBy="connect-notes-provider-heading"
      title={`Connect ${providerName} for meeting notes`}
      confirmLabel={step === "terms" ? "Accept and continue" : busy ? "Checking key..." : "Connect and use for notes"}
      busy={!ready}
      onConfirm={submit}
      onCancel={onCancel}
    >
      <p className="text-[12.5px] text-steel leading-relaxed">
        Notes will use {modelLabel}. Dictation keeps its own model.
      </p>
      {step === "key" ? (
        <>
        <label htmlFor="connect-notes-provider-key" className="block text-[12px] font-medium text-slate mt-4 mb-1.5">
          {providerName} API key
        </label>
        <input
          id="connect-notes-provider-key"
          ref={inputRef}
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={key}
          disabled={busy}
          onChange={(e) => setKey(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              submit();
            }
          }}
          aria-invalid={!!error}
          aria-describedby={error ? "connect-notes-provider-error" : undefined}
          placeholder="Paste your key"
          className="w-full h-10 rounded-full px-4 text-[13px] text-slate placeholder:text-steel/50"
          style={{
            background: "var(--surface-control)",
            border: `1px solid ${error ? "color-mix(in srgb, var(--color-rose) 55%, transparent)" : "var(--border-hairline-steel)"}`,
          }}
        />
        {error ? (
          <p id="connect-notes-provider-error" role="alert" className="text-[11.5px] mt-1.5 px-1" style={{ color: "var(--color-rose-text)" }}>
            {error}
          </p>
        ) : (
          keyLink && (
            <a
              href={keyLink.url}
              target="_blank"
              rel="noreferrer"
              className="inline-block text-[11.5px] mt-1.5 px-1 underline underline-offset-2"
              style={{ color: "color-mix(in srgb, var(--color-frost-deep) 65%, var(--color-slate))" }}
            >
              {keyLink.label}
            </a>
          )
        )}
        </>
      ) : (
        <div
          className="mt-4 rounded-[var(--radius-input)] px-3.5 py-3 text-[12px] leading-relaxed text-steel max-h-[300px] overflow-y-auto"
          style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
          data-testid="connect-notes-provider-notice"
        >
          <div className="text-[12px] font-medium text-slate mb-1">Before you connect</div>
          <ul className="space-y-1 list-disc pl-4">
            <li>Drafting notes sends the full transcript to {providerName}, including what other people said, and speaker names. Make sure everyone in the meeting is comfortable with this.</li>
            {provider === "gemini" && (
              <>
                <li>On Google's free tier, Google may use what you send to improve its products, and people may review it. Don't send personal, sensitive or confidential meetings with a free key.</li>
                <li>In the EEA, Switzerland and the UK, Google requires a paid plan: a project with billing turned on. Google allows the Gemini API only for professional or business use by adults 18 and over.</li>
              </>
            )}
            <li>This also lets Enhancement use {modelLabel} if you pick it for dictation later.</li>
            <li>Your key is saved on this device. Meeting audio stays on this device.</li>
          </ul>
          <button
            type="button"
            aria-expanded={full}
            onClick={() => setFull((v) => !v)}
            className="mt-2 text-[11.5px] underline underline-offset-2 cursor-pointer text-slate"
          >
            {full ? "Hide the full notices" : "Read the full notices"}
          </button>
          {full && notice && (
            <div className="mt-2 space-y-3">
              {[notice.notes_lines, notice.connection_lines].map((lines, i) => (
                <div key={i}>
                  {lines.map((line, k) => (
                    <p key={k} className={k === 0 ? "font-medium text-slate" : "mt-1"}>
                      {line}
                    </p>
                  ))}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </Frame>
  );
}

export function notesProviderKeyLink(provider: string): { label: string; url: string } | undefined {
  return KEY_LINKS[provider];
}
