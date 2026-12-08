import { useEffect, useRef, useState } from "react";
import { useSpotlightPopupGate } from "../lib/useSpotlightPopupGate";
import type { AppConfig } from "../lib/api/config";
import { FeatureSpotlight } from "./FeatureSpotlight";
import { OFFERS, offerForPlatform, pickOffer } from "../lib/spotlightOffers";
import type { SpotlightCta, SpotlightNav, SpotlightOffer } from "../lib/spotlightOffers";

/* ---------------------------------------------------------------------------
   FeatureSpotlightHost — owns launch selection and dismissal persistence for
   the reusable upgrade-offer overlay. Mounts inside ReadyApp (post-EULA), at
   lowest priority: it only auto-shows once `gatesClear` is true (setup
   complete, and the launch-time update/error/EULA popups have had their
   moment). Lockdown is decided per offer by `pickOffer`.

   Dev preview: `?forceSpotlight=<offerId>` shows any offer (including devOnly
   ones) regardless of gates, and never persists a dismissal.
--------------------------------------------------------------------------- */

function forcedOfferId(): string | null {
  if (!import.meta.env.DEV || typeof window === "undefined") return null;
  return new URLSearchParams(window.location.search).get("forceSpotlight");
}

export interface FeatureSpotlightHostProps {
  config: AppConfig;
  lockdownEnabled: boolean;
  /** Cheap, model-agnostic "could this machine plausibly run a heavier model?"
   *  signal. Only gates the (devOnly) Cohere offer today. */
  hardwareCapable: boolean;
  nav: SpotlightNav;
  /** Persist that an offer is resolved (dismissed or acted on) so it never
   *  re-nags. No-op for the dev-forced preview. */
  onResolveOffer: (offerId: string) => void;
  /** True once setup is complete and higher-priority launch popups have had
   *  their chance. The host defers until then. */
  gatesClear: boolean;
  /** Standard history needs a recovery key (required one-time offer). */
  historyRecoveryNeedsSetup?: boolean;
  platform?: "mac" | "windows";
  /** Meeting capture is available (gates the Meetings offer). */
  meetingsAvailable?: boolean;
  /** The user has a meeting already (undefined while unknown). */
  hasMeetings?: boolean;
}

export function FeatureSpotlightHost({
  config,
  lockdownEnabled,
  hardwareCapable,
  nav,
  onResolveOffer,
  gatesClear,
  historyRecoveryNeedsSetup = false,
  platform,
  meetingsAvailable = false,
  hasMeetings,
}: FeatureSpotlightHostProps) {
  const ctx = {
    config,
    hardware: { capable: hardwareCapable },
    lockdown: lockdownEnabled,
    historyRecoveryNeedsSetup,
    platform,
    meetingsAvailable,
    hasMeetings,
  };
  const [offer, setOffer] = useState<SpotlightOffer | null>(null);
  const forcedRef = useRef(false);
  const selectedRef = useRef(false);
  const forced = forcedOfferId();
  const eligible = offer !== null || (!selectedRef.current && pickOffer(
    OFFERS, ctx, config.dismissed_offer_ids ?? [], { includeDevOnly: false },
  ) !== null);
  const popupsClear = useSpotlightPopupGate(!forced && gatesClear && eligible);

  // Dev force-hook: show the requested offer immediately, once, ignoring gates.
  useEffect(() => {
    if (!forced || forcedRef.current) return;
    forcedRef.current = true;
    const match = OFFERS.find((o) => o.id === forced);
    if (match) setOffer(match);
  }, [forced]);

  // Production launch selection: pick the first eligible, undismissed offer once
  // the gates are clear. Runs at most once per session.
  useEffect(() => {
    if (forced || selectedRef.current || !gatesClear || !popupsClear) return;
    const picked = pickOffer(
      OFFERS,
      ctx,
      config.dismissed_offer_ids ?? [],
      { includeDevOnly: false },
    );
    if (picked) {
      selectedRef.current = true;
      setOffer(picked);
      // A required offer shows once: record it now, since it has no dismissal
      // and quitting must not bring it back. The Transcripts gate remains.
      if (picked.required) onResolveOffer(picked.id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [forced, gatesClear, popupsClear, config, hardwareCapable, lockdownEnabled, historyRecoveryNeedsSetup, platform, meetingsAvailable, hasMeetings]);

  if (!offer) return null;

  const isForced = forced != null;
  // Pause for dictation and higher-priority surfaces without resolving the offer.
  if (!isForced && (!gatesClear || !popupsClear)) return null;
  const displayOffer = offerForPlatform(offer, platform);
  const resolve = () => {
    if (!isForced) onResolveOffer(offer.id);
  };
  const close = () => {
    setOffer(null);
  };

  // Either choice runs its action, then resolves and closes the offer.
  const runCta = (cta: SpotlightCta) => {
    if (cta.kind === "deep-link") cta.run(nav);
    else if (typeof window !== "undefined") window.open(cta.url, "_blank", "noopener");
    resolve();
    close();
  };
  const handleAct = (o: SpotlightOffer) => runCta(o.cta);
  const handleActSecondary = (o: SpotlightOffer) => {
    if (o.secondaryCta) runCta(o.secondaryCta);
  };

  const handleDismiss = () => {
    resolve();
    close();
  };

  // Reading the announcement leaves the offer open so the user can still pick.
  const handleOpenLink = (url: string) => {
    if (nav.openExternal) nav.openExternal(url);
    else if (typeof window !== "undefined") window.open(url, "_blank", "noopener");
  };

  return (
    <FeatureSpotlight
      offer={displayOffer}
      onAct={handleAct}
      onActSecondary={handleActSecondary}
      onOpenLink={handleOpenLink}
      onDismiss={handleDismiss}
    />
  );
}
