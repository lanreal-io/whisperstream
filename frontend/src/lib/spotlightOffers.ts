/* ---------------------------------------------------------------------------
   Feature-spotlight / upgrade-offer registry.

   Offers are declarative data. One <FeatureSpotlight> component renders any of
   them; it knows nothing about Gemini or Cohere. Adding an Agent Speak or
   Command Mode offer later is one object here plus one hero component.

   `pickOffer` is the pure launch selector: given the registry, the launch
   context, and the set of already-dismissed ids, it returns the single
   highest-priority eligible offer to show (or null). It excludes `devOnly`
   offers from the production launch pool unless `includeDevOnly` is set (the
   dev force-hook / dialog registry passes true).
--------------------------------------------------------------------------- */
import { createElement } from "react";
import type { ReactNode } from "react";
import type { AppConfig } from "./api/config";
import {
  cohereArtifactForModel,
  isCohereLanguage,
  type ActiveSttArtifact,
} from "./languages";
import { GeminiFlashHero } from "../components/spotlight/heroes/GeminiFlashHero";
import { CohereTranscribeHero } from "../components/spotlight/heroes/CohereTranscribeHero";
import { HistoryRecoveryHero } from "../components/spotlight/heroes/HistoryRecoveryHero";
import { MeetingNotesHero } from "../components/spotlight/heroes/MeetingNotesHero";

/** Cheap, model-agnostic hardware eligibility signal, read at launch. `capable`
 *  answers "could this machine plausibly run a heavier model?" without loading
 *  or benchmarking anything. */
export interface HardwareSignal {
  capable: boolean;
}

/** Everything an offer's targeting predicate may consult at launch. */
export interface SpotlightContext {
  config: AppConfig;
  hardware: HardwareSignal;
  lockdown: boolean;
  /** Standard history is on with no recovery key yet (recovery status). */
  historyRecoveryNeedsSetup?: boolean;
  /** "mac" / "windows" for platform wording. */
  platform?: "mac" | "windows";
  /** The backend reports meeting capture is available (the Meetings tab shows). */
  meetingsAvailable?: boolean;
  /** The user has at least one meeting. Undefined while unknown, which keeps
   *  the Meetings offer hidden until the list has been checked. */
  hasMeetings?: boolean;
}

/** Navigation surface handed to a `deep-link` CTA's `run`. The App supplies the
 *  concrete implementations so the registry stays decoupled from App state. */
export interface SpotlightNav {
  /** Navigate the main window to a settings tab (e.g. "enhancement"). */
  goToTab: (tab: string) => void;
  /** Consent-safe Gemini provider switch + auto-select gemini-3.5-flash +
   *  deep-link to the Enhancement page. */
  switchToGeminiFlash: () => void;
  /** Open the required recovery key setup on the Transcripts tab. */
  openHistoryRecoverySetup?: () => void;
  /** Switch dictation to an exact speech model through the normal
   *  confirm-then-download path. */
  switchSttModel?: (artifact: ActiveSttArtifact) => void;
  /** Open a web page in the system browser. */
  openExternal?: (url: string) => void;
  /** Open Meetings and set only the notes model, through its consent path. */
  switchNotesModel?: (target: { provider: string; model: string }) => void;
}

export type SpotlightCta =
  | { kind: "deep-link"; label: string; run: (nav: SpotlightNav) => void }
  | { kind: "external"; label: string; url: string };

/** One body paragraph. `lead` renders emphasized, usually a model name. */
export interface SpotlightParagraph {
  lead?: string;
  text: string;
}

export interface SpotlightOffer {
  /** Stable id; persisted in AppConfig.dismissed_offer_ids. Case-sensitive. */
  id: string;
  /** Small uppercase announcement pill (e.g. "NEW", "NOW AVAILABLE"). */
  eyebrow: string;
  headline: string;
  body: string;
  /** Platform wording for the headline; falls back to `headline`. */
  headlineFor?: (ctx: Pick<SpotlightContext, "platform">) => string;
  /** Platform wording for the body; falls back to `body`. */
  bodyFor?: (ctx: Pick<SpotlightContext, "platform">) => string;
  /** Rich body: one paragraph each, replacing `body` on screen. `body` stays
   *  the plain-text summary. */
  paragraphs?: SpotlightParagraph[];
  /** Platform paragraphs; falls back to `paragraphs`. */
  paragraphsFor?: (ctx: Pick<SpotlightContext, "platform">) => SpotlightParagraph[];
  /** Inline link at the end of the last paragraph. Opens in the system
   *  browser and does not resolve the offer. */
  link?: { label: string; url: string };
  /** Small print under the body. */
  note?: string;
  /** Non-skippable: no Maybe later, Esc and backdrop do nothing. Recorded as
   *  resolved when shown, so it appears once even if the app quits. */
  required?: boolean;
  /** Hero node for the spotlight's hero band (animated SVG, reduced-motion aware). */
  hero: ReactNode;
  /** Single accent per card. Default "frost"; "gold" reserved for future
   *  Pro/trial-flavored offers. */
  accent: "frost" | "gold";
  cta: SpotlightCta;
  /** Optional second choice, shown as a glass pill left of the primary. */
  secondaryCta?: SpotlightCta;
  /** Offers are hidden under Lockdown unless they opt in. An offer may opt in
   *  only when acting on it sends nothing off the device. */
  allowInLockdown?: boolean;
  /** Predicate over launch config/hardware deciding whether this offer is
   *  relevant to this user right now. */
  targeting: (ctx: SpotlightContext) => boolean;
  /** Lower shows first. */
  priority: number;
  /** When true, excluded from the production launch pool (stubbed / not ready
   *  for real users). Still reachable via the dev force-hook and dialog registry. */
  devOnly?: boolean;
}

