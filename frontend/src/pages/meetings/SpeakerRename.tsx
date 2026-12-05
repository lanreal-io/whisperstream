import { forwardRef, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { HoverTooltip } from "../../components/HoverTooltip";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import { speakerSuggestions } from "../../lib/api/meetings";
import { ChevronGlyph, CloseGlyph, FilterGlyph, MergeGlyph, PlayOutlineGlyph } from "./icons";
import { spkFill, spkInk, spkVar } from "./meetingFormat";
import { SpeakerDot, frostInk, inputSurface, popSurface, useDismiss } from "./ui";

// Speaker chip and avatar row, the speaker card (name, then Filter, Play
// and Merge as icon buttons; live and final)
// and the filter status pill. Names are meeting content: never log them.

export const BUSY_EDIT_HINT = "Available when the meeting finishes processing.";

const FILTER_LABEL = "Show only their turns";
const FILTER_OFF_LABEL = "Show everyone";
const PLAY_LABEL = "Play a sample of their voice";
const MERGE_LABEL = "Merge into another speaker";

interface SpeakerChipProps {
  name: string;
  tint: number;
  /** Not named yet: quieter label, no fill. */
  unnamed?: boolean;
  /** Dashed edge: unnamed, or every label while still provisional. */
  dashed?: boolean;
  /** The transcript shows only this speaker. */
  filtered?: boolean;
  /** Another speaker is filtered. */
  dimmed?: boolean;
  expanded?: boolean;
  onClick?: (anchor: HTMLElement) => void;
}

export const SpeakerChip = forwardRef<HTMLButtonElement, SpeakerChipProps>(function SpeakerChip(
  { name, tint, unnamed, dashed, filtered, dimmed, expanded, onClick },
  ref,
) {
  const edge = filtered ? "solid" : dashed || unnamed ? "dashed" : "solid";
  return (
    <button
      ref={ref}
      type="button"
      onClick={(e) => onClick?.(e.currentTarget)}
      aria-haspopup="dialog"
      aria-expanded={expanded}
      className={`inline-flex items-center gap-1.5 h-7 pl-2 pr-2.5 rounded-full text-[12px] font-medium whitespace-nowrap cursor-pointer transition-[background,opacity] duration-150 hover:opacity-100 hover:[background:color-mix(in_srgb,var(--c)_calc(var(--spk-tint)+7%),transparent)] ${dimmed ? "opacity-55" : ""}`}
      style={{
        ...spkVar(tint),
        color: unnamed && !filtered ? "var(--color-steel)" : spkInk,
        background: filtered
          ? "color-mix(in srgb, var(--c) calc(var(--spk-tint) + 10%), transparent)"
          : unnamed
            ? "transparent"
            : spkFill,
        border: `1px ${edge} color-mix(in srgb, var(--c) ${filtered ? 75 : unnamed ? 45 : 30}%, transparent)`,
      }}
    >
      <SpeakerDot />
      {name}
      {filtered && (
        <>
          <FilterGlyph size={11} />
          <span className="sr-only">, showing only their turns</span>
        </>
      )}
    </button>
  );
});

interface SpeakerCardProps {
  anchor: HTMLElement;
  meetingId: string;
  /** Display label: the name, or "Speaker 3". */
  label: string;
  /** Current stored name; empty for an unnamed speaker. */
  currentName: string;
  tint: number;
  live: boolean;
  turns: number;
  /** Percentage of the meeting's words (final view). */
  share?: number;
  /** Where they were heard: mostly the microphone, or computer audio. */
  source?: "mic" | "computer";
  /** Names already used in this meeting, excluded from suggestions. */
  usedNames: string[];
  onRename: (name: string) => void;
  onClose: () => void;
  /** The transcript shows only this speaker. */
  filtered: boolean;
  onToggleFilter?: () => void;
  /** Final view only. Omitted while live. */
  onMerge?: () => void;
  onPlaySample?: () => void;
  /** Merge is disabled while the meeting is recording or processing. */
  busy?: boolean;
}

export function SpeakerCard({
  anchor,
  meetingId,
  label,
  currentName,
  tint,
  live,
  turns,
  share,
  source,
  usedNames,
  onRename,
  onClose,
  filtered,
  onToggleFilter,
  onMerge,
  onPlaySample,
  busy,
}: SpeakerCardProps) {
  const [draft, setDraft] = useState(currentName);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const anchorRef = useMemo(() => ({ current: anchor }), [anchor]);
  useDismiss(true, [panelRef, anchorRef], onClose);

  useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);

  useEffect(() => {
    let cancelled = false;
    speakerSuggestions(meetingId, "")
      .then((names) => {
        if (!cancelled) setSuggestions(names);
      })
      .catch(() => {
        /* Suggestions are optional. */
      });
    return () => {
      cancelled = true;
    };
  }, [meetingId]);

  const named = !!currentName.trim();
  const shown = named ? [] : suggestions.filter((n) => !usedNames.includes(n)).slice(0, 4);
  const value = draft.trim();
  const canSave = !!value && value !== currentName.trim();
  const submit = () => {
    if (canSave) onRename(value);
  };

  const meta = [
    live ? `${turns} ${turns === 1 ? "turn" : "turns"} so far` : `${turns} ${turns === 1 ? "turn" : "turns"}`,
    share !== undefined ? `${share}% of words` : null,
    source === "mic" ? "Microphone" : source === "computer" ? "Computer audio" : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const actions: CardAction[] = [
    ...(onToggleFilter
      ? [{ id: "filter", label: filtered ? FILTER_OFF_LABEL : FILTER_LABEL, icon: <FilterGlyph size={14} />, pressed: filtered, onClick: onToggleFilter }]
      : []),
    ...(onPlaySample ? [{ id: "play", label: PLAY_LABEL, icon: <PlayOutlineGlyph size={13} />, onClick: onPlaySample }] : []),
    ...(onMerge
      ? [{ id: "merge", label: MERGE_LABEL, icon: <MergeGlyph size={14} />, onClick: onMerge, disabled: busy, hint: busy ? BUSY_EDIT_HINT : undefined }]
      : []),
  ];

  return (
    <AnchoredPopover anchorRef={anchorRef} width={292} gap={6}>
      <div
        ref={panelRef}
        role="dialog"
        aria-label={label}
        className="p-3.5"
        style={{ ...popSurface, ...spkVar(tint) }}
        data-ui-qa-floating="speaker-card"
      >
        <div className="flex items-center gap-2.5 min-h-7">
          <SpeakerDot size={10} />
          <div className={`min-w-0 flex-1 text-[15px] leading-[1.3] font-medium truncate ${named ? "text-slate" : "text-steel"}`}>{label}</div>
          {actions.length > 0 && (
            <div className="flex gap-0.5 -mr-1 shrink-0">
              {actions.map((a) => (
                <IconAction key={a.id} action={a} />
              ))}
            </div>
          )}
        </div>
        {meta && <div className="text-[11px] text-steel pl-[20px]">{meta}</div>}

        <div className="frost-field-group flex items-center gap-1 mt-3 p-[3px] pl-0" style={{ ...inputSurface, borderRadius: 9999 }}>
          <input
            ref={inputRef}
            aria-label="Name"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                submit();
              }
            }}
            placeholder={named ? undefined : "Add a name"}
            maxLength={200}
            className="flex-1 min-w-0 h-7 pl-3 bg-transparent text-[13px] text-slate placeholder:text-steel/60"
          />
          <PrimaryButton type="button" onClick={submit} disabled={!canSave} className="h-7 px-3 text-[12px] shrink-0">
            Save
          </PrimaryButton>
        </div>
        {live && <p className="text-[11px] text-steel mt-1.5 leading-normal">Labels are provisional. The name stays with this speaker after the final check.</p>}
        {shown.length > 0 && (
          <div className="flex flex-wrap gap-1 mt-2 items-center">
            <span className="text-[11px] text-steel mr-0.5">From past meetings</span>
            {shown.map((n) => (
              <SecondaryButton key={n} type="button" onClick={() => setDraft(n)} className="text-[11px] px-2 py-[3px] rounded-full text-slate">
                {n}
              </SecondaryButton>
            ))}
          </div>
        )}

      </div>
    </AnchoredPopover>
  );
}

