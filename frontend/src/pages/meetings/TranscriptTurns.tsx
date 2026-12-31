import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent } from "react";
import { CopyGlyph } from "../../components/CopyGlyph";
import { HoverTooltip } from "../../components/HoverTooltip";
import type { MeetingTurn } from "../../lib/api/meetings";
import { ChevronGlyph, PencilGlyph, PlayOutlineGlyph, SplitGlyph } from "./icons";
import { formatClock, spkInk, spkVar, turnText } from "./meetingFormat";
import { BUSY_EDIT_HINT } from "./SpeakerRename";
import { SourceTag, inputSurface } from "./ui";

// Speaker-headings transcript: a coloured rail per turn and the speaker's name
// on every turn. Transcript text: never log it.

/** Edit mode on one turn: the selected words (inclusive indices into its
 *  words) and whether the replacement field is open over them. */
export interface TurnEdit {
  index: number;
  start: number | null;
  end: number | null;
  field: boolean;
  /** A typed character that opened the field; it replaces the selection. */
  seed?: string;
  error?: string | null;
}

export interface TurnActions {
  onPlay: (index: number) => void;
  /** The turn's speaker name was clicked: change who said the turn. */
  onReassign: (index: number, anchor: HTMLElement) => void;
  onCopy: (index: number) => void;
  /** Enter Edit mode on a turn. */
  onEdit?: (index: number) => void;
  /** Speaker and word edits are disabled while the meeting is busy. */
  reassignDisabled?: boolean;
  /** Turn whose speaker menu is open (keeps its actions visible). */
  openIndex?: number | null;
  /** Edit mode, if a turn is in it. */
  edit?: TurnEdit | null;
  /** A word was clicked in Edit mode; ``extend`` is a shift-click. */
  onEditSelect?: (index: number, word: number, extend: boolean) => void;
  onEditOpenField?: (seed?: string) => void;
  /** Save a correction; false when refused (the field stays open). */
  onEditCommit?: (text: string) => boolean;
  onEditCancelField?: () => void;
  onEditDelete?: () => void;
  /** Split the selection off to another speaker; the anchor is the turn row. */
  onEditSplit?: (anchor: HTMLElement) => void;
  onEditDone?: () => void;
  /** Text selected inside one turn, as inclusive word indices and the
   *  selection's viewport rectangle. */
  onSelectWords?: (index: number, first: number, last: number, rect: DOMRect) => void;
  /** Inline rename from the pencil beside a turn's name. ``current`` maps
   *  speaker ids to their stored name ('' when unnamed). */
  rename?: { current: Record<string, string>; suggestions: string[]; onSave: (speakerId: string, name: string) => void };
}

export const EDIT_TURN_LABEL = "Edit turn";
export const EDIT_HINT_EMPTY = "Select a word to fix it. Split gives words to another speaker.";
export const editHintSelected = (count: number) =>
  count === 1
    ? "Type to replace it. Enter or Split gives it to another speaker."
    : "Type to replace them. Enter or Split gives them to another speaker.";
export const SPLIT_TIP = "Give to another speaker";
export const SPLIT_DISABLED_TIP = "Select words first";
export const REPLACE_FIELD_LABEL = "Replace selected words";
export const EMPTY_TURN_ERROR = "A turn needs at least one word. Type a replacement or press Esc.";

/** Words covered by a text selection inside one turn's paragraph, or null.
 *  The paragraph's text is the words joined by single spaces. */
