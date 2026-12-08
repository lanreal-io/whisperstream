import { describe, expect, it } from "vitest";
import {
  STREAM_1_CLAIM,
  STREAM_1_TOUR_ID,
  WHATS_NEW_ID,
  stream1TourGate,
  stream1TourHoldsSpotlight,
  stream1TourSteps,
  CHATGPT_STEP,
  WHATS_NEW_2_2_ID,
  whatsNew22HoldsSpotlight,
  whatsNew22Tour,
  whatsNew22TourGate,
} from "./whatsNew";
import type { AppConfig } from "./api/config";

describe("stream1TourGate", () => {
  const base = {
    overlaysClear: true,
    dismissedOfferIds: [WHATS_NEW_ID] as string[],
    whatsNew20ShownThisSession: false,
    stream1Available: true as boolean | undefined,
  };

  it("shows once the 2.0 tour is resolved and Stream-1 is available", () => {
    expect(stream1TourGate(base)).toBe(true);
  });

  it("waits for the 2.0 tour and never shares its launch", () => {
    expect(stream1TourGate({ ...base, dismissedOfferIds: [] })).toBe(false);
    expect(stream1TourGate({ ...base, whatsNew20ShownThisSession: true })).toBe(false);
  });

  it("stays hidden without Stream-1, once resolved, or while overlays hold", () => {
    expect(stream1TourGate({ ...base, stream1Available: false })).toBe(false);
    expect(stream1TourGate({ ...base, stream1Available: undefined })).toBe(false);
    expect(stream1TourGate({ ...base, dismissedOfferIds: [WHATS_NEW_ID, STREAM_1_TOUR_ID] })).toBe(false);
    expect(stream1TourGate({ ...base, overlaysClear: false })).toBe(false);
  });
});

describe("stream1TourHoldsSpotlight", () => {
  it("holds offers only while the tour may still be due", () => {
    expect(stream1TourHoldsSpotlight([], undefined)).toBe(true);
    expect(stream1TourHoldsSpotlight([], true)).toBe(true);
    expect(stream1TourHoldsSpotlight([], false)).toBe(false);
    expect(stream1TourHoldsSpotlight([STREAM_1_TOUR_ID], true)).toBe(false);
  });
});

describe("stream1TourSteps", () => {
  it("leads with meetings only where the Meetings tab exists", () => {
    expect(stream1TourSteps(true).map((s) => s.hero)).toEqual(["meetings", "stream1"]);
    expect(stream1TourSteps(false).map((s) => s.hero)).toEqual(["stream1"]);
  });

  it("keeps the claim free of severity claims and em dashes", () => {
    expect(STREAM_1_CLAIM).toMatch(/about 40% fewer cleanup mistakes than Stream-1 Mini on our evaluation/);
    expect(STREAM_1_CLAIM).not.toMatch(/serious|critical|severe|\u2014/i);
    for (const step of stream1TourSteps(true)) {
      expect(`${step.headline} ${step.body} ${step.hint}`).not.toMatch(/\u2014/);
    }
  });
});

describe("What's new in 2.2", () => {
  const t1 = (dismissed: string[] = []) =>
    ({
      stt_backend: "cohere",
      cohere_model: "cohere-transcribe-03-2026-int8",
      language: "en",
      dismissed_offer_ids: dismissed,
    }) as unknown as AppConfig;
  const onNano = { stt_backend: "cohere", cohere_model: "cohere-transcribe-2-nano-int8", language: "en", dismissed_offer_ids: [] } as unknown as AppConfig;

  it("puts ChatGPT first and this user's Cohere offer last", () => {
    const tour = whatsNew22Tour({ config: t1(), lockdown: false, platform: "windows" });
    expect(tour.steps.map((s) => s.hero)).toEqual(["chatgpt", "cohere"]);
    expect(tour.cohereOffer?.id).toBe("cohere-transcribe-2-from-t1");
    expect(tour.steps[1].headline).toBe("Cohere Transcribe 2 is here");
  });

  it("drops the ChatGPT step under Lockdown and the Cohere step when no offer targets the user", () => {
    expect(whatsNew22Tour({ config: t1(), lockdown: true }).steps.map((s) => s.hero)).toEqual(["cohere"]);
    expect(whatsNew22Tour({ config: onNano, lockdown: false }).steps.map((s) => s.hero)).toEqual(["chatgpt"]);
    expect(whatsNew22Tour({ config: onNano, lockdown: true }).steps).toEqual([]);
  });

  it("skips a Cohere offer already resolved as a spotlight", () => {
    const tour = whatsNew22Tour({ config: t1(["cohere-transcribe-2-from-parakeet"]), lockdown: false });
    expect(tour.cohereOffer).toBeNull();
  });

  it("names the platform in the ChatGPT step", () => {
    expect(CHATGPT_STEP.paragraphsFor?.("mac")?.[1].text).toContain("this Mac isn't powerful enough");
    expect(CHATGPT_STEP.paragraphsFor?.("windows")?.[1].text).toContain("this PC isn't powerful enough");
  });

  const gate = {
    overlaysClear: true,
    dismissedOfferIds: [WHATS_NEW_ID, STREAM_1_TOUR_ID] as string[],
    earlierTourShownThisSession: false,
    stream1Available: true as boolean | undefined,
    hasSteps: true,
  };

  it("follows the earlier tours on a later launch", () => {
    expect(whatsNew22TourGate(gate)).toBe(true);
    expect(whatsNew22TourGate({ ...gate, dismissedOfferIds: [] })).toBe(false);
    expect(whatsNew22TourGate({ ...gate, dismissedOfferIds: [WHATS_NEW_ID] })).toBe(false);
    expect(whatsNew22TourGate({ ...gate, dismissedOfferIds: [WHATS_NEW_ID], stream1Available: false })).toBe(true);
    expect(whatsNew22TourGate({ ...gate, earlierTourShownThisSession: true })).toBe(false);
  });

  it("stays hidden once resolved, with no steps, or while overlays hold", () => {
    expect(whatsNew22TourGate({ ...gate, dismissedOfferIds: [...gate.dismissedOfferIds, WHATS_NEW_2_2_ID] })).toBe(false);
    expect(whatsNew22TourGate({ ...gate, hasSteps: false })).toBe(false);
    expect(whatsNew22TourGate({ ...gate, overlaysClear: false })).toBe(false);
  });

  it("holds spotlight offers only while it is due", () => {
    expect(whatsNew22HoldsSpotlight([], true)).toBe(true);
    expect(whatsNew22HoldsSpotlight([WHATS_NEW_2_2_ID], true)).toBe(false);
    expect(whatsNew22HoldsSpotlight([], false)).toBe(false);
  });
});