interface CardAction {
  id: string;
  label: string;
  icon: ReactNode;
  onClick: () => void;
  pressed?: boolean;
  disabled?: boolean;
  /** Tooltip replacing the label (why it is disabled). */
  hint?: string;
}

const pressedStyle = {
  background: "color-mix(in srgb, var(--color-frost) 22%, transparent)",
  color: frostInk,
};

function IconAction({ action }: { action: CardAction }) {
  return (
    <HoverTooltip content={action.hint ?? action.label} side="auto">
      <button
        type="button"
        data-action={action.id}
        aria-label={action.id === "filter" ? FILTER_LABEL : action.label}
        aria-pressed={action.pressed}
        disabled={action.disabled}
        onClick={action.onClick}
        className="w-7 h-7 rounded-full inline-flex items-center justify-center text-steel cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate disabled:opacity-40 disabled:cursor-default"
        style={action.pressed ? pressedStyle : undefined}
      >
        {action.icon}
      </button>
    </HoverTooltip>
  );
}

interface SpeakerFilterPillProps {
  name: string;
  tint: number;
  shown: number;
  total: number;
  onClear: () => void;
  className?: string;
}

/** "Showing only Priya · 4 of 13 turns  [Show everyone]". The status line
 *  is announced when the filter changes. */