export interface PickOfferOptions {
  /** Include devOnly offers (dev force-hook / dialog registry). Default false. */
  includeDevOnly?: boolean;
}

/** Pure launch selector: first eligible, undismissed offer by ascending
 *  priority, or null. Never throws — a targeting predicate that throws is
 *  treated as "not eligible". */
export function pickOffer(
  offers: readonly SpotlightOffer[],
  ctx: SpotlightContext,
  dismissedIds: readonly string[],
  { includeDevOnly = false }: PickOfferOptions = {},
): SpotlightOffer | null {
  const dismissed = new Set(dismissedIds);
  const eligible = offers
    .filter((o) => includeDevOnly || !o.devOnly)
    .filter((o) => !ctx.lockdown || o.allowInLockdown === true)
    .filter((o) => !dismissed.has(o.id))
    .filter((o) => {
      try {
        return o.targeting(ctx);
      } catch {
        return false;
      }
    });
  if (eligible.length === 0) return null;
  return [...eligible].sort((a, b) => a.priority - b.priority)[0];
}

/** Current bundled Gemini lineup — keep in sync with `BUNDLED_MODELS["gemini"]`
 *  in `src/whisperstream/enhancement_models.py`. A user already on one of these
 *  is NOT "on an older Gemini model", so the "switch to 3.5 Flash" offer stays
 *  hidden for them — in particular the new-install default
 *  `gemini-3.5-flash-lite`, which must never self-nag on first launch. 3.7 and
 *  3.8 Flash left the catalog but stay here: 3.5 Flash is no upgrade for them. */
const CURRENT_GEMINI_MODELS = new Set([
  "gemini-3.5-flash-lite",
  "gemini-3.1-flash-lite",
  "gemini-3.7-flash",
  "gemini-3.8-flash",
  "gemini-4-hydrogen",
  "gemini-helium",
  "gemini-3.5-flash",
  "gemini-3.1-pro-preview",
]);

export const COHERE2_ANNOUNCEMENT_URL = "https://cohere.com/blog/transcribe-2";
export const COHERE2_FROM_T1_OFFER_ID = "cohere-transcribe-2-from-t1";
export const COHERE2_FROM_PARAKEET_OFFER_ID = "cohere-transcribe-2-from-parakeet";

/** The two Cohere 2 offers are one announcement in two wordings: resolving
 *  either retires both, so a user who changes models is not asked again. */
function cohere2OfferResolved(config: AppConfig): boolean {
  const dismissed = config.dismissed_offer_ids ?? [];
  return dismissed.includes(COHERE2_FROM_T1_OFFER_ID)
    || dismissed.includes(COHERE2_FROM_PARAKEET_OFFER_ID);
}

/** The offer as shown on `platform`: platform headline, body and paragraphs
 *  resolved, each falling back to the shared wording. */
export function offerForPlatform(
  offer: SpotlightOffer,
  platform: SpotlightContext["platform"],
): SpotlightOffer {
  return {
    ...offer,
    headline: offer.headlineFor?.({ platform }) ?? offer.headline,
    body: offer.bodyFor?.({ platform }) ?? offer.body,
    paragraphs: offer.paragraphsFor?.({ platform }) ?? offer.paragraphs,
  };
}

