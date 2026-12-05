import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from "react";

// Live transcript scrolling: follow the newest line while the view is at the
// bottom; scrolling up stops following and scrolling back down resumes it.
// While not following, the line at the top of the view stays put when turns
// above it change (speaker labels regroup words into different turns), so
// nothing jumps. Turns are found by `data-turn-start` (TranscriptTurns).

/** Within this distance of the bottom counts as at the bottom. */
export const FOLLOW_SLACK_PX = 24;

interface Anchor {
  start: number;
  offset: number;
}

function turnElements(el: HTMLElement): HTMLElement[] {
  return Array.from(el.querySelectorAll<HTMLElement>("[data-turn-start]"));
}

/** The first turn whose bottom is inside the view, and its offset from the top. */
function topAnchor(el: HTMLElement): Anchor | null {
  const top = el.getBoundingClientRect().top;
  for (const turn of turnElements(el)) {
    const rect = turn.getBoundingClientRect();
    if (rect.bottom > top) return { start: Number(turn.dataset.turnStart), offset: rect.top - top };
  }
  return null;
}

/** The turn now holding `start`: the same start, or the last one before it. */
function anchorElement(el: HTMLElement, start: number): HTMLElement | null {
  let found: HTMLElement | null = null;
  for (const turn of turnElements(el)) {
    if (Number(turn.dataset.turnStart) <= start) found = turn;
    else break;
  }
  return found;
}

/** Keep `ref`'s scroll region following its newest content (see above).
 *  `content` changes whenever the rendered turns change. Returns the scroll
 *  handler for the region. */
export function useFollowLatest(ref: RefObject<HTMLElement | null>, content: unknown): () => void {
  const following = useRef(true);
  const anchor = useRef<Anchor | null>(null);

  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_SLACK_PX;
    anchor.current = following.current ? null : topAnchor(el);
  }, [ref]);

  const settle = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    if (following.current) {
      el.scrollTop = el.scrollHeight;
    } else if (anchor.current) {
      const turn = anchorElement(el, anchor.current.start);
      if (turn) {
        const offset = turn.getBoundingClientRect().top - el.getBoundingClientRect().top;
        el.scrollTop += offset - anchor.current.offset;
      }
    }
    measure();
  }, [ref, measure]);

  // After every content change, before paint: no visible jump.
  useLayoutEffect(settle, [content, settle]);

  // The region shrinks or grows (note composer, window): stay at the bottom.
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => settle());
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, settle]);

  return measure;
}
