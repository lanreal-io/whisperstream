import { useEffect, useRef } from "react";
import { motion, useReducedMotion } from "framer-motion";
import type { SpotlightOffer } from "../lib/spotlightOffers";

/* ---------------------------------------------------------------------------
   FeatureSpotlight — the reusable feature-spotlight / upgrade-offer overlay.

   A family-A frost-glass dialog (shell tokens lifted verbatim from
   LocalNudgeDialog / EnableLocalConfirmDialog per the "no shared base dialog
   component" decision) with a hero band + breathing frost bloom, an
   announcement eyebrow, a display headline, and one primary CTA with an optional
   "Maybe later". It renders whatever `offer` it is handed and owns no app state.

   An offer with a `secondaryCta` uses the wider two-choice layout: "Maybe
   later" becomes a quiet text button on the left, and the secondary glass pill
   sits beside the primary. `paragraphs` render one paragraph per idea, with an
   emphasized lead, and `link` ends the last paragraph.
--------------------------------------------------------------------------- */

const dialogShellStyle = {
  background: "var(--surface-modal)",
  backdropFilter: "blur(24px)",
  WebkitBackdropFilter: "blur(24px)",
  border: "1px solid var(--border-emphasis)",
  boxShadow: "var(--shadow-glass)",
};

const backdropStyle = {
  background: "var(--backdrop-strong)",
  backdropFilter: "blur(40px)",
  WebkitBackdropFilter: "blur(40px)",
};

const glassPillStyle = {
  background: "var(--surface-modal)",
  border: "1px solid var(--border-hairline-steel)",
  boxShadow: "inset 0 1px 0 rgb(255 255 255 / calc(0.9 * var(--rim-scale)))",
};

const gradientPillStyle = {
  background: "var(--accent-fill)",
  boxShadow: "var(--shadow-pearl)",
};

function accentColor(accent: SpotlightOffer["accent"]): string {
  return accent === "gold" ? "var(--color-gold-deep)" : "var(--color-frost-deep)";
}

/** Breathing bloom behind the hero in the offer's accent. Static under reduced
 *  motion. */
function FeatureBloom({ reduce, accent }: { reduce: boolean; accent: SpotlightOffer["accent"] }) {
  return (
    <motion.div
      aria-hidden="true"
      className="absolute inset-x-[-10%] top-[-20%] h-[200%] pointer-events-none"
      style={{
        background:
          accent === "gold"
            ? "radial-gradient(60% 70% at 50% 40%, color-mix(in srgb, var(--color-gold) 26%, transparent), transparent 72%)"
            : "radial-gradient(60% 70% at 50% 40%, color-mix(in srgb, var(--color-frost) 42%, transparent), transparent 72%)",
        filter: "blur(4px)",
      }}
      initial={false}
      animate={reduce ? { opacity: 0.7 } : { opacity: [0.62, 1, 0.62], scale: [0.97, 1.03, 0.97] }}
      transition={reduce ? undefined : { duration: 4.2, repeat: Infinity, ease: "easeInOut" }}
    />
  );
}

export interface FeatureSpotlightProps {
  offer: SpotlightOffer;
  /** Fired when the primary CTA is pressed. */
  onAct: (offer: SpotlightOffer) => void;
  /** Fired when the secondary CTA is pressed. */
  onActSecondary?: (offer: SpotlightOffer) => void;
  /** Fired when the inline link is pressed. The offer stays open. */
  onOpenLink?: (url: string) => void;
  /** Fired on "Maybe later", backdrop click, or Esc. */
  onDismiss: (offer: SpotlightOffer) => void;
}