// Transcribe 2 speed claims are per platform. Windows figures are CPU (ONNX)
// measurements; on Mac Transcribe 2 and Nano run on the Neural Engine through
// FluidAudio, where Parakeet is faster than Nano and Transcribe 1 (CPU) is
// faster than Transcribe 2, so the Mac copy claims only what holds there.
// Windows figures were remeasured for the block-quantized files (2026-12-15).
// Accuracy figures are properties of the models and hold on both.
const COHERE2_FROM_T1_WINDOWS: SpotlightParagraph[] = [
  {
    lead: "Transcribe 2",
    text: "makes about 30% fewer mistakes than your current model, but takes slightly longer.",
  },
  {
    lead: "Cohere Transcribe 2 Nano",
    text: "is about 3 times as fast as your current model and still more accurate.",
  },
];
const COHERE2_FROM_T1_MAC: SpotlightParagraph[] = [
  {
    lead: "Transcribe 2",
    text: "makes about 30% fewer mistakes than your current model.",
  },
  {
    lead: "Cohere Transcribe 2 Nano",
    text: "is about twice as fast as your current model and still more accurate.",
  },
];
const COHERE2_FROM_PARAKEET_WINDOWS: SpotlightParagraph[] = [
  {
    lead: "Cohere Transcribe 2 Nano",
    text: "is our new default, replacing NVIDIA Parakeet, the leading local model for years. It makes about 18% fewer mistakes and runs about 1.5 times as fast.",
  },
  {
    text: "For even higher accuracy, Cohere Transcribe 2 is slower but makes about 30% fewer mistakes than Parakeet.",
  },
];
const COHERE2_FROM_PARAKEET_MAC: SpotlightParagraph[] = [
  {
    lead: "Cohere Transcribe 2 Nano",
    text: "is our new default, replacing NVIDIA Parakeet, the leading local model for years. It makes about 18% fewer mistakes.",
  },
  {
    text: "For even higher accuracy, Cohere Transcribe 2 is slower but makes about 30% fewer mistakes than Parakeet.",
  },
];
const joinParagraphs = (paragraphs: SpotlightParagraph[]) =>
  paragraphs.map((p) => (p.lead ? `${p.lead} ${p.text}` : p.text)).join(" ");

export const NOTES_HELIUM_OFFER_ID = "meeting-notes-helium";

