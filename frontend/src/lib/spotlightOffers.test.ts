import { describe, it, expect, vi } from "vitest";
import {
  COHERE2_ANNOUNCEMENT_URL,
  COHERE2_FROM_PARAKEET_OFFER_ID,
  COHERE2_FROM_T1_OFFER_ID,
  offerForPlatform,
  OFFERS,
  pickOffer,
} from "./spotlightOffers";
import type { SpotlightContext, HardwareSignal, SpotlightCta } from "./spotlightOffers";
import type { AppConfig } from "./api/config";

const gemini = OFFERS.find((o) => o.id === "gemini-3-5-flash")!;
const fromT1 = OFFERS.find((o) => o.id === COHERE2_FROM_T1_OFFER_ID)!;
const fromParakeet = OFFERS.find((o) => o.id === COHERE2_FROM_PARAKEET_OFFER_ID)!;

function ctx(
  configOverrides: Partial<AppConfig> = {},
  hardware: HardwareSignal = { capable: true },
  lockdown = false,
): SpotlightContext {
  return {
    config: {
      enhancement_provider: "gemini",
      // A now-retired model, so the default context represents a user "on an
      // older Gemini model" who should see the switch-to-3.5-Flash offer.
      enhancement_gemini_model: "gemini-2.5-flash-lite",
      parakeet_model: "parakeet-tdt-v3",
      ...configOverrides,
    } as AppConfig,
    hardware,
    lockdown,
  };
}

describe("Gemini offer targeting", () => {
  it("is shown to a user on a retired Gemini model", () => {
    expect(gemini.targeting(ctx())).toBe(true);
  });
  it("is hidden for every current-lineup Gemini model", () => {
    // The new free-tier default must never self-nag on first launch, and no
    // other current model should either.
    for (const model of [
      "gemini-3.5-flash-lite",
      "gemini-3.1-flash-lite",
      "gemini-3.7-flash",
      "gemini-3.8-flash",
      "gemini-4-hydrogen",
      "gemini-3.5-flash",
      "gemini-3.1-pro-preview",
    ]) {
      expect(gemini.targeting(ctx({ enhancement_gemini_model: model }))).toBe(false);
    }
  });
  it("is hidden when on another provider", () => {
    expect(gemini.targeting(ctx({ enhancement_provider: "openai" }))).toBe(false);
  });
  it("is hidden under lockdown", () => {
    expect(gemini.targeting(ctx({}, { capable: true }, true))).toBe(false);
  });
});

