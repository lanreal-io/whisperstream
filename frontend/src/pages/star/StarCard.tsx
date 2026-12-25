import type { CSSProperties, Ref } from "react";
import { PrimaryButton } from "../../components/PrimaryButton";
import { StarGlyph } from "../../components/StarGlyph";
import { STAR_FAILURE_COPY, type StarOutcome } from "../../lib/starLink";
import { HUD_DARK_DESKTOP_PALETTE, HUD_LIGHT_DESKTOP_PALETTE } from "../hud/material";

export type StarAsk = "first" | "later";
export type StarNotice = Exclude<StarOutcome, "opened">;

const COPY: Record<StarAsk, { title: string; body: string }> = {
  first: {
    title: "Enjoying Whisperstream?",
    body: "It's free, and a star on GitHub is all we ask. It helps other people find it.",
  },
  later: {
    title: "Help more people find Whisperstream",
    body: "A star on GitHub is all we ask.",
  },
};

interface StarCardProps {
  ask: StarAsk;
  theme: "light" | "dark";
  notice?: StarNotice | null;
  opening?: boolean;
  onStar: () => void;
  onClose: () => void;
  onNever: () => void;
  ref?: Ref<HTMLElement>;
}

/** The star card on the HUD's desktop material. It never holds keyboard focus,
 *  so the sidebar link is the keyboard path to the same page. */
export function StarCard({ ask, theme, notice = null, opening = false, onStar, onClose, onNever, ref }: StarCardProps) {
  const { title, body } = COPY[ask];
  return (
    <section
      ref={ref}
      role="status"
      data-star-card={ask}
      className="relative w-[360px] rounded-[22px] border p-5 text-left select-none"
      style={{
        ...(theme === "dark" ? HUD_DARK_DESKTOP_PALETTE : HUD_LIGHT_DESKTOP_PALETTE),
        background: "var(--surface-overlay)",
        borderColor: "var(--hud-desktop-border)",
        boxShadow: "var(--hud-card-elevation)",
      } as CSSProperties}
    >
      <button
        type="button"
        onClick={onClose}
        aria-label="Close"
        className="absolute top-4 right-3.5 grid size-7 place-items-center rounded-full text-steel hover:bg-[var(--surface-hover)] hover:text-slate transition-colors duration-200 cursor-pointer"
      >
        <svg width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
          <path d="M1.5 1.5l7 7M8.5 1.5l-7 7" />
        </svg>
      </button>
      <h2 className="m-0 pr-[26px] text-[15px] font-semibold leading-5 text-slate [text-wrap:balance]">
        {title}
      </h2>
      <p className="m-0 mt-2 text-[13px] leading-[1.5] text-steel">{body}</p>
      <PrimaryButton
        fullWidth
        disabled={opening}
        aria-label="Star on GitHub, opens in your browser"
        className="mt-[18px] h-[38px] text-[13px] inline-flex items-center justify-center gap-2"
        onClick={onStar}
      >
        <StarGlyph size={13} />
        <span>Star on GitHub</span>
      </PrimaryButton>
      {notice && (
        <p role="alert" className="m-0 mt-2.5 text-[12px] leading-[1.45] text-rose-text">
          {STAR_FAILURE_COPY[notice]}
        </p>
      )}
      {ask === "later" && (
        <div className="mt-3.5 flex justify-center">
          <button
            type="button"
            onClick={onNever}
            className="-mb-1 py-1 text-[12px] font-medium text-steel hover:text-slate hover:underline transition-colors cursor-pointer"
          >
            Don't ask again
          </button>
        </div>
      )}
    </section>
  );
}
