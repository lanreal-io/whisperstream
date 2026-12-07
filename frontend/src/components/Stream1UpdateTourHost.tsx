import { useEffect, useState } from "react";
import { useSpotlightPopupGate } from "../lib/useSpotlightPopupGate";
import type { AppConfig } from "../lib/api/config";
import { getLockdownStatus } from "../lib/api/lockdown";
import {
  STREAM_1_BENCHMARK_URL,
  STREAM_1_TOUR_ID,
  STREAM_1_TOUR_LABEL,
  stream1TourSteps,
} from "../lib/whatsNew";
import { WhatsNewTour } from "./WhatsNewTour";

/* ---------------------------------------------------------------------------
   Stream1UpdateTourHost: the one-time Stream-1 update carousel (meetings, then
   Stream-1). The caller computes `gatesClear` with stream1TourGate, which also
   requires the backend to list Stream-1 as available. The Stream-1 slide has
   "Try now" and "Not now". Both resolve the ID; "Not now" just closes, and
   "Try now" hands off to Enhancement, whose speed check runs before anything
   switches. Quitting mid-tour leaves it unresolved. When the meetings slide showed, the separate Meetings spotlight
   offer is resolved too so the same pitch never appears twice.

   Dev preview: `?forceSpotlight=whats-new-stream-1` shows the tour regardless
   of gates and availability, and never persists.
--------------------------------------------------------------------------- */

const MEETINGS_OFFER_ID = "meeting-notes";

function forcedTour(): boolean {
  if (!import.meta.env.DEV || typeof window === "undefined") return false;
  return new URLSearchParams(window.location.search).get("forceSpotlight") === STREAM_1_TOUR_ID;
}

/** Opens a website in the system browser after a fresh Lockdown check, like
 *  About. Unknown or incomplete policy blocks. */
async function openWebsite(url: string): Promise<void> {
  try {
    const status = await getLockdownStatus();
    if (status.enabled !== false || status.managed !== false) return;
    const { open } = await import("@tauri-apps/plugin-shell");
    await open(url);
  } catch {
    // Blocked or unavailable: the carousel stays open and nothing else happens.
  }
}

export interface Stream1UpdateTourHostProps {
  config: AppConfig;
  gatesClear: boolean;
  lockdownEnabled: boolean;
  meetingsAvailable: boolean;
  platform?: "mac" | "windows";
  /** Persist resolved IDs in one config write (two back-to-back writes of the
   *  same list would drop one). */
  onResolveOffers: (offerIds: string[]) => void;
  /** "Try now": the app switches to Enhancement and starts the device check. */
  onTryStream1: () => void;
  onShow?: () => void;
  /** Test seam for "See benchmark". */
  openExternal?: (url: string) => void | Promise<void>;
}

export function Stream1UpdateTourHost({
  config,
  gatesClear,
  lockdownEnabled,
  meetingsAvailable,
  platform,
  onResolveOffers,
  onTryStream1,
  onShow,
  openExternal = openWebsite,
}: Stream1UpdateTourHostProps) {
  const [forced] = useState(forcedTour);
  const [done, setDone] = useState(false);
  const eligible = !done && !(config.dismissed_offer_ids ?? []).includes(STREAM_1_TOUR_ID);
  const popupsClear = useSpotlightPopupGate(!forced && gatesClear && eligible);
  const visible = forced ? !done : eligible && gatesClear && popupsClear;
  // Freeze the slide list when the tour opens so a late Meetings status change
  // cannot reshuffle it mid-tour.
  const [steps, setSteps] = useState(() => stream1TourSteps(meetingsAvailable));
  useEffect(() => {
    if (!visible) setSteps(stream1TourSteps(meetingsAvailable));
  }, [visible, meetingsAvailable]);

  useEffect(() => {
    if (visible && !forced) onShow?.();
  }, [visible, forced, onShow]);

  if (!visible) return null;

  const resolve = () => {
    if (!forced) {
      onResolveOffers(
        steps.some((s) => s.hero === "meetings") ? [STREAM_1_TOUR_ID, MEETINGS_OFFER_ID] : [STREAM_1_TOUR_ID],
      );
    }
    setDone(true);
  };

  return (
    <WhatsNewTour
      label={STREAM_1_TOUR_LABEL}
      steps={steps}
      platform={platform}
      finalActions={{
        primaryLabel: "Try now",
        secondary: { label: "Not now", onClick: resolve },
        onPrimary: () => {
          resolve();
          onTryStream1();
        },
        bodyLink: lockdownEnabled
          ? undefined
          : {
              label: "See benchmark",
              ariaLabel: "See benchmark (opens website)",
              onClick: () => void openExternal(STREAM_1_BENCHMARK_URL),
            },
      }}
    />
  );
}
