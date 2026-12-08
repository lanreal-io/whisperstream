import { describe, expect, it } from "vitest";
import {
  STREAM_1_CLAIM,
  STREAM_1_TOUR_ID,
  WHATS_NEW_ID,
  stream1TourGate,
  stream1TourHoldsSpotlight,
  stream1TourSteps,
} from "./whatsNew";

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