/** The offer registry, priority-ordered. Copy is locked (see copy-review.md). */
export const OFFERS: SpotlightOffer[] = [
  {
    id: "history-recovery-setup",
    eyebrow: "One-time setup",
    headline: "Add a recovery key for your transcripts",
    body: "Your history is saved on this Mac with no backup. A recovery key lets you get it back if this Mac loses its encryption key. It takes a minute.",
    bodyFor: ({ platform }) =>
      platform === "windows"
        ? "Your history is saved on this PC with no backup. A recovery key lets you get it back if this PC loses its encryption key. It takes a minute."
        : "Your history is saved on this Mac with no backup. A recovery key lets you get it back if this Mac loses its encryption key. It takes a minute.",
    note: "Saving continues while you finish this.",
    required: true,
    hero: createElement(HistoryRecoveryHero),
    accent: "gold",
    cta: {
      kind: "deep-link",
      label: "Set up recovery key",
      run: (nav) => nav.openHistoryRecoverySetup?.(),
    },
    // Existing history users without a recovery key. Lockdown owns recovery,
    // so never under Lockdown.
    targeting: ({ lockdown, historyRecoveryNeedsSetup }) =>
      !lockdown && historyRecoveryNeedsSetup === true,
    priority: 0,
  },
  {
    id: "gemini-3-5-flash",
    eyebrow: "NOW AVAILABLE",
    headline: "Gemini 3.5 Flash is here",
    body: "You're on an older Gemini model. 3.5 Flash is faster and more accurate, with nothing else to set up.",
    hero: createElement(GeminiFlashHero),
    accent: "frost",
    cta: {
      kind: "deep-link",
      label: "Switch to 3.5 Flash",
      run: (nav) => nav.switchToGeminiFlash(),
    },
    // Shown only to a user on a RETIRED Gemini model (one not in the current
    // bundled lineup), and never under lockdown (which coerces the effective
    // provider to local + blocks cloud egress). Excluding the whole current
    // lineup — not just gemini-3.5-flash — keeps the new free-tier default
    // (gemini-3.5-flash-lite) from being told it's "on an older model".
    targeting: ({ config, lockdown }) =>
      !lockdown &&
      config.enhancement_provider === "gemini" &&
      !CURRENT_GEMINI_MODELS.has(config.enhancement_gemini_model),
    priority: 10,
  },
  {
    id: NOTES_HELIUM_OFFER_ID,
    eyebrow: "NEW",
    headline: "Gemini 4 Helium",
    body: "Your meeting notes use Gemini 4 Hydrogen. Helium writes more accurate notes at the same price.",
    hero: createElement(MeetingNotesHero),
    accent: "frost",
    cta: {
      kind: "deep-link",
      label: "Switch to Helium",
      run: (nav) => nav.switchNotesModel?.({ provider: "gemini", model: "gemini-helium" }),
    },
    // Only someone who chose Gemini 4 Hydrogen as the notes model. Notes that
    // follow Enhancement are left alone: switching would change that choice.
    targeting: ({ config, lockdown, meetingsAvailable }) =>
      !lockdown &&
      meetingsAvailable === true &&
      config.meeting_notes_mode === "model" &&
      config.meeting_notes_provider === "gemini" &&
      config.meeting_notes_model === "gemini-4-hydrogen",
    priority: 12,
  },
  {
    id: "meeting-notes",
    eyebrow: "NEW",
    headline: "Record meetings and get notes",
    body: "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this PC.",
    bodyFor: ({ platform }) =>
      platform === "mac"
        ? "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this Mac."
        : "Record calls and in-person meetings. Whisperstream labels who said what and drafts notes with decisions and action items. The audio stays on this PC.",
    hero: createElement(MeetingNotesHero),
    accent: "frost",
    cta: {
      kind: "deep-link",
      label: "Open Meetings",
      run: (nav) => nav.goToTab("meetings"),
    },
    // Only where the Meetings tab exists (the backend reports meeting capture
    // available, on Windows or Mac). Never to someone who already has a
    // meeting (or has started one).
    targeting: ({ config, meetingsAvailable, hasMeetings }) =>
      meetingsAvailable === true && hasMeetings === false && !config.meeting_consent_shown,
    priority: 15,
  },
  {
    id: COHERE2_FROM_T1_OFFER_ID,
    eyebrow: "New speech models",
    headline: "Cohere Transcribe 2 is here",
    body: joinParagraphs(COHERE2_FROM_T1_WINDOWS),
    bodyFor: ({ platform }) =>
      joinParagraphs(platform === "mac" ? COHERE2_FROM_T1_MAC : COHERE2_FROM_T1_WINDOWS),
    paragraphs: COHERE2_FROM_T1_WINDOWS,
    paragraphsFor: ({ platform }) =>
      platform === "mac" ? COHERE2_FROM_T1_MAC : COHERE2_FROM_T1_WINDOWS,
    link: { label: "Read Cohere's announcement", url: COHERE2_ANNOUNCEMENT_URL },
    hero: createElement(CohereTranscribeHero),
    accent: "frost",
    cta: {
      kind: "deep-link",
      label: "Switch to Transcribe 2",
      run: (nav) => nav.switchSttModel?.("cohere-transcribe-2"),
    },
    secondaryCta: {
      kind: "deep-link",
      label: "Use Nano",
      run: (nav) => nav.switchSttModel?.("cohere-transcribe-2-nano"),
    },
    // Local models and a public link: nothing leaves the device.
    allowInLockdown: true,
    // Everyone whose dictation runs on Transcribe 1, in either mode.
    targeting: ({ config }) =>
      config.stt_backend === "cohere"
      && cohereArtifactForModel(config.cohere_model) === "cohere-transcribe"
      && !cohere2OfferResolved(config),
    priority: 20,
  },
  {
    id: COHERE2_FROM_PARAKEET_OFFER_ID,
    eyebrow: "New speech models",
    headline: "Faster, more accurate dictation",
    headlineFor: ({ platform }) =>
      platform === "mac" ? "More accurate dictation" : "Faster, more accurate dictation",
    body: joinParagraphs(COHERE2_FROM_PARAKEET_WINDOWS),
    bodyFor: ({ platform }) =>
      joinParagraphs(platform === "mac" ? COHERE2_FROM_PARAKEET_MAC : COHERE2_FROM_PARAKEET_WINDOWS),
    paragraphs: COHERE2_FROM_PARAKEET_WINDOWS,
    paragraphsFor: ({ platform }) =>
      platform === "mac" ? COHERE2_FROM_PARAKEET_MAC : COHERE2_FROM_PARAKEET_WINDOWS,
    link: { label: "Read Cohere's announcement", url: COHERE2_ANNOUNCEMENT_URL },
    hero: createElement(CohereTranscribeHero),
    accent: "frost",
    cta: {
      kind: "deep-link",
      label: "Switch to Nano",
      run: (nav) => nav.switchSttModel?.("cohere-transcribe-2-nano"),
    },
    secondaryCta: {
      kind: "deep-link",
      label: "Use Transcribe 2",
      run: (nav) => nav.switchSttModel?.("cohere-transcribe-2"),
    },
    allowInLockdown: true,
    // Parakeet users whose language Nano covers. Elsewhere Parakeet remains
    // the recommended model, so there is nothing to offer.
    targeting: ({ config }) =>
      config.stt_backend === "parakeet"
      && isCohereLanguage(config.language)
      && !cohere2OfferResolved(config),
    priority: 20,
  },
];

