import { useState } from "react";
import { CopyGlyph } from "../../components/CopyGlyph";
import { HoverTooltip } from "../../components/HoverTooltip";
import type { MeetingTurn } from "../../lib/api/meetings";
import { PlayOutlineGlyph, SwapGlyph } from "./icons";
import { formatClock, spkInk, spkVar, turnText } from "./meetingFormat";
import { BUSY_EDIT_HINT } from "./SpeakerRename";
import { SourceTag } from "./ui";

// Speaker-headings transcript: a coloured rail per turn, the name on the
// first turn of each run. Transcript text: never log it.

export interface TurnActions {
  onPlay: (index: number) => void;
  onReassign: (index: number, anchor: HTMLElement) => void;
  onCopy: (index: number) => void;
  /** Reassign is disabled while the meeting is busy. */
  reassignDisabled?: boolean;
  /** Turn whose reassign menu is open (keeps its actions visible). */
  openIndex?: number | null;
}

interface TranscriptTurnsProps {
  turns: MeetingTurn[];
  names: Record<string, string>;
  tints: Record<string, number>;
  provisional?: boolean;
  /** Live view: a caret after the newest turn. */
  typing?: boolean;
  actions?: TurnActions;
  onNameClick?: (speakerId: string, anchor: HTMLElement) => void;
  flashIndex?: number | null;
  dim?: boolean;
  /** Live view: speakers not identified yet (the newest stretch of a channel),
   *  keyed by id with the channel's source name. Shown as a neutral heading,
   *  not as a person, and not renamable. */
  pending?: Record<string, string>;
  /** Pending headings say "Not identified yet" (default). False while the
   *  speaker model downloads: the heading is the source name alone, since a
   *  banner explains why nobody is named yet. */
  pendingIdentifying?: boolean;
  /** Show only this speaker's turns. Indices stay the full list's, and a
   *  dotted stretch of rail marks where other speakers' turns are hidden. */
  only?: string | null;
}

export const NOT_IDENTIFIED_LABEL = "Not identified yet";

export function TranscriptTurns({ turns, names, tints, provisional, typing, actions, onNameClick, flashIndex, dim, pending, pendingIdentifying = true, only }: TranscriptTurnsProps) {
  const [hover, setHover] = useState<number | null>(null);
  let previous = -1;
  return (
    <div className={dim ? "opacity-[.62]" : undefined} data-testid="meeting-turns">
      {turns.map((t, i) => {
        if (only && t.speaker_id !== only) return null;
        const first = previous === -1 || turns[previous].speaker_id !== t.speaker_id;
        const skipped = previous !== -1 && previous !== i - 1;
        previous = i;
        const last = typing && i === turns.length - 1;
        const showActions = actions && (hover === i || actions.openIndex === i);
        const flash = flashIndex === i;
        const source = pending?.[t.speaker_id];
        return (
          <div
            key={`${t.speaker_id}-${t.start}-${i}`}
            data-turn-index={i}
            data-turn-start={t.start}
            className={`grid grid-cols-[44px_1fr] gap-x-2.5 py-0.5 ${first ? "mt-3.5" : ""}`}
            style={source !== undefined ? { ["--c" as string]: "var(--color-steel)" } : spkVar(tints[t.speaker_id] ?? 1)}
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover((h) => (h === i ? null : h))}
          >
            {skipped && (
              <div
                aria-hidden
                data-testid="turns-skipped"
                className="col-start-2 h-3.5 mb-0.5"
                style={{ borderLeft: "2px dotted color-mix(in srgb, var(--c) 35%, transparent)" }}
              />
            )}
            <div
              className={`font-mono tabular-nums text-[11px] text-right ${first ? "pt-[5px]" : "pt-[3px]"}`}
              style={{ color: "color-mix(in srgb, var(--color-steel) 65%, transparent)" }}
            >
              {formatClock(t.start)}
            </div>
            <div
              className="relative py-0.5 pl-3 rounded-r-[10px] transition-[background] duration-300"
              style={{
                paddingRight: actions ? 84 : 12,
                borderLeft: "2px solid color-mix(in srgb, var(--c) 45%, transparent)",
                background: flash
                  ? "color-mix(in srgb, var(--c) 14%, transparent)"
                  : hover === i
                    ? "color-mix(in srgb, var(--c) 6%, transparent)"
                    : undefined,
              }}
            >
              {first && source !== undefined && (
                <span className="flex items-center gap-1.5 mt-0.5 mb-[3px]" data-testid="turn-not-identified">
                  {pendingIdentifying ? (
                    <>
                      <span className="text-[12px] font-medium text-steel">{NOT_IDENTIFIED_LABEL}</span>
                      <SourceTag>{source}</SourceTag>
                    </>
                  ) : (
                    <span className="text-[12px] font-medium text-steel">{source}</span>
                  )}
                </span>
              )}
              {first && source === undefined && (
                <span className="flex items-center gap-1.5 mt-0.5 mb-[3px]">
                  <button
                    type="button"
                    onClick={(e) => onNameClick?.(t.speaker_id, e.currentTarget)}
                    className="text-[12px] font-semibold rounded-md cursor-pointer hover:underline underline-offset-[3px]"
                    style={{ color: spkInk }}
                  >
                    {names[t.speaker_id] ?? t.speaker_id}
                  </button>
                  {provisional && <SourceTag>provisional</SourceTag>}
                </span>
              )}
              <p className="m-0 text-[13px] leading-[1.6] text-slate select-text" style={last ? { color: "color-mix(in srgb, var(--color-slate) 55%, transparent)" } : undefined}>
                {turnText(t)}
                {last && (
                  <span aria-hidden className="inline-block w-0.5 h-3.5 ml-0.5 align-[-2px] animate-pulse" style={{ background: "var(--color-frost)" }} />
                )}
              </p>
              {actions && (
                <div className={`absolute right-1 top-0.5 flex gap-0.5 transition-opacity duration-150 ${showActions ? "opacity-100" : "opacity-0 focus-within:opacity-100"}`}>
                  <TurnIconButton label={`Play from ${formatClock(t.start)}`} onClick={() => actions.onPlay(i)}>
                    <PlayOutlineGlyph size={13} />
                  </TurnIconButton>
                  <HoverTooltip content={actions.reassignDisabled ? BUSY_EDIT_HINT : null} side="auto">
                    <TurnIconButton
                      label="Change speaker"
                      disabled={actions.reassignDisabled}
                      onClick={(e) => actions.onReassign(i, e.currentTarget)}
                    >
                      <SwapGlyph size={13} />
                    </TurnIconButton>
                  </HoverTooltip>
                  <TurnIconButton label="Copy turn" onClick={() => actions.onCopy(i)}>
                    <CopyGlyph size={13} />
                  </TurnIconButton>
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function TurnIconButton({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: (e: React.MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
      className="w-6 h-6 rounded-full inline-flex items-center justify-center text-steel cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate disabled:opacity-40 disabled:cursor-default"
    >
      {children}
    </button>
  );
}