export function FeatureSpotlight({ offer, onAct, onActSecondary, onOpenLink, onDismiss }: FeatureSpotlightProps) {
  const laterRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const reduce = useReducedMotion() ?? false;
  const required = offer.required === true;
  const twoChoice = offer.secondaryCta !== undefined;
  const ctaRef = useRef<HTMLButtonElement>(null);

  // Esc dismisses; Enter is intentionally NOT bound (read-first, like the other
  // family-A dialogs).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        // A required offer has no dismissal.
        if (!required) onDismiss(offer);
      } else if (e.key === "Tab") {
        const buttons = dialogRef.current?.querySelectorAll<HTMLElement>("button:not(:disabled), a[href]");
        if (!buttons?.length) return;
        const first = buttons[0];
        const last = buttons[buttons.length - 1];
        if (e.shiftKey && (document.activeElement === first || !dialogRef.current?.contains(document.activeElement))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !dialogRef.current?.contains(document.activeElement))) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [offer, onDismiss, required]);

  // Mount-focus on the safe "Maybe later" button; a required offer has only
  // its CTA.
  useEffect(() => {
    if (required) ctaRef.current?.focus();
    else laterRef.current?.focus();
  }, [required]);

  // Capture before mount focus and return to the invoking surface on dismissal.
  const previousFocus = useRef<HTMLElement | null>(document.activeElement instanceof HTMLElement ? document.activeElement : null);
  useEffect(() => () => {
    if (previousFocus.current?.isConnected) previousFocus.current.focus();
  }, []);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.4 }}
        className="absolute inset-0"
        style={backdropStyle}
        onClick={() => !required && onDismiss(offer)}
      />

      <motion.div
        ref={dialogRef}
        initial={reduce ? { opacity: 0 } : { scale: 0.92, opacity: 0, y: 12 }}
        animate={reduce ? { opacity: 1 } : { scale: 1, opacity: 1, y: 0 }}
        transition={{ type: "spring", stiffness: 400, damping: 30, delay: 0.08 }}
        className={`relative ${twoChoice ? "w-[500px]" : "w-[460px]"} max-w-[calc(100vw-40px)] overflow-hidden rounded-[var(--radius-card)]`}
        style={dialogShellStyle}
        role="dialog"
        aria-modal="true"
        aria-labelledby="spotlight-heading"
        aria-describedby="spotlight-body"
      >
          <>
            {/* Hero band */}
            <div className="relative flex h-[150px] items-center justify-center overflow-hidden rounded-t-[var(--radius-card)]">
              <div
                aria-hidden="true"
                className="absolute inset-0"
                style={{
                  background:
                    "radial-gradient(120% 120% at 50% 12%, color-mix(in srgb, var(--color-frost-light) 45%, transparent), transparent 70%)",
                }}
              />
              <FeatureBloom reduce={reduce} accent={offer.accent} />
              <div className="relative z-10">{offer.hero}</div>
              <div
                aria-hidden="true"
                className="absolute inset-x-0 bottom-0 h-px"
                style={{
                  background:
                    "linear-gradient(90deg, transparent, var(--border-emphasis) 20%, var(--border-emphasis) 80%, transparent)",
                }}
              />
            </div>

            {/* Content */}
            <div className="px-7 pb-7 pt-6">
              <span
                className="mb-2 inline-block font-display text-[10px] font-semibold uppercase tracking-[0.12em]"
                style={{ color: accentColor(offer.accent) }}
              >
                {offer.eyebrow}
              </span>
              <h2
                id="spotlight-heading"
                className="mb-2 font-display text-[23px] font-light leading-tight text-slate"
                style={{ textWrap: "balance" } as React.CSSProperties}
              >
                {offer.headline}
              </h2>
              {offer.paragraphs ? (
                <div id="spotlight-body" className={offer.note ? "mb-2" : "mb-6"}>
                  {offer.paragraphs.map((paragraph, index) => {
                    const last = index === offer.paragraphs!.length - 1;
                    return (
                      <p
                        key={index}
                        className={`${last ? "" : "mb-2.5"} max-w-[52ch] text-[13.5px] leading-relaxed text-steel`}
                      >
                        {paragraph.lead && (
                          <span className="font-medium text-slate">{paragraph.lead} </span>
                        )}
                        {paragraph.text}
                        {last && offer.link && (
                          <>
                            {" "}
                            <a
                              href={offer.link.url}
                              onClick={(event) => {
                                event.preventDefault();
                                onOpenLink?.(offer.link!.url);
                              }}
                              className="cursor-pointer whitespace-nowrap font-medium text-frost-deep underline decoration-1 underline-offset-2 transition-colors hover:decoration-current in-data-[theme=dark]:text-frost"
                              style={{ textDecorationColor: "color-mix(in srgb, currentColor 35%, transparent)" }}
                            >
                              {offer.link.label}
                            </a>
                          </>
                        )}
                      </p>
                    );
                  })}
                </div>
              ) : (
                <p id="spotlight-body" className={`${offer.note ? "mb-2" : "mb-6"} max-w-[40ch] text-[13.5px] leading-relaxed text-steel`}>{offer.body}</p>
              )}
              {offer.note && (
                <p className="mb-6 text-[12px] leading-relaxed text-steel">{offer.note}</p>
              )}

              {/* primary pill LAST in DOM -> right side; row right-aligned (app convention) */}
              <div className="flex items-center justify-end gap-2.5">
                {!required && twoChoice && (
                  <button
                    ref={laterRef}
                    onClick={() => onDismiss(offer)}
                    className="mr-auto cursor-pointer rounded-lg px-1 py-2 text-[13px] font-medium text-steel transition-colors duration-200 hover:text-slate"
                  >
                    Maybe later
                  </button>
                )}
                {!required && !twoChoice && (
                  <button
                    ref={laterRef}
                    onClick={() => onDismiss(offer)}
                    className="cursor-pointer rounded-full px-5 py-2 text-[13px] font-medium text-slate transition-all duration-200"
                    style={glassPillStyle}
                  >
                    Maybe later
                  </button>
                )}
                {offer.secondaryCta && (
                  <button
                    onClick={() => onActSecondary?.(offer)}
                    className="cursor-pointer whitespace-nowrap rounded-full px-5 py-2 text-[13px] font-medium text-slate transition-all duration-200"
                    style={glassPillStyle}
                  >
                    {offer.secondaryCta.label}
                  </button>
                )}
                <button
                  ref={ctaRef}
                  onClick={() => onAct(offer)}
                  className="cursor-pointer whitespace-nowrap rounded-full px-5 py-2 text-[13px] font-medium text-white transition-all duration-200"
                  style={gradientPillStyle}
                >
                  {offer.cta.label}
                </button>
              </div>
            </div>
          </>
      </motion.div>
    </div>
  );
}
