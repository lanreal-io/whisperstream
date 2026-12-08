/* What's new in Whisperstream 2.0: the one-time, non-skippable three-step tour.
   Copy is locked in (Owner revision). The
   ID is persisted in config.dismissed_offer_ids alongside spotlight offers. */

export const WHATS_NEW_ID = "whats-new-2-0";

export const WHATS_NEW_LABEL = "What's new in Whisperstream 2.0";

export type WhatsNewHero = "cohere" | "boost" | "stream1" | "meetings";

export interface WhatsNewStep {
  /** Feature name for the polite step announcement. */
  feature: string;
  /** Sentence case; uppercased by CSS. */
  eyebrow: string;
  headline: string;
  body: string;
  /** Platform wording for the body; falls back to `body`. */
  bodyFor?: (platform: "mac" | "windows" | undefined) => string;
  /** The single bullet hint line under the body. Optional for later tours. */
  hint?: string;
  hero: WhatsNewHero;
}

export const WHATS_NEW_STEPS: readonly WhatsNewStep[] = [
  {
    feature: "Cohere Transcribe 2",
    eyebrow: "New speech model",
    headline: "Try Cohere Transcribe 2",
    body: "Cohere's most accurate speech model. Choose it when accuracy matters more than speed.",
    hint: "Change your Voice Recognition Model on Home.",
    hero: "cohere",
  },
  {
    feature: "Dictionary Boost",
    eyebrow: "New in Dictionary",
    headline: "Boost names and terms",
    body: "Add names and specific terms to help Whisperstream spell them right.",
    hint: "Requires AI enhancement.",
    hero: "boost",
  },
  {
    feature: "Stream-1 Mini",
    eyebrow: "Made by Whisperstream",
    headline: "Meet Stream-1 Mini",
    body: "On-device cleanup and formatting. Its light 0.6B model runs on more computers.",
    hint: "Select the Local provider in Enhancement.",
    hero: "stream1",
  },
];

export interface LaunchOverlayGateInput {
  /** Setup complete, connected, launch beat elapsed, not dictating, no other dialog. */
  overlaysClear: boolean;
  dismissedOfferIds: readonly string[];
  /** True once the tour has appeared in this app session. */
  tourShownThisSession: boolean;
}

/** Launch ordering for the tour and the spotlight offers. The tour is
 *  informational and sends nothing, so Lockdown does not suppress it. Spotlight
 *  offers wait for the tour ID to be resolved and defer to the next launch when
 *  the tour showed this session. Lockdown is decided per offer in `pickOffer`:
 *  only offers marked `allowInLockdown` show under it. */
export function launchOverlayGates({
  overlaysClear,
  dismissedOfferIds,
  tourShownThisSession,
}: LaunchOverlayGateInput): { tour: boolean; spotlight: boolean } {
  const tourResolved = dismissedOfferIds.includes(WHATS_NEW_ID);
  return {
    tour: overlaysClear,
    spotlight: overlaysClear && tourResolved && !tourShownThisSession,
  };
}

/* ---------------------------------------------------------------------------
   Stream-1 update tour: the next release's two-slide carousel (meetings, then
   Stream-1). Same shell as the 2.0 tour. It waits for the 2.0 tour to resolve,
   never shares a launch with it, and shows only once the backend lists Stream-1
   as available.
--------------------------------------------------------------------------- */

export const STREAM_1_TOUR_ID = "whats-new-stream-1";

export const STREAM_1_TOUR_LABEL = "What's new in Whisperstream";

/** The Stream-1 evaluation claim (slide body). Wording is still being
 *  settled: edit it here. Source: local-finetune evaluation (2,349 development
 *  cases, Critical plus Hard errors about 200 vs 333, 38 to 43% fewer). Never
 *  claim anything about serious or critical errors. */
export const STREAM_1_CLAIM = "It makes about 40% fewer cleanup mistakes than Stream-1 Mini on our evaluation.";

/** "See benchmark" target: the Stream-1 benchmarks page. */
export const STREAM_1_BENCHMARK_URL = "https://whisperstream.io/stream-1-benchmark";

export const STREAM_1_MEETINGS_STEP: WhatsNewStep = {
  feature: "Meeting notes",
  eyebrow: "New",
  headline: "Record meetings and get notes",
  body: "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this PC.",
  bodyFor: (platform) =>
    platform === "mac"
      ? "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this Mac."
      : "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this PC.",
  hint: "Open Meetings in the sidebar.",
  hero: "meetings",
};

export const STREAM_1_STEP: WhatsNewStep = {
  feature: "Stream-1",
  eyebrow: "Stream-1",
  headline: "A more powerful cleanup model",
  body: STREAM_1_CLAIM,
  hero: "stream1",
};

/** Slides for this launch. The meetings slide needs the Meetings tab. */
export function stream1TourSteps(meetingsAvailable: boolean): WhatsNewStep[] {
  return meetingsAvailable ? [STREAM_1_MEETINGS_STEP, STREAM_1_STEP] : [STREAM_1_STEP];
}

export interface Stream1TourGateInput {
  overlaysClear: boolean;
  dismissedOfferIds: readonly string[];
  /** The 2.0 tour appeared in this app session. The Stream-1 tour's own
   *  appearance must not count, or it would close itself as it opens. */
  whatsNew20ShownThisSession: boolean;
  /** The backend lists Stream-1 as available. Undefined while unknown. */
  stream1Available: boolean | undefined;
}

/** The Stream-1 tour shows after the 2.0 tour resolved, on a later launch, and
 *  only when Stream-1 can actually be offered. Like the 2.0 tour it is
 *  informational, so Lockdown does not suppress it. */
export function stream1TourGate({
  overlaysClear,
  dismissedOfferIds,
  whatsNew20ShownThisSession,
  stream1Available,
}: Stream1TourGateInput): boolean {
  return (
    overlaysClear &&
    stream1Available === true &&
    dismissedOfferIds.includes(WHATS_NEW_ID) &&
    !dismissedOfferIds.includes(STREAM_1_TOUR_ID) &&
    !whatsNew20ShownThisSession
  );
}

/** Spotlight offers wait while the Stream-1 tour may still be due: availability
 *  unknown, or available and unresolved. */
export function stream1TourHoldsSpotlight(
  dismissedOfferIds: readonly string[],
  stream1Available: boolean | undefined,
): boolean {
  if (dismissedOfferIds.includes(STREAM_1_TOUR_ID)) return false;
  return stream1Available !== false;
}
