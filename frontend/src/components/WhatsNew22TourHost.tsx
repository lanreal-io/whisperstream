import { useEffect, useState } from "react";
import { useSpotlightPopupGate } from "../lib/useSpotlightPopupGate";
import type { AppConfig } from "../lib/api/config";
import type { SpotlightCta, SpotlightNav } from "../lib/spotlightOffers";
import { WHATS_NEW_2_2_ID, WHATS_NEW_2_2_LABEL, whatsNew22Tour } from "../lib/whatsNew";
import type { WhatsNew22Tour } from "../lib/whatsNew";
import { WhatsNewTour } from "./WhatsNewTour";
import type { WhatsNewTourFinalActions } from "./WhatsNewTour";

/* ---------------------------------------------------------------------------
   WhatsNew22TourHost: the one-time "What's new in Whisperstream 2.2" tour.
   Step 1 is ChatGPT sign-in (skipped under Lockdown); the last step is this
   user's Cohere Transcribe 2 spotlight offer, when one targets them, with
   its own two choices, "Maybe later" and announcement link. The caller
   computes `gatesClear` with whatsNew22TourGate.

   Every final action resolves the tour ID, and the Cohere offer ID when that
   step showed, in one config write. Quitting mid-tour leaves both unresolved.
   Without a Cohere step the ChatGPT step ends the tour with "Not now" and
   "Open Enhancement".

   Dev preview: `?forceSpotlight=whats-new-2-2` shows the tour regardless of
   gates (with this user's steps) and never persists.
--------------------------------------------------------------------------- */

function forcedTour(): boolean {
  if (!import.meta.env.DEV || typeof window === "undefined") return false;
  return new URLSearchParams(window.location.search).get("forceSpotlight") === WHATS_NEW_2_2_ID;
}

export interface WhatsNew22TourHostProps {
  config: AppConfig;
  gatesClear: boolean;
  lockdownEnabled: boolean;
  platform?: "mac" | "windows";
  /** Runs the Cohere choices (speech-model switch) and the announcement link. */
  nav: SpotlightNav;
  /** Persist resolved IDs in one config write. */
  onResolveOffers: (offerIds: string[]) => void;
  /** "Open Enhancement" on a ChatGPT-only tour. */
  onOpenEnhancement: () => void;
  onShow?: () => void;
  /** 1-based starting step, for QA states. */
  initialStep?: number;
}

export function WhatsNew22TourHost({
  config,
  gatesClear,
  lockdownEnabled,
  platform,
  nav,
  onResolveOffers,
  onOpenEnhancement,
  onShow,
  initialStep,
}: WhatsNew22TourHostProps) {
  const [forced] = useState(forcedTour);
  const [done, setDone] = useState(false);
  const live = whatsNew22Tour({ config, lockdown: lockdownEnabled, platform });
  const eligible = !done && live.steps.length > 0 && !(config.dismissed_offer_ids ?? []).includes(WHATS_NEW_2_2_ID);
  const popupsClear = useSpotlightPopupGate(!forced && gatesClear && eligible);
  const visible = forced ? !done && live.steps.length > 0 : eligible && gatesClear && popupsClear;
  // Freeze the steps when the tour opens: resolving or switching models
  // mid-tour must not reshuffle them.
  const [tour, setTour] = useState<WhatsNew22Tour>(live);
  useEffect(() => {
    if (!visible) setTour(live);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, config, lockdownEnabled, platform]);

  useEffect(() => {
    if (visible && !forced) onShow?.();
  }, [visible, forced, onShow]);

  if (!visible || tour.steps.length === 0) return null;

  const offer = tour.cohereOffer;
  const resolve = () => {
    if (!forced) onResolveOffers(offer ? [WHATS_NEW_2_2_ID, offer.id] : [WHATS_NEW_2_2_ID]);
    setDone(true);
  };
  const runCta = (cta: SpotlightCta) => {
    resolve();
    if (cta.kind === "deep-link") cta.run(nav);
    else nav.openExternal?.(cta.url);
  };

  const finalActions: WhatsNewTourFinalActions = offer
    ? {
        primaryLabel: offer.cta.label,
        onPrimary: () => runCta(offer.cta),
        secondary: offer.secondaryCta
          ? { label: offer.secondaryCta.label, onClick: () => runCta(offer.secondaryCta!) }
          : undefined,
        dismiss: { label: "Maybe later", onClick: resolve },
        // Reading the announcement keeps the tour open so the user can still pick.
        bodyLink: offer.link
          ? {
              label: offer.link.label,
              ariaLabel: `${offer.link.label} (opens website)`,
              onClick: () => nav.openExternal?.(offer.link!.url),
            }
          : undefined,
      }
    : {
        primaryLabel: "Open Enhancement",
        onPrimary: () => {
          resolve();
          onOpenEnhancement();
        },
        secondary: { label: "Not now", onClick: resolve },
      };

  return (
    <WhatsNewTour
      label={WHATS_NEW_2_2_LABEL}
      steps={tour.steps}
      platform={platform}
      wide={offer !== null}
      initialStep={initialStep}
      finalActions={finalActions}
    />
  );
}