export function SpeakerFilterPill({ name, tint, shown, total, onClear, className = "" }: SpeakerFilterPillProps) {
  return (
    <div
      data-testid="speaker-filter"
      className={`inline-flex items-center gap-2 h-8 pl-3 pr-1 rounded-full text-[12px] max-w-full ${className}`}
      style={{
        ...spkVar(tint),
        background: "linear-gradient(var(--surface-overlay), var(--surface-overlay)), var(--color-canvas)",
        border: "1px solid var(--border-hairline-steel)",
        boxShadow: "var(--shadow-glass-sm)",
      }}
    >
      <span className="shrink-0" style={{ color: frostInk }}>
        <FilterGlyph size={13} />
      </span>
      <span role="status" className="min-w-0 truncate text-steel">
        Showing only{" "}
        <span className="font-medium" style={{ color: spkInk }}>
          {name}
        </span>
        <span aria-hidden> · </span>
        <span className="sr-only">, </span>
        {shown} of {total} turns
      </span>
      <button
        type="button"
        onClick={onClear}
        className="shrink-0 inline-flex items-center gap-1 h-6 px-2 rounded-full text-[12px] font-medium cursor-pointer hover:bg-[var(--surface-hover)]"
        style={{ color: frostInk }}
      >
        <CloseGlyph size={12} />
        {FILTER_OFF_LABEL}
      </button>
    </div>
  );
}

/** More speakers than this collapse into avatars. */
export const COMPACT_SPEAKERS_OVER = 4;

export interface SpeakerRowItem {
  id: string;
  name: string;
  tint: number;
  unnamed: boolean;
}

/** "Priya" -> "P", "Jordan Lee" -> "JL"; an unnamed speaker shows its number. */
export function speakerInitials(item: Pick<SpeakerRowItem, "name" | "unnamed">): string {
  if (item.unnamed) return /(\d+)\s*$/.exec(item.name)?.[1] ?? "?";
  const words = item.name.trim().split(/\s+/).filter(Boolean);
  if (!words.length) return "?";
  const first = Array.from(words[0])[0] ?? "";
  const last = words.length > 1 ? (Array.from(words[words.length - 1])[0] ?? "") : "";
  return (first + last).toUpperCase();
}

interface SpeakerRowProps {
  speakers: SpeakerRowItem[];
  /** Filtered speaker, if any. */
  only: string | null;
  /** Speaker whose card is open. */
  openId?: string | null;
  /** Dashed chip edges (live: every label is provisional). */
  dashed?: boolean;
  /** Leading label ("Speakers so far"). */
  label?: string;
  onOpenCard: (id: string, anchor: HTMLElement) => void;
}