describe("Cohere Transcribe 2 offers", () => {
  const onT1 = { stt_backend: "cohere", cohere_model: "cohere-transcribe", language: "en" } as Partial<AppConfig>;
  const onParakeet = { stt_backend: "parakeet", language: "de" } as Partial<AppConfig>;

  function switchedTo(cta: SpotlightCta | undefined): string | undefined {
    const switchSttModel = vi.fn();
    if (cta?.kind === "deep-link") cta.run({ goToTab: vi.fn(), switchToGeminiFlash: vi.fn(), switchSttModel });
    return switchSttModel.mock.calls[0]?.[0];
  }

  it("offers Transcribe 2 first and Nano second to Transcribe 1 users", () => {
    expect(fromT1.targeting(ctx(onT1))).toBe(true);
    // A missing cohere_model is Transcribe 1 (the only Cohere model before 2).
    expect(fromT1.targeting(ctx({ stt_backend: "cohere", language: "en" } as Partial<AppConfig>))).toBe(true);
    expect(switchedTo(fromT1.cta)).toBe("cohere-transcribe-2");
    expect(switchedTo(fromT1.secondaryCta)).toBe("cohere-transcribe-2-nano");
  });

  it("does not target users already on a Transcribe 2 model", () => {
    for (const model of ["cohere-transcribe-2-int8", "cohere-transcribe-2-nano-int8"]) {
      expect(fromT1.targeting(ctx({ ...onT1, cohere_model: model }))).toBe(false);
    }
  });

  it("offers Nano first and Transcribe 2 second to Parakeet users in Nano's languages", () => {
    expect(fromParakeet.targeting(ctx(onParakeet))).toBe(true);
    expect(fromParakeet.targeting(ctx({ ...onParakeet, language: "bg" }))).toBe(false);
    expect(fromParakeet.targeting(ctx({ ...onParakeet, stt_backend: "qwen" }))).toBe(false);
    expect(switchedTo(fromParakeet.cta)).toBe("cohere-transcribe-2-nano");
    expect(switchedTo(fromParakeet.secondaryCta)).toBe("cohere-transcribe-2");
  });

  it("retires both personas once either is resolved", () => {
    for (const id of [COHERE2_FROM_T1_OFFER_ID, COHERE2_FROM_PARAKEET_OFFER_ID]) {
      expect(fromT1.targeting(ctx({ ...onT1, dismissed_offer_ids: [id] }))).toBe(false);
      expect(fromParakeet.targeting(ctx({ ...onParakeet, dismissed_offer_ids: [id] }))).toBe(false);
    }
  });

  it("links the announcement and opts into Lockdown", () => {
    for (const offer of [fromT1, fromParakeet]) {
      expect(offer.link?.url).toBe(COHERE2_ANNOUNCEMENT_URL);
      expect(offer.allowInLockdown).toBe(true);
      expect(offer.devOnly).toBeUndefined();
      expect(offer.paragraphs).toHaveLength(2);
    }
  });

  it("makes only the speed claims that hold on each platform", () => {
    const mac = [offerForPlatform(fromT1, "mac"), offerForPlatform(fromParakeet, "mac")];
    const windows = [offerForPlatform(fromT1, "windows"), offerForPlatform(fromParakeet, "windows")];
    for (const offer of mac) {
      const text = [offer.headline, offer.body, ...offer.paragraphs!.map((p) => p.text)].join(" ");
      expect(text).not.toMatch(/3 times|1\.5 times|slightly longer|Faster/);
      expect(text).toContain("fewer mistakes");
    }
    expect(mac[1].headline).toBe("More accurate dictation");
    expect(mac[0].paragraphs![1].text).toContain("twice as fast");
    expect(windows[0].paragraphs![0].text).toContain("takes slightly longer");
    expect(windows[0].paragraphs![1].text).toContain("3 times as fast");
    expect(windows[1].headline).toBe("Faster, more accurate dictation");
    expect(windows[1].paragraphs![0].text).toContain("1.5 times as fast");
    for (const offer of [mac[1], windows[1]]) {
      expect(offer.paragraphs![0].text).toContain("our new default, replacing NVIDIA Parakeet");
    }
    expect(windows[1].body).toBe(fromParakeet.body);
  });

  it("shows under Lockdown while offers without the opt-in stay hidden", () => {
    const locked = ctx({ ...onT1, enhancement_provider: "openai" }, { capable: true }, true);
    expect(pickOffer(OFFERS, locked, [])?.id).toBe(COHERE2_FROM_T1_OFFER_ID);
    const unopted = { ...fromT1, id: "plain", allowInLockdown: undefined };
    expect(pickOffer([unopted], locked, [])).toBeNull();
  });
});

describe("pickOffer", () => {
  it("returns the highest-priority eligible offer", () => {
    expect(pickOffer(OFFERS, ctx(onT1Config()), [])?.id).toBe("gemini-3-5-flash");
    expect(pickOffer(OFFERS, ctx(onT1Config()), ["gemini-3-5-flash"])?.id).toBe(COHERE2_FROM_T1_OFFER_ID);
  });
  it("returns null when a dismissed id removes the only eligible offer", () => {
    expect(pickOffer(OFFERS, ctx({ enhancement_provider: "gemini" }), ["gemini-3-5-flash"])).toBeNull();
  });
  it("ignores a targeting predicate that throws", () => {
    const throwing = {
      ...gemini,
      id: "boom",
      targeting: () => {
        throw new Error("nope");
      },
    };
    expect(() => pickOffer([throwing], ctx(), [], { includeDevOnly: true })).not.toThrow();
    expect(pickOffer([throwing], ctx(), [], { includeDevOnly: true })).toBeNull();
  });
});

function onT1Config(): Partial<AppConfig> {
  return { stt_backend: "cohere", cohere_model: "cohere-transcribe", language: "en" } as Partial<AppConfig>;
}

describe("History recovery required offer", () => {
  const recovery = OFFERS.find((o) => o.id === "history-recovery-setup")!;

  it("targets history users who need a recovery key, never under Lockdown", () => {
    expect(recovery.required).toBe(true);
    expect(recovery.targeting({ ...ctx(), historyRecoveryNeedsSetup: true })).toBe(true);
    expect(recovery.targeting({ ...ctx(), historyRecoveryNeedsSetup: false })).toBe(false);
    expect(recovery.targeting(ctx())).toBe(false);
    expect(recovery.targeting({ ...ctx({}, { capable: true }, true), historyRecoveryNeedsSetup: true })).toBe(false);
  });

  it("outranks every other offer", () => {
    expect(
      pickOffer(OFFERS, { ...ctx(), historyRecoveryNeedsSetup: true }, [], { includeDevOnly: true })?.id,
    ).toBe("history-recovery-setup");
  });

  it("uses the locked platform wording", () => {
    expect(recovery.eyebrow).toBe("One-time setup");
    expect(recovery.headline).toBe("Add a recovery key for your transcripts");
    expect(recovery.note).toBe("Saving continues while you finish this.");
    expect(recovery.cta.label).toBe("Set up recovery key");
    expect(recovery.bodyFor?.({ platform: "windows" })).toBe(
      "Your history is saved on this PC with no backup. A recovery key lets you get it back if this PC loses its encryption key. It takes a minute.",
    );
    expect(recovery.bodyFor?.({ platform: "mac" })).toContain("saved on this Mac");
  });
});

