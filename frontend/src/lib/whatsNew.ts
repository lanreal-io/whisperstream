/* What's new in Whisperstream 2.0: the one-time, non-skippable three-step tour.
   Copy is locked in (Owner revision). The
   ID is persisted in config.dismissed_offer_ids alongside spotlight offers. */

import type { AppConfig } from "./api/config";
import {
  COHERE2_FROM_PARAKEET_OFFER_ID,
  COHERE2_FROM_T1_OFFER_ID,
  OFFERS,
  offerForPlatform,
  pickOffer,
  type SpotlightOffer,
} from "./spotlightOffers";

export const WHATS_NEW_ID = "whats-new-2-0";

export const WHATS_NEW_LABEL = "What's new in Whisperstream 2.0";

export type WhatsNewHero = "cohere" | "boost" | "stream1" | "meetings" | "chatgpt";

export interface WhatsNewStep {
  /** Feature name for the polite step announcement. */
  feature: string;
  /** Sentence case; uppercased by CSS. */
  eyebrow: string;
  headline: string;
  body: string;
  /** Platform wording for the body; falls back to `body`. */
  bodyFor?: (platform: "mac" | "windows" | undefined) => string;
  /** Paragraphs with an optional emphasized lead, shown instead of `body`
   *  (the Cohere step reuses its spotlight offer's paragraphs). */
  paragraphs?: readonly { lead?: string; text: string }[];
  paragraphsFor?: (platform: "mac" | "windows" | undefined) => readonly { lead?: string; text: string }[] | undefined;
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

/* ---------------------------------------------------------------------------
   What's new in 2.2: ChatGPT sign-in, then the Cohere Transcribe 2 offer as
   the final step. Same shell. The ChatGPT step goes to everyone except under
   Lockdown (it is a cloud feature). The Cohere step is the existing spotlight
   offer for this user, unchanged, so only users that offer targets see it;
   resolving the tour also resolves that offer. No steps means no tour.
--------------------------------------------------------------------------- */

export const WHATS_NEW_2_2_ID = "whats-new-2-2";

export const WHATS_NEW_2_2_LABEL = "What's new in Whisperstream 2.2";

const COHERE2_OFFER_IDS: readonly string[] = [COHERE2_FROM_T1_OFFER_ID, COHERE2_FROM_PARAKEET_OFFER_ID];

export const CHATGPT_STEP: WhatsNewStep = {
  feature: "Sign in with ChatGPT",
  eyebrow: "New in Enhancement",
  headline: "Sign in with ChatGPT",
  body: "You can now use your ChatGPT plan to clean up dictation and draft meeting notes. No API key needed. It's especially useful if this PC isn't powerful enough to run a local cleanup model.",
  paragraphsFor: (platform) => [
    { text: "You can now use your ChatGPT plan to clean up dictation and draft meeting notes. No API key needed." },
    {
      text: `It's especially useful if this ${platform === "mac" ? "Mac" : "PC"} isn't powerful enough to run a local cleanup model.`,
    },
  ],
  hint: "Open Enhancement, choose OpenAI, then select Continue with ChatGPT.",
  hero: "chatgpt",
};

export interface WhatsNew22Input {
  config: AppConfig;
  lockdown: boolean;
  platform?: "mac" | "windows";
}

export interface WhatsNew22Tour {
  steps: WhatsNewStep[];
  /** The Cohere offer shown as the final step, platform wording resolved. */
  cohereOffer: SpotlightOffer | null;
}

/** The Cohere 2 offer this user would get as a spotlight, if any. Reuses the
 *  offer registry's own targeting, Lockdown opt-in and dismissal check. */
function cohereOfferFor({ config, lockdown, platform }: WhatsNew22Input): SpotlightOffer | null {
  const offer = pickOffer(
    OFFERS.filter((o) => COHERE2_OFFER_IDS.includes(o.id)),
    { config, hardware: { capable: true }, lockdown, platform },
    config.dismissed_offer_ids ?? [],
  );
  return offer ? offerForPlatform(offer, platform) : null;
}

export function whatsNew22Tour(input: WhatsNew22Input): WhatsNew22Tour {
  const steps: WhatsNewStep[] = [];
  if (!input.lockdown) steps.push(CHATGPT_STEP);
  const cohereOffer = cohereOfferFor(input);
  if (cohereOffer) {
    steps.push({
      feature: "Cohere Transcribe 2",
      eyebrow: cohereOffer.eyebrow,
      headline: cohereOffer.headline,
      body: cohereOffer.body,
      paragraphs: cohereOffer.paragraphs,
      hero: "cohere",
    });
  }
  return { steps, cohereOffer };
}

export interface WhatsNew22GateInput {
  overlaysClear: boolean;
  dismissedOfferIds: readonly string[];
  /** The 2.0 or Stream-1 tour appeared in this app session. The 2.2 tour's
   *  own appearance must not count, or it would close itself as it opens. */
  earlierTourShownThisSession: boolean;
  /** The backend lists Stream-1 as available. Undefined while unknown. */
  stream1Available: boolean | undefined;
  /** The tour would have at least one step. */
  hasSteps: boolean;
}

/** The 2.2 tour follows the earlier tours: the 2.0 tour resolved, the
 *  Stream-1 tour no longer due, and neither shown this launch. */
export function whatsNew22TourGate({
  overlaysClear,
  dismissedOfferIds,
  earlierTourShownThisSession,
  stream1Available,
  hasSteps,
}: WhatsNew22GateInput): boolean {
  return (
    overlaysClear &&
    hasSteps &&
    dismissedOfferIds.includes(WHATS_NEW_ID) &&
    !stream1TourHoldsSpotlight(dismissedOfferIds, stream1Available) &&
    !dismissedOfferIds.includes(WHATS_NEW_2_2_ID) &&
    !earlierTourShownThisSession
  );
}

/** Spotlight offers wait while the 2.2 tour is still due. */
export function whatsNew22HoldsSpotlight(dismissedOfferIds: readonly string[], hasSteps: boolean): boolean {
  return hasSteps && !dismissedOfferIds.includes(WHATS_NEW_2_2_ID);
}
