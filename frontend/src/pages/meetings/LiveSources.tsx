import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { HoverTooltip } from "../../components/HoverTooltip";
import type { AppConfig } from "../../lib/api/config";
import { getDevices, type AudioDevice } from "../../lib/api/system";
import { inputDeviceValue } from "../../lib/inputDeviceSelection";
import { errorType } from "../../lib/logCapture";
import { CheckGlyph, ChevronGlyph, MicGlyph, SpeakerGlyph } from "./icons";
import { MenuItem, popSurface, useDismiss } from "./ui";

// Capture-source status in the live meeting's Recording line: the microphone
// (its device name, and a picker to switch it mid-meeting) and computer audio
// (which follows the default output). Device names are never logged.

export type SourceTone = "live" | "warn" | "bad" | "off";

export interface SourceInfo {
  kind: "mic" | "computer";
  /** "Microphone" / "Computer audio". */
  label: string;
  /** The microphone's device name. */
  device: string | null;
  tone: SourceTone;
  /** "Recording", "Reconnecting", "Silent", "Not recording", "Off". */
  status: string;
}

/** A source's status from the meeting state's channel status. */
export function sourceInfo(kind: "mic" | "computer", status: string | null, device: string | null, silent = false): SourceInfo {
  const label = kind === "mic" ? "Microphone" : "Computer audio";
  const base = { kind, label, device: kind === "mic" && status !== "disabled" ? device : null };
  switch (status) {
    case "failed":
    case "unavailable":
      return { ...base, tone: "bad", status: "Not recording" };
    case "interrupted":
      return { ...base, tone: "warn", status: "Reconnecting" };
    case "disabled":
    case null:
      return { ...base, tone: "off", status: "Off" };
    default:
      return silent ? { ...base, tone: "warn", status: "Silent" } : { ...base, tone: "live", status: "Recording" };
  }
}

/** "Microphone, Jabra Evolve2 65, recording": the accessible name and tooltip. */
export function sourceDescription(s: SourceInfo): string {
  return [s.label, s.device, s.status.toLowerCase()].filter(Boolean).join(", ");
}

const TONE_COLOR: Record<SourceTone, string> = {
  live: "var(--color-mint)",
  warn: "var(--color-gold-deep)",
  bad: "var(--color-rose-text)",
  off: "color-mix(in srgb, var(--color-steel) 55%, transparent)",
};

const COMPUTER_HINT = "Records what plays on your default output, and follows it when the output changes.";

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function Glyph({ kind, size = 12 }: { kind: SourceInfo["kind"]; size?: number }) {
  return kind === "mic" ? <MicGlyph size={size} /> : <SpeakerGlyph size={size} />;
}

/** The visible part of a source: icon and short text. */
function SourceFace({ source }: { source: SourceInfo }) {
  const name =
    source.tone === "live"
      ? source.kind === "mic"
        ? source.device ?? source.label
        : source.label
      : `${source.kind === "mic" ? "Mic" : "Computer audio"} ${source.status.toLowerCase()}`;
  const color = source.tone === "live" ? "var(--color-steel)" : TONE_COLOR[source.tone];
  return (
    <>
      <span className="shrink-0" style={{ color }} aria-hidden>
        <Glyph kind={source.kind} />
      </span>
      <span aria-hidden className={`truncate ${source.kind === "mic" ? "max-w-[180px]" : ""}`} style={{ color }}>
        {name}
      </span>
    </>
  );
}

const tooltipProps = {
  side: "bottom-right" as const,
  width: "w-max max-w-64",
  focusVisibleClassName: "group-has-[:focus-visible]:opacity-100",
};

export interface MicSwitch {
  /** The app's microphone setting (`audio_input_device`). */
  value: string;
  selectionMode: AppConfig["audio_input_device_selection_mode"];
  /** Switch the meeting and the app setting; rejects when the device can't open. */
  onSwitch: (device: AudioDevice | null) => Promise<void>;
}

/** Sources in the Recording status line. The microphone opens a picker when
 *  it can be switched (the meeting records it). */
export function SourcesLine({ sources, mic }: { sources: SourceInfo[]; mic?: MicSwitch }) {
  return (
    <span className="inline-flex items-center gap-3 min-w-0 normal-case tracking-normal font-normal">
      {sources.map((s) =>
        s.kind === "mic" && mic && s.tone !== "off" ? (
          <MicPicker key={s.kind} source={s} mic={mic} />
        ) : (
          <HoverTooltip
            key={s.kind}
            {...tooltipProps}
            content={s.kind === "computer" && s.tone !== "off" ? `${sentence(sourceDescription(s))}. ${COMPUTER_HINT}` : sentence(sourceDescription(s))}
            className={s.kind === "mic" ? "min-w-0 shrink" : "shrink-0"}
          >
            <span
              role="img"
              tabIndex={0}
              aria-label={sourceDescription(s)}
              data-source={s.kind}
              data-tone={s.tone}
              className="inline-flex items-center gap-1.5 min-w-0 px-0.5 rounded-full"
            >
              <SourceFace source={s} />
            </span>
          </HoverTooltip>
        ),
      )}
    </span>
  );
}