describe("Helium for meeting notes offer", () => {
  const helium = OFFERS.find((o) => o.id === "meeting-notes-helium")!;
  const onHydrogen = {
    meeting_notes_mode: "model" as const, meeting_notes_provider: "gemini", meeting_notes_model: "gemini-4-hydrogen",
  };

  it("targets only a chosen Hydrogen notes model where Meetings exists", () => {
    expect(helium.targeting({ ...ctx(onHydrogen), meetingsAvailable: true })).toBe(true);
    expect(helium.targeting({ ...ctx(onHydrogen), meetingsAvailable: false })).toBe(false);
    expect(helium.targeting({ ...ctx(onHydrogen, { capable: true }, true), meetingsAvailable: true })).toBe(false);
    expect(helium.targeting({ ...ctx({ ...onHydrogen, meeting_notes_model: "gemini-4-helium" }), meetingsAvailable: true })).toBe(false);
    // Notes that follow Enhancement keep that choice, even on Hydrogen.
    expect(helium.targeting({
      ...ctx({ meeting_notes_mode: "enhancement", enhancement_gemini_model: "gemini-4-hydrogen" }), meetingsAvailable: true,
    })).toBe(false);
    expect(helium.targeting({ ...ctx({ ...onHydrogen, meeting_notes_mode: "off" }), meetingsAvailable: true })).toBe(false);
  });

  it("switches only the notes model", () => {
    const switchNotesModel = vi.fn();
    if (helium.cta.kind === "deep-link") helium.cta.run({ goToTab: vi.fn(), switchToGeminiFlash: vi.fn(), switchNotesModel });
    expect(switchNotesModel).toHaveBeenCalledWith({ provider: "gemini", model: "gemini-4-helium" });
    expect(helium.cta.label).toBe("Switch to Helium");
    expect(helium.body).not.toContain("\u2014");
  });
});

describe("Meetings offer", () => {
  const meetings = OFFERS.find((o) => o.id === "meeting-notes")!;

  it("targets Windows and Mac only when meeting capture is available", () => {
    expect(meetings.targeting({ ...ctx(), meetingsAvailable: true, platform: "windows", hasMeetings: false })).toBe(true);
    expect(meetings.targeting({ ...ctx(), meetingsAvailable: false, platform: "windows", hasMeetings: false })).toBe(false);
    expect(meetings.targeting({ ...ctx(), meetingsAvailable: true, platform: "mac", hasMeetings: false })).toBe(true);
    expect(meetings.targeting({ ...ctx(), meetingsAvailable: false, platform: "mac", hasMeetings: false })).toBe(false);
    expect(meetings.bodyFor?.({ platform: "mac" })).toContain("stays on this Mac");
    expect(meetings.bodyFor?.({ platform: "windows" })).toContain("stays on this PC");
    expect(meetings.targeting(ctx())).toBe(false);
  });

  it("stops once the user has a meeting, and waits while that is unknown", () => {
    const base = { ...ctx(), meetingsAvailable: true, platform: "windows" as const };
    expect(meetings.targeting({ ...base, hasMeetings: true })).toBe(false);
    expect(meetings.targeting({ ...base, hasMeetings: undefined })).toBe(false);
    expect(meetings.targeting({ ...base, hasMeetings: false, config: { ...base.config, meeting_consent_shown: true } })).toBe(false);
  });

  it("deep-links to the Meetings tab", () => {
    expect(meetings.cta.kind).toBe("deep-link");
    const goToTab = vi.fn();
    if (meetings.cta.kind === "deep-link") meetings.cta.run({ goToTab, switchToGeminiFlash: vi.fn() });
    expect(goToTab).toHaveBeenCalledWith("meetings");
  });

  it("is in the production pool, below Gemini", () => {
    expect(meetings.devOnly).toBeUndefined();
    const both = { ...ctx(), meetingsAvailable: true, platform: "windows" as const, hasMeetings: false };
    expect(pickOffer(OFFERS, both, [])?.id).toBe("gemini-3-5-flash");
    expect(pickOffer(OFFERS, both, ["gemini-3-5-flash"])?.id).toBe("meeting-notes");
  });
});
