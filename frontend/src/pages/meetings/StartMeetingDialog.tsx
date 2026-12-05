import { useEffect, useRef, useState, type CSSProperties } from "react";
import { createPortal } from "react-dom";
import { motion } from "framer-motion";
import { Toggle } from "../../components/Toggle";
import { InfoGlyph, MicGlyph, SpeakerGlyph } from "./icons";
import { Banner, frostInk, inputSurface } from "./ui";

// Start a meeting: name, capture sources, keep audio, and the first-meeting
// consent reminder. Centered-confirm dialog family (EnableLocalConfirmDialog
// shell tokens), portalled out of main's blur. The title is meeting content.

const dialogShellStyle: CSSProperties = {
  background: "var(--surface-modal)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
};
const backdropStyle: CSSProperties = {
  background: "var(--backdrop-strong)",
  backdropFilter: "blur(40px)",
  WebkitBackdropFilter: "blur(40px)",
};
const glassPillStyle: CSSProperties = {
  background: "var(--surface-modal)",
  border: "1px solid var(--border-hairline-steel)",
  boxShadow: "inset 0 1px 0 rgb(255 255 255 / calc(0.9 * var(--rim-scale)))",
};
const gradientPillStyle: CSSProperties = { background: "var(--accent-fill)", boxShadow: "var(--shadow-pearl)" };

export interface StartMeetingChoice {
  title: string;
  mic: boolean;
  computer: boolean;
  keepAudio: boolean;
}

interface StartMeetingDialogProps {
  open: boolean;
  micLabel: string;
  initialMic: boolean;
  initialComputer: boolean;
  initialKeepAudio: boolean;
  /** Transcript retention in days (0 = forever), for the keep-audio helper. */
  retentionDays: number;
  /** Computer audio can't be captured from the current output device. */
  computerAudioUnavailable: boolean;
  /** Why: the Windows output device (default), macOS older than 14.2, or a
   *  denied Mac System Audio Recording permission. */
  computerAudioUnavailableReason?: "output-device" | "macos-version" | "permission";
  /** First meeting: show the consent reminder once. */
  showConsent: boolean;
  starting?: boolean;
  error?: string | null;
  onStart: (choice: StartMeetingChoice) => void;
  onOpenSoundSettings: () => void;
  onCancel: () => void;
}

const ROW = "flex items-center gap-3 px-3 py-2.5";

const UNAVAILABLE_SHORT = {
  "output-device": "Not available from your current output device.",
  "macos-version": "Needs macOS 14.2 or later.",
  permission: "Not allowed in System Settings.",
} as const;

const UNAVAILABLE_FIX = {
  "output-device": "Choose a different output device in Windows sound settings, or record your microphone only.",
  "macos-version": "Computer audio needs macOS 14.2 or later. You can still record your microphone only.",
  permission:
    "Turn on Whisperstream under System Audio Recording Only in System Settings, or record your microphone only.",
} as const;

