import { useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { CopyGlyph } from "../../components/CopyGlyph";
import { HoverTooltip } from "../../components/HoverTooltip";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import type { MeetingTurn } from "../../lib/api/meetings";
import { ChevronGlyph, PencilGlyph, PlayOutlineGlyph, SplitGlyph } from "./icons";
import { formatClock, spkFill, spkInk, spkVar, turnText } from "./meetingFormat";
import { BUSY_EDIT_HINT } from "./SpeakerRename";
import { popSurface, SourceTag } from "./ui";

// Speaker-headings transcript: a coloured rail per turn and the speaker's name
// on every turn. Transcript text: never log it.

/** Edit mode on one turn. The draft text lives in the editor. */
export interface TurnEdit {
  index: number;
  error?: string | null;
  /** A save or split is in flight. */
  saving?: boolean;
  /** The speaker menu is open for a split of the draft at these offsets. */
  pending?: { start: number; end: number } | null;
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
  /** Save the edited text of the turn in Edit mode. */
  onEditSave?: (text: string) => void;
  /** Leave Edit mode without saving. */
  onEditCancel?: () => void;
  /** The draft changed (clears an error). */
  onEditChange?: () => void;
  /** Split the draft at character offsets (equal for a cursor); the anchor
   *  is the Split button until the preview shows the words that move. */
  onEditSplit?: (text: string, start: number, end: number, anchor: HTMLElement) => void;
  /** The preview's first moving word, where the speaker menu should sit. */
  onEditSplitAnchor?: (anchor: HTMLElement) => void;
  /** Text selected inside one turn, as inclusive word indices and the
   *  selection's viewport rectangle. */
  onSelectWords?: (index: number, first: number, last: number, rect: DOMRect) => void;
  /** Inline rename from the pencil beside a turn's name. ``current`` maps
   *  speaker ids to their stored name ('' when unnamed). */
}

export const EDIT_TIP = "Edit";
export const ASSIGN_SPEAKER = "Assign speaker";
export const EDIT_FIELD_LABEL = "Turn text";
export const SPLIT_CURSOR_TIP = "Move the rest of this turn, from the cursor, to another speaker";
export const SPLIT_SELECTION_TIP = "Move the selected words to another speaker";
export const SPLIT_DISABLED_TIP = "Put the cursor where the other speaker starts, or select their words";
export const EMPTY_TURN_ERROR = "A turn needs at least one word. Type some, or press Esc to keep the original.";


/** The words of ``text`` a split at ``start..end`` moves, as a character
 *  span and a word count, or null when nothing would move. A selection moves
 *  the words it touches; a cursor moves the words from the cursor to the end
 *  (a cursor inside a word moves that word too). The backend applies the
 *  same rule. */
export function splitSpan(text: string, start: number, end: number): { from: number; to: number; count: number } | null {
  const lo = Math.min(start, end);
  const hi = Math.max(start, end);
  const words = [...text.matchAll(/\S+/g)].map((m) => [m.index!, m.index! + m[0].length] as const);
  const first = words.findIndex(([, e]) => e > lo);
  const hit = lo === hi
    ? (first === -1 ? [] : words.slice(first))
    : words.filter(([s, e]) => s < hi && e > lo);
  if (!hit.length) return null;
  return { from: hit[0][0], to: hit[hit.length - 1][1], count: hit.length };
}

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
              className={`relative pl-3 pt-0.5 rounded-r-[10px] transition-[background] duration-300 ${editing ? "pb-2" : "pb-0.5"}`}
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
                <span className="group/name flex items-center gap-1 h-6" data-testid="turn-speaker">
                  {(() => {
                    // At rest the plain name; on row hover or focus, the
                    // speaker chip's tint pill with a chevron; in Edit mode the
                    // pill gets an edge, like a dropdown trigger.
                    const pill = canChange && (editing || (hover === i && !edit));
                    const button = (
                      <button
                        type="button"
                        aria-label={canChange ? `${name}, ${ASSIGN_SPEAKER.toLowerCase()}` : onNameClick ? `${name}, speaker details` : undefined}
                        aria-haspopup={canChange ? "menu" : undefined}
                        aria-expanded={canChange ? actions.openIndex === i : undefined}
                        onClick={(e) =>
                          canChange ? actions.onReassign(i, e.currentTarget) : onNameClick?.(t.speaker_id, e.currentTarget)
                        }
                        className={`inline-flex items-center gap-0.5 h-6 text-[12px] font-semibold rounded-full cursor-pointer transition-colors ${canChange ? "-ml-1.5 px-1.5 focus-visible:bg-[color-mix(in_srgb,var(--c)_var(--spk-tint),transparent)]" : "hover:underline underline-offset-[3px]"}`}
                        style={{
                          color: spkInk,
                          background: pill ? spkFill : undefined,
                          border: canChange ? `1px solid ${editing ? "var(--border-hairline-steel)" : "transparent"}` : undefined,
                        }}
                      >
                        {name}
                        {canChange && (
                          <ChevronGlyph size={11} className={`${pill ? "opacity-80" : "opacity-0"} group-focus-within/name:opacity-80 transition-opacity`} />
                        )}
                      </button>
                    );
                    return canChange ? (
                      <HoverTooltip content={actions.openIndex === i ? null : ASSIGN_SPEAKER} side="auto" width="w-max">
                        {button}
                      </HoverTooltip>
                    ) : (
                      button
                    );
                  })()}
                  {provisional && <SourceTag>provisional</SourceTag>}
                </span>
              )}
              {editing ? (
                <TurnEditor
                  initial={turnText(t)}
                  edit={edit}
                  onSave={(text) => actions?.onEditSave?.(text)}
                  onCancel={() => actions?.onEditCancel?.()}
                  onChange={() => actions?.onEditChange?.()}
                  onSplit={(text, start, end, anchor) => actions?.onEditSplit?.(text, start, end, anchor)}
                  onSplitAnchor={(anchor) => actions?.onEditSplitAnchor?.(anchor)}
                />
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
                  <TurnIconButton tip="Play" label={`Play from ${formatClock(t.start)}`} onClick={() => actions.onPlay(i)}>
                    <PlayOutlineGlyph size={13} />
                  </TurnIconButton>
                  <TurnIconButton tip="Copy" label={`Copy turn at ${formatClock(t.start)}`} onClick={() => actions.onCopy(i)}>
                    <CopyGlyph size={13} />
                  </TurnIconButton>
                  {actions.onEdit && t.words.length > 0 && (
                    <TurnIconButton
                      tip={actions.reassignDisabled ? BUSY_EDIT_HINT : EDIT_TIP}
                      tipWidth={actions.reassignDisabled ? "w-56" : undefined}
                      label={`Edit turn at ${formatClock(t.start)}`}
                      disabled={actions.reassignDisabled}
                      onClick={() => actions.onEdit?.(i)}
                    >
                      <PencilGlyph size={13} />
                    </TurnIconButton>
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

/** One turn's text as an editable field, with Split, Cancel and Save.
 *  Enter saves and Esc cancels. While the speaker menu is open for a split,
 *  the text shows with the words that move highlighted. */
function TurnEditor({ initial, edit, onSave, onCancel, onChange, onSplit, onSplitAnchor }: {
  initial: string;
  edit: TurnEdit;
  onSave: (text: string) => void;
  onCancel: () => void;
  onChange: () => void;
  onSplit: (text: string, start: number, end: number, anchor: HTMLElement) => void;
  onSplitAnchor: (anchor: HTMLElement) => void;
}) {
  const [draft, setDraft] = useState(initial);
  const [caret, setCaret] = useState<[number, number]>([initial.length, initial.length]);
  const ref = useRef<HTMLTextAreaElement>(null);
  const markRef = useRef<HTMLElement>(null);
  const pending = edit.pending ?? null;
  // The speaker menu moves beside the words that move, as it does for a
  // selection outside Edit mode, instead of staying on the Split button.
  useLayoutEffect(() => {
    if (pending && markRef.current) onSplitAnchor(markRef.current);
    // Once per opened menu.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending?.start, pending?.end]);
  // Grow with the text (WebKit has no field-sizing).
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    // scrollHeight leaves out the border, which border-box height includes.
    el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`;
  }, [draft, pending]);
  // Focus on open and when the speaker menu closes, keeping the caret.
  useEffect(() => {
    if (pending) return;
    const el = ref.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(caret[0], caret[1]);
    // Only on open and when the menu closes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending]);
  const span = splitSpan(draft, caret[0], caret[1]);
  const selecting = caret[0] !== caret[1];
  const track = (el: HTMLTextAreaElement) => setCaret([el.selectionStart, el.selectionEnd]);
  const moving = pending ? splitSpan(draft, pending.start, pending.end) : null;
  return (
    <>
      {/* On the speaker-name row, where Play, Copy and Edit sit on hover:
          the pencil that opened Edit mode becomes these controls, and the
          text doesn't move down. */}
      <span className="absolute right-1 top-0.5 h-6 flex items-center gap-3" data-testid="edit-actions">
        <HoverTooltip content={pending ? null : !span ? SPLIT_DISABLED_TIP : selecting ? SPLIT_SELECTION_TIP : SPLIT_CURSOR_TIP} side="top" width="w-max">
          <SecondaryButton
            type="button"
            disabled={!span || edit.saving || !!pending}
            onMouseDown={(e) => e.preventDefault()}
            onClick={(e) => onSplit(draft, caret[0], caret[1], e.currentTarget)}
            className="inline-flex items-center gap-1 h-6 px-2.5 rounded-full text-[12px] font-medium text-slate whitespace-nowrap disabled:opacity-45"
          >
            <SplitGlyph size={12} />
            Split
          </SecondaryButton>
        </HoverTooltip>
        <span className="flex items-center gap-1">
          <button
            type="button"
            aria-keyshortcuts="Escape"
            onMouseDown={(e) => e.preventDefault()}
            onClick={onCancel}
            className="h-6 px-2.5 rounded-full text-[12px] font-medium text-steel cursor-pointer hover:text-slate hover:bg-[var(--surface-hover)]"
          >
            Cancel
          </button>
          <PrimaryButton
            type="button"
            aria-keyshortcuts="Enter"
            disabled={edit.saving}
            onMouseDown={(e) => e.preventDefault()}
            onClick={(e) => {
              // Save sits where the pencil was, so the second click of a
              // double-click on Edit lands here; it must not save.
              if (e.detail < 2) onSave(draft);
            }}
            className="inline-flex items-center h-6 px-2.5 text-[12px] font-medium"
          >
            Save
          </PrimaryButton>
        </span>
      </span>
      {pending ? (
        <p className="m-0 mt-1.5 -mx-1.5 px-2 py-0.5 text-[13px] leading-[1.6] text-slate whitespace-pre-wrap break-words" data-testid="split-preview">
          {moving ? (
            <>
              {draft.slice(0, moving.from)}
              <span ref={markRef} aria-hidden data-testid="split-anchor" />
              <mark className="text-inherit rounded-[3px]" style={{ background: "color-mix(in srgb, var(--color-frost) 22%, transparent)" }}>
                {draft.slice(moving.from, moving.to)}
              </mark>
              {draft.slice(moving.to)}
            </>
          ) : (
            draft
          )}
        </p>
      ) : (
        <textarea
          ref={ref}
          aria-label={EDIT_FIELD_LABEL}
          value={draft}
          rows={1}
          spellCheck
          readOnly={edit.saving}
          onChange={(e) => {
            setDraft(e.target.value);
            track(e.target);
            onChange();
          }}
          onSelect={(e) => track(e.currentTarget)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Enter") {
              // A turn is one paragraph: Enter saves instead of breaking the line.
              e.preventDefault();
              if (!edit.saving) onSave(draft);
            } else if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              onCancel();
            }
          }}
          // As Meeting notes' edit-in-place text: a fill and the one global
          // focus ring, no border of its own, so a single line marks the field.
          className="block w-[calc(100%+12px)] resize-none overflow-hidden m-0 mt-1.5 -mx-1.5 px-2 py-0.5 rounded-[var(--radius-input)] text-[13px] leading-[1.6] text-slate bg-[var(--surface-control)]"
          style={{ fontFamily: "inherit" }}
        />
      )}
      {edit.error && (
        <p role="alert" data-testid="edit-error" className="m-0 mt-1.5 text-[11.5px] text-[var(--color-rose-text)]">
          {edit.error}
        </p>
      )}
    </>
  );
}

/** Inline rename for a speaker, from the pencil on its row in the speaker menu. */
export const NEW_SPEAKER_FIELD_LABEL = "Name for the new speaker";
export const NEW_SPEAKER_PLACEHOLDER = "Name (optional)";
export const NEW_SPEAKER_ADD = "Add";

/** Rename a speaker in place, or (``newSpeaker``) name one being created:
 *  then an empty name still confirms, an Add button confirms too, and
 *  leaving the field cancels rather than creating a speaker by accident. */
export const NAME_SUGGESTIONS_CAPTION = "From past meetings";
export const NAME_SUGGESTIONS_LABEL = "Names from past meetings";
// Typing waits this long before asking for names, so each keystroke isn't a request.
const SUGGEST_DEBOUNCE_MS = 120;
// Option rows plus the caption, for deciding whether the list fits below the field.
const SUGGEST_ROW_PX = 28;
const SUGGEST_CAPTION_PX = 24;

export function RenameField({ name, current, suggest, onSave, onCancel, newSpeaker = false }: {
  name: string;
  current: string;
  /** Past names matching a query (empty: the most recent), already ranked. */
  suggest?: (query: string) => Promise<string[]>;
  onSave: (value: string) => void;
  onCancel: () => void;
  newSpeaker?: boolean;
}) {
  const [draft, setDraft] = useState(current);
  const [options, setOptions] = useState<string[]>([]);
  const [active, setActive] = useState(-1);
  // Esc closes the list without leaving the field; typing opens it again.
  const [listClosed, setListClosed] = useState(false);
  const [above, setAbove] = useState(false);
  const ref = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const settled = useRef(false);
  const listId = useId();
  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, []);

  // Ask for names as the text changes. An unchanged name, or an empty field
  // for a speaker who already has one, offers nothing.
  useEffect(() => {
    const query = draft.trim();
    const wanted = suggest && (query ? query !== current.trim() : !current.trim());
    if (!wanted) {
      setOptions([]);
      return;
    }
    let stale = false;
    const timer = window.setTimeout(
      () => {
        suggest(query)
          .then((list) => {
            if (!stale) setOptions(list);
          })
          .catch(() => {
            if (!stale) setOptions([]);
          });
      },
      query ? SUGGEST_DEBOUNCE_MS : 0,
    );
    return () => {
      stale = true;
      window.clearTimeout(timer);
    };
  }, [draft, current, suggest]);

  const open = options.length > 0 && !listClosed;
  useEffect(() => setActive(-1), [options]);

  // Below the field when it fits in the window, otherwise above it.
  useLayoutEffect(() => {
    if (!open || !wrapRef.current) return;
    const r = wrapRef.current.getBoundingClientRect();
    const need = SUGGEST_CAPTION_PX + options.length * SUGGEST_ROW_PX + 12;
    setAbove(window.innerHeight - r.bottom < need && r.top > need);
  }, [open, options.length]);

  const settle = (value: string | null) => {
    if (settled.current) return;
    settled.current = true;
    const v = value?.trim() ?? "";
    if (newSpeaker) return value === null ? onCancel() : onSave(v);
    if (v && v !== current.trim()) onSave(v);
    else onCancel();
  };
  const optionId = (i: number) => `${listId}-${i}`;
  return (
    <span className="flex-1 min-w-0 flex items-center gap-1.5">
      <span ref={wrapRef} className="relative flex-1 min-w-0 flex">
        <input
          ref={ref}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={open ? listId : undefined}
          aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
          aria-label={newSpeaker ? NEW_SPEAKER_FIELD_LABEL : `Name for ${name}`}
          placeholder={newSpeaker ? NEW_SPEAKER_PLACEHOLDER : current ? undefined : "Add a name"}
          value={draft}
          maxLength={200}
          onChange={(e) => {
            setDraft(e.target.value);
            setListClosed(false);
          }}
          onKeyDown={(e) => {
            if (open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
              e.preventDefault();
              const n = options.length;
              setActive((a) => (e.key === "ArrowDown" ? (a + 1) % n : a <= 0 ? n - 1 : a - 1));
            } else if (e.key === "Enter") {
              e.preventDefault();
              settle(open && active >= 0 ? options[active] : draft);
            } else if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              if (open) setListClosed(true);
              else settle(null);
            }
          }}
          onBlur={() => settle(newSpeaker ? null : draft)}
          // The menu row's own geometry, with the turn editor's field recipe:
          // a fill and the one global focus ring, no border.
          className="h-6 flex-1 min-w-0 px-2 rounded-[var(--radius-input)] text-[12.5px] text-slate bg-[var(--surface-control)] placeholder:text-steel/60"
        />
        {open && (
          // Floats over the menu, so the menu never changes height for it.
          <div
            id={listId}
            role="listbox"
            aria-label={NAME_SUGGESTIONS_LABEL}
            className={`absolute left-0 right-0 z-10 p-1 ${above ? "bottom-[calc(100%+4px)]" : "top-[calc(100%+4px)]"}`}
            style={popSurface}
          >
            <div aria-hidden className="text-[11px] text-steel px-2 pt-1 pb-0.5">{NAME_SUGGESTIONS_CAPTION}</div>
            {options.map((n, i) => (
              <div
                key={n}
                id={optionId(i)}
                role="option"
                aria-selected={i === active}
                // Keeps the field focused, so its blur doesn't settle first.
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setActive(i)}
                onClick={() => settle(n)}
                className={`h-7 px-2 flex items-center rounded-[var(--radius-input)] text-[12.5px] text-slate cursor-pointer truncate ${i === active ? "bg-[color-mix(in_srgb,var(--color-frost)_12%,transparent)]" : ""}`}
              >
                {n}
              </div>
            ))}
          </div>
        )}
      </span>
      {newSpeaker && (
        <PrimaryButton
          type="button"
          // Keeps the field focused, so its blur doesn't cancel first.
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => settle(draft)}
          className="inline-flex items-center h-6 px-2.5 text-[12px] font-medium"
        >
          {NEW_SPEAKER_ADD}
        </PrimaryButton>
      )}
    </span>
  );
}

/** A turn's hover action: a 24px icon button with its tooltip, so Play,
 *  Copy and Edit stay one recipe. */
function TurnIconButton({
  tip,
  tipWidth = "w-max",
  label,
  onClick,
  disabled,
  children,
}: {
  tip: string;
  tipWidth?: string;
  label: string;
  onClick: (e: React.MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <HoverTooltip content={tip} side="auto" width={tipWidth}>
      <button
        type="button"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
        className="w-6 h-6 rounded-full inline-flex items-center justify-center text-steel cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate disabled:opacity-40 disabled:cursor-default"
      >
        {children}
      </button>
    </HoverTooltip>
  );
}