function MicPicker({ source, mic }: { source: SourceInfo; mic: MicSwitch }) {
  const [open, setOpen] = useState(false);
  const [devices, setDevices] = useState<AudioDevice[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [switching, setSwitching] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const anchorRef = useRef<HTMLSpanElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const close = () => {
    setOpen(false);
    setFailed(null);
    buttonRef.current?.focus();
  };
  useDismiss(open, [anchorRef, panelRef], close);

  // The list is read each time the picker opens: devices come and go.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoadError(false);
    getDevices()
      .then((list) => {
        if (!cancelled) setDevices(list);
      })
      .catch((err) => {
        console.error(`[Meetings] microphone list failed error_type=${errorType(err)}`);
        if (!cancelled) setLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  // Keyboard: focus the current choice when the list arrives.
  useEffect(() => {
    if (!open || !devices) return;
    const items = panelRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]');
    const current = Array.from(items ?? []).find((el) => el.getAttribute("aria-checked") === "true");
    (current ?? items?.[0])?.focus();
  }, [open, devices]);

  const choose = async (device: AudioDevice | null) => {
    const key = device ? inputDeviceValue(device, mic.selectionMode) : "";
    if (key === mic.value && source.tone !== "bad") {
      close();
      return;
    }
    setSwitching(key);
    setFailed(null);
    try {
      await mic.onSwitch(device);
      close();
    } catch {
      setFailed(device?.name ?? "System default");
    } finally {
      setSwitching(null);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = Array.from(panelRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? []);
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
    items[next]?.focus();
  };

  const description = sourceDescription(source);
  const options: { key: string; device: AudioDevice | null; name: string }[] = [
    { key: "", device: null, name: "System default" },
    ...(devices ?? []).map((d) => ({ key: inputDeviceValue(d, mic.selectionMode), device: d, name: d.name })),
  ];

  return (
    <>
      <HoverTooltip {...tooltipProps} content={open ? null : `${sentence(description)}. Click to change.`} className="min-w-0 shrink">
        <span ref={anchorRef} className="inline-flex min-w-0">
          <button
            ref={buttonRef}
            type="button"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-label={`${description}. Change microphone`}
            data-source="mic"
            data-tone={source.tone}
            onClick={() => (open ? close() : setOpen(true))}
            className="inline-flex items-center gap-1.5 min-w-0 h-6 pl-1.5 pr-1 -my-1 rounded-full cursor-pointer hover:bg-[var(--surface-hover)]"
            style={open ? { background: "var(--surface-hover)" } : undefined}
          >
            <SourceFace source={source} />
            <span className="shrink-0 text-steel" aria-hidden>
              <ChevronGlyph size={10} />
            </span>
          </button>
        </span>
      </HoverTooltip>
      {open && (
        <AnchoredPopover anchorRef={anchorRef} width={280} gap={6}>
          <div
            ref={panelRef}
            role="menu"
            aria-label="Microphone"
            className="p-2"
            style={popSurface}
            onKeyDown={onKeyDown}
            data-ui-qa-floating="meeting-mic-picker"
          >
            <div className="text-[13px] font-medium text-slate px-2 pt-1 pb-1.5">Microphone</div>
            {loadError ? (
              <p className="text-[12px] text-steel px-2 py-1.5">Couldn't load microphones. Close this and try again.</p>
            ) : devices === null ? (
              <p className="text-[12px] text-steel px-2 py-1.5">Loading microphones...</p>
            ) : (
              options.map((o) => {
                const current = o.key === mic.value;
                return (
                  <MenuItem
                    key={o.key || "default"}
                    role="menuitemradio"
                    selected={current}
                    disabled={switching !== null}
                    onClick={() => void choose(o.device)}
                  >
                    <span className="w-3.5 shrink-0 text-steel" aria-hidden>
                      {current && <CheckGlyph size={12} />}
                    </span>
                    <span className="flex-1 min-w-0 truncate">{o.name}</span>
                    {switching === o.key && <span className="text-[11px] text-steel shrink-0">Switching...</span>}
                  </MenuItem>
                );
              })
            )}
            {failed && (
              <p role="alert" className="text-[11.5px] leading-normal px-2 pt-1.5" style={{ color: "var(--color-rose-text)" }}>
                Couldn't open {failed}. Still recording with {source.device ?? "the previous microphone"}.
              </p>
            )}
            <p className="text-[11px] text-steel leading-normal px-2 pt-1.5 pb-0.5">Dictation also switches to this microphone.</p>
          </div>
        </AnchoredPopover>
      )}
    </>
  );
}