/** The speaker list: chips, or past four speakers a row of avatars with a
 *  control that shows the chips. Either way a click opens the speaker card,
 *  whose Filter action filters the transcript. */
export function SpeakerRow({ speakers, only, openId, dashed, label, onOpenCard }: SpeakerRowProps) {
  const compact = speakers.length > COMPACT_SPEAKERS_OVER;
  const [expanded, setExpanded] = useState(false);
  const showChips = !compact || expanded;
  return (
    // Show names is pinned right on one line, so toggling never moves it;
    // chips and avatars give up the space and wrap to its left.
    <div className="flex items-start gap-2">
    <div className="flex flex-1 min-w-0 flex-wrap gap-1.5 items-center" role={showChips ? undefined : "group"} aria-label={showChips ? undefined : "Speakers"}>
      {label && <span className="text-[11px] text-steel mr-1 whitespace-nowrap">{label}</span>}
      {showChips
        ? speakers.map((s) => (
            <SpeakerChip
              key={s.id}
              name={s.name}
              tint={s.tint}
              unnamed={s.unnamed}
              dashed={dashed}
              filtered={only === s.id}
              dimmed={!!only && only !== s.id}
              expanded={openId === s.id}
              onClick={(anchor) => onOpenCard(s.id, anchor)}
            />
          ))
        : speakers.map((s) => (
            <SpeakerAvatar
              key={s.id}
              item={s}
              filtered={only === s.id}
              dimmed={!!only && only !== s.id}
              expanded={openId === s.id}
              onClick={(anchor) => onOpenCard(s.id, anchor)}
            />
          ))}
    </div>
      {compact && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 whitespace-nowrap inline-flex items-center gap-1 h-7 px-2.5 rounded-full text-[12px] font-medium cursor-pointer hover:bg-[var(--surface-hover)]"
          style={{ color: frostInk }}
        >
          {expanded ? "Hide names" : "Show names"}
          <span className={`inline-flex transition-transform duration-150 ${expanded ? "rotate-180" : ""}`}>
            <ChevronGlyph size={11} />
          </span>
        </button>
      )}
    </div>
  );
}

function SpeakerAvatar({
  item,
  filtered,
  dimmed,
  expanded,
  onClick,
}: {
  item: SpeakerRowItem;
  filtered: boolean;
  dimmed: boolean;
  expanded: boolean;
  onClick: (anchor: HTMLElement) => void;
}) {
  const initials = speakerInitials(item);
  return (
    <HoverTooltip
      content={item.name}
      side="bottom-left"
      width="w-max max-w-56"
      focusVisibleClassName="group-has-[:focus-visible]:opacity-100"
    >
      <button
        type="button"
        aria-label={filtered ? `${item.name}, showing only their turns` : item.name}
        aria-haspopup="dialog"
        aria-expanded={expanded}
        data-speaker-avatar={item.id}
        onClick={(e) => onClick(e.currentTarget)}
        className={`relative w-7 h-7 rounded-full inline-flex items-center justify-center font-display font-semibold cursor-pointer transition-[opacity,background] duration-150 hover:opacity-100 ${initials.length > 1 ? "text-[10.5px] tracking-[0.02em]" : "text-[12px]"} ${dimmed ? "opacity-55" : ""}`}
        style={{
          ...spkVar(item.tint),
          color: item.unnamed ? "var(--color-steel)" : spkInk,
          background: item.unnamed ? "var(--surface-control)" : "color-mix(in srgb, var(--c) calc(var(--spk-tint) + 8%), transparent)",
          border: `1px ${item.unnamed ? "dashed" : "solid"} color-mix(in srgb, var(--c) ${item.unnamed ? 55 : 35}%, transparent)`,
          boxShadow: filtered ? "0 0 0 2px var(--surface-card), 0 0 0 3.5px var(--c)" : undefined,
        }}
      >
        <span aria-hidden>{initials}</span>
      </button>
    </HoverTooltip>
  );
}