export function StartMeetingDialog({
  open,
  micLabel,
  initialMic,
  initialComputer,
  initialKeepAudio,
  retentionDays,
  computerAudioUnavailable,
  computerAudioUnavailableReason = "output-device",
  showConsent,
  starting = false,
  error,
  onStart,
  onOpenSoundSettings,
  onCancel,
}: StartMeetingDialogProps) {
  const [title, setTitle] = useState("");
  const [mic, setMic] = useState(initialMic);
  const [computer, setComputer] = useState(initialComputer);
  const [keepAudio, setKeepAudio] = useState(initialKeepAudio);
  const nameRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setTitle("");
    setMic(initialMic);
    setComputer(initialComputer);
    setKeepAudio(initialKeepAudio);
    const t = setTimeout(() => nameRef.current?.focus(), 0);
    return () => clearTimeout(t);
    // Reset only when the dialog opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onCancel]);

  if (!open) return null;

  const computerOn = computer && !computerAudioUnavailable;
  const canStart = (mic || computerOn) && !starting;
  const retention =
    retentionDays > 0
      ? `Encrypted on this device. Deleted after ${retentionDays} ${retentionDays === 1 ? "day" : "days"}.`
      : "Encrypted on this device.";
  const start = (override?: Partial<StartMeetingChoice>) =>
    onStart({ title: title.trim(), mic, computer: computerOn, keepAudio, ...override });

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center" data-ui-qa-floating="meeting-start-dialog">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.4 }}
        className="absolute inset-0"
        style={backdropStyle}
        onClick={onCancel}
      />
      <motion.div
        initial={{ scale: 0.92, opacity: 0, y: 12 }}
        animate={{ scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
        className="relative w-[440px] max-h-[calc(100vh-32px)] overflow-y-auto rounded-[var(--radius-card)] px-[26px] pt-[26px] pb-[22px]"
        style={dialogShellStyle}
        role="dialog"
        aria-modal="true"
        aria-labelledby="start-meeting-heading"
      >
        <h2 id="start-meeting-heading" className="text-[16px] font-medium text-slate mb-1.5">
          Start a meeting
        </h2>
        <p className="text-[12.5px] text-steel leading-relaxed mb-4">
          Whisperstream transcribes as you talk, then checks who said what when the meeting ends.
        </p>

        <label htmlFor="start-meeting-name" className="block text-[12px] text-steel mb-[5px]">
          Meeting name
        </label>
        <input
          id="start-meeting-name"
          ref={nameRef}
          value={title}
          maxLength={500}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && canStart) {
              e.preventDefault();
              start();
            }
          }}
          placeholder="Untitled meeting"
          className="w-full h-[34px] px-2.5 text-[13px] text-slate placeholder:text-steel/60"
          style={inputSurface}
        />

        <div className="mt-4 space-y-2">
          <div className={ROW} style={inputSurface}>
            <SourceIcon><MicGlyph size={15} /></SourceIcon>
            <div className="flex-1 min-w-0">
              <div className="text-[13px] font-medium text-slate">Microphone</div>
              <div className="text-[11.5px] text-steel mt-px truncate">{micLabel}</div>
            </div>
            <Toggle checked={mic} onChange={setMic} ariaLabel="Microphone" />
          </div>
          <div
            className={ROW}
            style={{
              ...inputSurface,
              ...(computerAudioUnavailable ? { borderColor: "color-mix(in srgb, var(--color-rose) 50%, transparent)" } : {}),
            }}
          >
            <SourceIcon bad={computerAudioUnavailable}><SpeakerGlyph size={15} /></SourceIcon>
            <div className="flex-1 min-w-0">
              <div className="text-[13px] font-medium text-slate">Computer audio</div>
              <div className="text-[11.5px] mt-px" style={{ color: computerAudioUnavailable ? "var(--color-rose-text)" : "var(--color-steel)" }}>
                {computerAudioUnavailable ? UNAVAILABLE_SHORT[computerAudioUnavailableReason] : "Captures other people on calls."}
              </div>
            </div>
            <Toggle checked={computerOn} onChange={setComputer} disabled={computerAudioUnavailable} ariaLabel="Computer audio" />
          </div>
        </div>

        {computerAudioUnavailable && (
          <div className="mt-3">
            <Banner tone="err">
              <b>Other people on the call won't be recorded.</b> {UNAVAILABLE_FIX[computerAudioUnavailableReason]} That works
              well for in-person meetings.
            </Banner>
          </div>
        )}

        <div className="flex items-center justify-between gap-3 mt-3.5">
          <div>
            <div className="text-[13px] text-slate">Keep audio for playback</div>
            <div className="text-[11px] text-steel mt-0.5 leading-normal">{retention}</div>
          </div>
          <Toggle checked={keepAudio} onChange={setKeepAudio} ariaLabel="Keep audio for playback" />
        </div>

        {showConsent && !computerAudioUnavailable && (
          <div className="flex gap-2 mt-3.5 text-[11.5px] text-steel leading-[1.55]">
            <span className="shrink-0 mt-px"><InfoGlyph size={14} /></span>
            <span>Let people know you're recording. Some places require everyone's consent. We'll only remind you this once.</span>
          </div>
        )}

        {error && (
          <div className="mt-3">
            <Banner tone="err">{error}</Banner>
          </div>
        )}

        <div className="flex justify-end gap-2 mt-5">
          <button
            type="button"
            onClick={onCancel}
            className="h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-slate cursor-pointer"
            style={glassPillStyle}
          >
            Cancel
          </button>
          {computerAudioUnavailable ? (
            <>
              {computerAudioUnavailableReason !== "macos-version" && (
                <button
                  type="button"
                  onClick={onOpenSoundSettings}
                  className="h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-slate cursor-pointer"
                  style={glassPillStyle}
                >
                  {computerAudioUnavailableReason === "permission" ? "Open System Settings" : "Open sound settings"}
                </button>
              )}
              <button
                type="button"
                disabled={starting}
                onClick={() => start({ mic: true, computer: false })}
                className="h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-white cursor-pointer disabled:opacity-60 disabled:cursor-default"
                style={gradientPillStyle}
              >
                Record mic only
              </button>
            </>
          ) : (
            <button
              type="button"
              disabled={!canStart}
              onClick={() => start()}
              className="inline-flex items-center gap-1.5 h-9 px-4 rounded-full whitespace-nowrap text-[13px] font-medium text-white cursor-pointer disabled:opacity-60 disabled:cursor-default"
              style={gradientPillStyle}
            >
              <MicGlyph size={14} />
              Start recording
            </button>
          )}
        </div>
      </motion.div>
    </div>,
    document.body,
  );
}

function SourceIcon({ children, bad }: { children: React.ReactNode; bad?: boolean }) {
  return (
    <span
      className="w-[30px] h-[30px] rounded-[10px] flex items-center justify-center shrink-0"
      style={
        bad
          ? { background: "color-mix(in srgb, var(--color-rose) 14%, transparent)", color: "var(--color-rose-text)" }
          : { background: "color-mix(in srgb, var(--color-frost) 14%, transparent)", color: frostInk }
      }
    >
      {children}
    </span>
  );
}
