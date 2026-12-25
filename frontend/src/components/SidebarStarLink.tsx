import { useEffect, useState } from "react";
import { dismissReview, isStarLinkHidden } from "../lib/api/feedback";
import { getLockdownStatus } from "../lib/api/lockdown";
import { openStarLink, STAR_FAILURE_COPY } from "../lib/starLink";
import { StarGlyph } from "./StarGlyph";

interface SidebarStarLinkProps {
  connected: boolean;
  lockdown: boolean;
  onError: (message: string) => void;
}

/** The permanent star link. It stays after a click, since we can't tell who
 *  starred; only its X removes it, for good. */
export function SidebarStarLink({ connected, lockdown, onError }: SidebarStarLinkProps) {
  const [shown, setShown] = useState(false);
  const [opening, setOpening] = useState(false);

  // Wait for both answers, so a hidden link or Lockdown never flashes it.
  useEffect(() => {
    if (!connected) return;
    let current = true;
    Promise.all([isStarLinkHidden(), getLockdownStatus()])
      .then(([hidden, status]) => {
        if (current) setShown(hidden === false && status.enabled === false && status.managed === false);
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [connected, lockdown]);

  if (!shown || lockdown) return null;

  const star = async () => {
    if (opening) return;
    setOpening(true);
    const outcome = await openStarLink("sidebar");
    setOpening(false);
    if (outcome === "opened") void dismissReview("github");
    else onError(STAR_FAILURE_COPY[outcome]);
  };

  return (
    <div className="group relative">
      <button
        type="button"
        onClick={() => void star()}
        aria-label="Star on GitHub, opens in your browser"
        className="flex w-full items-center gap-2.5 rounded-full border border-[var(--border-hairline-steel)] bg-[var(--surface-control)] px-3.5 py-2 text-left text-[13px] font-medium text-steel transition-colors duration-200 hover:text-slate group-hover:bg-[var(--surface-hover)] cursor-pointer"
      >
        <StarGlyph />
        <span>Star on GitHub</span>
      </button>
      <button
        type="button"
        onClick={() => {
          setShown(false);
          void dismissReview("hide-link");
        }}
        aria-label="Hide star link"
        className="absolute right-1.5 top-1/2 grid size-6 -translate-y-1/2 place-items-center rounded-full text-steel opacity-0 transition-opacity duration-200 hover:text-slate group-hover:opacity-100 focus-visible:opacity-100 cursor-pointer"
      >
        <svg width="9" height="9" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
          <path d="M1.5 1.5l7 7M8.5 1.5l-7 7" />
        </svg>
      </button>
    </div>
  );
}