function selectedWords(p: HTMLElement, words: { text: string }[]): [number, number] | null {
  const sel = window.getSelection?.();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!p.contains(range.startContainer) || !p.contains(range.endContainer)) return null;
  const offsetOf = (node: Node, offset: number) => {
    const r = document.createRange();
    r.setStart(p, 0);
    r.setEnd(node, offset);
    return r.toString().length;
  };
  const from = offsetOf(range.startContainer, range.startOffset);
  const to = offsetOf(range.endContainer, range.endOffset);
  if (to <= from) return null;
  let pos = 0;
  let first = -1;
  let last = -1;
  words.forEach((w, i) => {
    const start = pos;
    const end = pos + w.text.length;
    pos = end + 1;
    if (end > from && start < to) {
      if (first === -1) first = i;
      last = i;
    }
  });
  return first === -1 ? null : [first, last];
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
  const [renaming, setRenaming] = useState<number | null>(null);
  const edit = actions?.edit ?? null;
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
        const editing = edit?.index === i;
        const dimmed = edit != null && !editing;
        const name = names[t.speaker_id] ?? t.speaker_id;
        const canChange = !!actions && !actions.reassignDisabled;
        const sel: [number, number] | null =
          editing && edit.start != null ? [edit.start, edit.end ?? edit.start] : null;
        const selCount = sel ? sel[1] - sel[0] + 1 : 0;
        const rowOf = (el: HTMLElement) => el.closest<HTMLElement>("[data-turn-index]") ?? el;
        // The menu opens at the first highlighted word, beside the text it
        // changes; the whole row can be taller than the window, which pushed
        // the menu above the turn, far from the selection.
        const splitAnchor = (el: HTMLElement) => {
          const row = rowOf(el);
          return (sel && row.querySelector<HTMLElement>(`[data-word-index="${sel[0]}"]`)) || row;
        };
        const onWordsKey = (e: ReactKeyboardEvent<HTMLElement>) => {
          if (!editing || edit.field || !sel || e.ctrlKey || e.metaKey || e.altKey) return;
          if (e.shiftKey && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
            // Shift+Arrow extends the selection a word at a time.
            e.preventDefault();
            const to = e.key === "ArrowRight" ? Math.min(sel[1] + 1, t.words.length - 1) : Math.max(sel[0] - 1, 0);
            actions?.onEditSelect?.(i, to, true);
            e.currentTarget.querySelector<HTMLElement>(`[data-word-index="${to}"]`)?.focus();
          } else if (e.key === "Enter") {
            e.preventDefault();
            actions?.onEditSplit?.(splitAnchor(e.currentTarget));
          } else if (e.key === "F2") {
            e.preventDefault();
            actions?.onEditOpenField?.();
          } else if (e.key === "Backspace" || e.key === "Delete") {
            e.preventDefault();
            actions?.onEditDelete?.();
          } else if (e.key.length === 1 && e.key !== " ") {
            e.preventDefault();
            actions?.onEditOpenField?.(e.key);
          }
        };
        return (
          <div
            key={`${t.speaker_id}-${t.start}-${i}`}
            data-turn-index={i}
            data-turn-start={t.start}
            className={`grid grid-cols-[44px_1fr] gap-x-2.5 py-0.5 transition-opacity duration-200 ${first ? "mt-3.5" : "mt-1.5"}`}
            style={{
              ...(source !== undefined ? { ["--c" as string]: "var(--color-steel)" } : spkVar(tints[t.speaker_id] ?? 1)),
              ...(dimmed ? { opacity: 0.45 } : {}),
            }}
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
              className={`font-mono tabular-nums text-[11px] text-right ${first || source === undefined ? "pt-[5px]" : "pt-[3px]"}`}
              style={{ color: "color-mix(in srgb, var(--color-steel) 65%, transparent)" }}
            >
              {formatClock(t.start)}
            </div>
            <div
              className="relative py-0.5 pl-3 rounded-r-[10px] transition-[background] duration-300"
              style={{
                paddingRight: actions && !editing ? 88 : 12,
                borderLeft: "2px solid color-mix(in srgb, var(--c) 45%, transparent)",
                background: flash
                  ? "color-mix(in srgb, var(--c) 14%, transparent)"
                  : editing
                    ? "color-mix(in srgb, var(--color-frost) 7%, transparent)"
                    : hover === i && !edit
                      ? "color-mix(in srgb, var(--c) 6%, transparent)"
                      : undefined,
                boxShadow: editing ? "inset 0 0 0 1px color-mix(in srgb, var(--color-frost) 30%, transparent)" : undefined,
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
              {source === undefined && (
                <span className="group/name flex items-center gap-1 mt-0.5 mb-[3px] min-h-[19px]" data-testid="turn-speaker">
                  {renaming === i && actions?.rename ? (
                    <RenameField
                      name={name}
                      current={actions.rename.current[t.speaker_id] ?? ""}
                      suggestions={actions.rename.suggestions.filter((n) => !Object.values(names).includes(n)).slice(0, 3)}
                      onSave={(value) => {
                        setRenaming(null);
                        actions.rename?.onSave(t.speaker_id, value);
                      }}
                      onCancel={() => setRenaming(null)}
                    />
                  ) : (
                    <>
                      <button
                        type="button"
                        aria-label={canChange ? `${name}, change speaker` : undefined}
                        title={canChange ? "Change speaker" : undefined}
                        onClick={(e) =>
                          canChange ? actions.onReassign(i, e.currentTarget) : onNameClick?.(t.speaker_id, e.currentTarget)
                        }
                        className="inline-flex items-center gap-0.5 text-[12px] font-semibold rounded-md cursor-pointer hover:underline underline-offset-[3px]"
                        style={{ color: spkInk }}
                      >
                        {name}
                        {canChange && (
                          <ChevronGlyph size={11} className={`${editing ? "opacity-80" : "opacity-0"} group-hover/name:opacity-80 transition-opacity`} />
                        )}
                      </button>
                      {/* Hidden in Edit mode, where the name itself changes the speaker
                          and the turn's own pencil is Edit. */}
                      {actions?.rename && !actions.reassignDisabled && !editing && (
                        <HoverTooltip content={`Rename ${name}`} side="auto" width="w-max">
                          <button
                            type="button"
                            aria-label={`Rename ${name}`}
                            onClick={() => setRenaming(i)}
                            className="w-5 h-5 rounded-full inline-flex items-center justify-center text-steel cursor-pointer opacity-0 group-hover/name:opacity-100 focus-visible:opacity-100 hover:bg-[var(--surface-hover)] hover:text-slate transition-opacity"
                          >
                            <PencilGlyph size={11} />
                          </button>
                        </HoverTooltip>
                      )}
                    </>
                  )}
                  {provisional && <SourceTag>provisional</SourceTag>}
                </span>
              )}
              {editing && (
                <div className="flex items-center gap-2 mb-1 text-[11.5px] text-steel min-h-[24px]">
                  {edit.error ? (
                    <span role="alert" data-testid="edit-hint" className="text-[var(--color-rose-text)]">{edit.error}</span>
                  ) : edit.field ? (
                    <span aria-live="polite" data-testid="edit-hint">
                      <Kbd>Enter</Kbd> saves. <Kbd>Esc</Kbd> cancels.
                    </span>
                  ) : (
                    <span aria-live="polite" data-testid="edit-hint">
                      {sel ? editHintSelected(selCount) : EDIT_HINT_EMPTY}
                    </span>
                  )}
                  <span className="ml-auto flex items-center gap-1.5">
                    <HoverTooltip content={sel ? SPLIT_TIP : SPLIT_DISABLED_TIP} side="auto" width="w-max">
                      <button
                        type="button"
                        disabled={!sel || edit.field}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={(e) => actions?.onEditSplit?.(splitAnchor(e.currentTarget))}
                        className="inline-flex items-center gap-1 text-[11.5px] text-slate px-2.5 py-0.5 rounded-full border border-[var(--border-hairline-steel)] cursor-pointer hover:bg-[var(--surface-hover)] disabled:opacity-45 disabled:cursor-default"
                      >
                        <SplitGlyph size={12} />
                        Split
                      </button>
                    </HoverTooltip>
                    <button
                      type="button"
                      onClick={() => actions?.onEditDone?.()}
                      className="text-[11.5px] text-slate px-2.5 py-0.5 rounded-full border border-[var(--border-hairline-steel)] cursor-pointer hover:bg-[var(--surface-hover)]"
                    >
                      Done
                    </button>
                  </span>
                </div>
              )}
              {editing ? (
                <p
                  className="m-0 text-[13px] leading-[1.6] text-slate"
                  role="group"
                  aria-label={`Words from ${name} at ${formatClock(t.start)}`}
                  onKeyDown={onWordsKey}
                >
                  {t.words.map((w, wi) => {
                    const on = sel != null && wi >= sel[0] && wi <= sel[1];
                    if (edit.field && sel && on) {
                      if (wi !== sel[0]) return null;
                      return (
                        <span key={wi}>
                          {wi > 0 && " "}
                          <EditField
                            initial={t.words.slice(sel[0], sel[1] + 1).map((x) => x.text).join(" ")}
                            seed={edit.seed}
                            onCommit={(text) => actions?.onEditCommit?.(text) ?? false}
                            onCancel={() => actions?.onEditCancelField?.()}
                          />
                        </span>
                      );
                    }
                    return (
                      <span key={wi}>
                        {wi > 0 && <span className={on && wi > sel![0] ? "bg-[color-mix(in_srgb,var(--color-frost)_22%,transparent)]" : undefined}> </span>}
                        <button
                          type="button"
                          data-word-index={wi}
                          aria-pressed={on}
                          onClick={(e) => {
                            // WebKit (the Mac app) doesn't focus a button on
                            // click, so typing, F2, Enter and Delete would
                            // never reach the group's key handler.
                            e.currentTarget.focus();
                            actions?.onEditSelect?.(i, wi, e.shiftKey);
                          }}
                          onDoubleClick={() => actions?.onEditOpenField?.()}
                          className="inline p-0 m-0 bg-transparent text-inherit cursor-text rounded-[3px] focus-visible:outline-2"
                          style={{
                            font: "inherit",
                            background: on ? "color-mix(in srgb, var(--color-frost) 22%, transparent)" : undefined,
                          }}
                        >
                          {w.text}
                        </button>
                      </span>
                    );
                  })}
                </p>
              ) : (
              <p
                className="m-0 text-[13px] leading-[1.6] text-slate select-text"
                style={last ? { color: "color-mix(in srgb, var(--color-slate) 55%, transparent)" } : undefined}
                onMouseUp={actions?.onSelectWords && !actions.reassignDisabled && !edit ? (e: ReactMouseEvent<HTMLParagraphElement>) => {
                  const p = e.currentTarget;
                  const picked = selectedWords(p, t.words);
                  const range = window.getSelection?.()?.getRangeAt(0);
                  if (picked && range) actions.onSelectWords?.(i, picked[0], picked[1], range.getBoundingClientRect());
                } : undefined}
              >
                {turnText(t)}
                {last && (
                  <span aria-hidden className="inline-block w-0.5 h-3.5 ml-0.5 align-[-2px] animate-pulse" style={{ background: "var(--color-frost)" }} />
                )}
              </p>
              )}
              {actions && !edit && (
                <div className={`absolute right-1 top-0.5 flex gap-0.5 transition-opacity duration-150 ${showActions ? "opacity-100" : "opacity-0 focus-within:opacity-100"}`}>
                  <TurnIconButton label={`Play from ${formatClock(t.start)}`} onClick={() => actions.onPlay(i)}>
                    <PlayOutlineGlyph size={13} />
                  </TurnIconButton>
                  <TurnIconButton label="Copy turn" onClick={() => actions.onCopy(i)}>
                    <CopyGlyph size={13} />
                  </TurnIconButton>
                  {actions.onEdit && t.words.length > 0 && (
                    <HoverTooltip content={actions.reassignDisabled ? BUSY_EDIT_HINT : EDIT_TURN_LABEL} side="auto" width={actions.reassignDisabled ? "w-56" : "w-max"}>
                      <TurnIconButton
                        label={EDIT_TURN_LABEL}
                        disabled={actions.reassignDisabled}
                        onClick={() => actions.onEdit?.(i)}
                      >
                        <PencilGlyph size={13} />
                      </TurnIconButton>
                    </HoverTooltip>
                  )}
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function Kbd({ children }: { children: React.ReactNode }) {
  return <kbd className="font-mono text-[10px] px-1.5 rounded-[5px] border border-[var(--border-hairline-steel)]">{children}</kbd>;
}

/** Inline replacement field over the selected words. Enter saves, Esc
 *  cancels, and leaving the field saves a changed value. */
function EditField({ initial, seed, onCommit, onCancel }: {
  initial: string;
  seed?: string;
  onCommit: (text: string) => boolean;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState(seed ?? initial);
  const ref = useRef<HTMLInputElement>(null);
  const settled = useRef(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.focus();
    if (seed === undefined) el.select();
    else el.setSelectionRange(el.value.length, el.value.length);
    // Focus once, on open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const settle = (save: boolean) => {
    if (settled.current) return;
    if (save && draft !== initial) {
      // A refused value (an emptied turn) keeps the field open.
      if (onCommit(draft)) settled.current = true;
      return;
    }
    settled.current = true;
    onCancel();
  };
  return (
    <input
      ref={ref}
      aria-label={REPLACE_FIELD_LABEL}
      value={draft}
      size={Math.max(draft.length + 1, 3)}
      onChange={(e) => setDraft(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          settle(true);
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          settle(false);
        }
      }}
      onBlur={() => settle(true)}
      className="px-1 -mx-1 rounded-[5px] text-slate"
      style={{ ...inputSurface, font: "inherit", lineHeight: "inherit" }}
    />
  );
}

/** Inline rename for a turn's speaker, from the pencil beside the name. */
function RenameField({ name, current, suggestions, onSave, onCancel }: {
  name: string;
  current: string;
  suggestions: string[];
  onSave: (value: string) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState(current);
  const ref = useRef<HTMLInputElement>(null);
  const settled = useRef(false);
  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, []);
  const settle = (value: string | null) => {
    if (settled.current) return;
    settled.current = true;
    const v = value?.trim() ?? "";
    if (v && v !== current.trim()) onSave(v);
    else onCancel();
  };
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <input
        ref={ref}
        aria-label={`Name for ${name}`}
        placeholder={current ? undefined : "Add a name"}
        value={draft}
        maxLength={200}
        size={Math.max(draft.length + 2, 12)}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            settle(draft);
          } else if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            settle(null);
          }
        }}
        onBlur={() => settle(draft)}
        className="h-[22px] px-2 rounded-full text-[12px] font-semibold text-slate placeholder:text-steel/60 placeholder:font-normal"
        style={inputSurface}
      />
      {!current && suggestions.length > 0 && (
        <>
          <span className="text-[11px] text-steel">From past meetings</span>
          {suggestions.map((n) => (
            <button
              key={n}
              type="button"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => settle(n)}
              className="text-[11px] px-2 py-px rounded-full border border-[var(--border-hairline-steel)] text-slate cursor-pointer hover:bg-[var(--surface-hover)]"
            >
              {n}
            </button>
          ))}
        </>
      )}
    </span>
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
