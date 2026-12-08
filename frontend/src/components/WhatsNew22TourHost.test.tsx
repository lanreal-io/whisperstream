import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { WhatsNew22TourHost } from "./WhatsNew22TourHost";
import { WHATS_NEW_2_2_ID } from "../lib/whatsNew";
import type { AppConfig } from "../lib/api/config";

vi.mock("framer-motion", async () => {
  const React = await import("react");
  const motionProps = new Set(["animate", "exit", "initial", "transition", "layout", "whileHover", "whileTap"]);
  const motionComponents = new Map<string, unknown>();
  const motion = new Proxy(
    {},
    {
      get: (_t, tag: string) => {
        let C = motionComponents.get(tag);
        if (!C) {
          C = React.forwardRef<unknown, Record<string, unknown>>(({ children, ...props }, ref) => {
            for (const key of motionProps) delete props[key];
            return React.createElement(tag, { ...props, ref }, children as ReactNode);
          });
          motionComponents.set(tag, C);
        }
        return C;
      },
    },
  );
  return {
    motion,
    AnimatePresence: ({ children }: { children: ReactNode }) => <>{children}</>,
    useReducedMotion: () => false,
  };
});


afterEach(() => cleanup());

const T1 = { stt_backend: "cohere", cohere_model: "cohere-transcribe-03-2026-int8" };
const NANO = { stt_backend: "cohere", cohere_model: "cohere-transcribe-2-nano-int8" };
const cfg = (stt: object, dismissed: string[] = []) =>
  ({ ...stt, language: "en", dismissed_offer_ids: dismissed }) as unknown as AppConfig;

function renderHost(props: Partial<Parameters<typeof WhatsNew22TourHost>[0]> = {}) {
  const nav = { goToTab: vi.fn(), switchToGeminiFlash: vi.fn(), switchSttModel: vi.fn(), openExternal: vi.fn() };
  const onResolveOffers = vi.fn();
  const onOpenEnhancement = vi.fn();
  const onShow = vi.fn();
  const utils = render(
    <WhatsNew22TourHost
      config={cfg(T1)}
      gatesClear
      lockdownEnabled={false}
      platform="windows"
      nav={nav}
      onResolveOffers={onResolveOffers}
      onOpenEnhancement={onOpenEnhancement}
      onShow={onShow}
      {...props}
    />,
  );
  return { ...utils, nav, onResolveOffers, onOpenEnhancement, onShow };
}

describe("WhatsNew22TourHost", () => {
  it("shows ChatGPT first, then the Cohere offer with its choices", () => {
    const { nav, onResolveOffers, onShow } = renderHost();
    expect(onShow).toHaveBeenCalled();
    expect(screen.getByText("What's new in Whisperstream 2.2")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Sign in with ChatGPT" })).toBeTruthy();
    expect(screen.getByText(/this PC isn't powerful enough/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByRole("heading", { name: "Cohere Transcribe 2 is here" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull();

    // Reading the announcement keeps the tour open and unresolved.
    fireEvent.click(screen.getByRole("button", { name: "Read Cohere's announcement (opens website)" }));
    expect(nav.openExternal).toHaveBeenCalledWith("https://cohere.com/blog/transcribe-2");
    expect(onResolveOffers).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Switch to Transcribe 2" }));
    expect(nav.switchSttModel).toHaveBeenCalledExactlyOnceWith("cohere-transcribe-2");
    expect(onResolveOffers).toHaveBeenCalledExactlyOnceWith([WHATS_NEW_2_2_ID, "cohere-transcribe-2-from-t1"]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("resolves both IDs on Maybe later and the secondary choice", () => {
    const later = renderHost({ initialStep: 2 });
    fireEvent.click(screen.getByRole("button", { name: "Maybe later" }));
    expect(later.nav.switchSttModel).not.toHaveBeenCalled();
    expect(later.onResolveOffers).toHaveBeenCalledExactlyOnceWith([WHATS_NEW_2_2_ID, "cohere-transcribe-2-from-t1"]);
    cleanup();

    const parakeet = renderHost({ config: cfg({ stt_backend: "parakeet" }), initialStep: 2 });
    expect(screen.getByRole("heading", { name: "Faster, more accurate dictation" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Use Transcribe 2" }));
    expect(parakeet.nav.switchSttModel).toHaveBeenCalledExactlyOnceWith("cohere-transcribe-2");
    expect(parakeet.onResolveOffers).toHaveBeenCalledExactlyOnceWith([WHATS_NEW_2_2_ID, "cohere-transcribe-2-from-parakeet"]);
  });

  it("ends on ChatGPT when no Cohere offer targets the user", () => {
    const { onResolveOffers, onOpenEnhancement } = renderHost({ config: cfg(NANO) });
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open Enhancement" }));
    expect(onOpenEnhancement).toHaveBeenCalledOnce();
    expect(onResolveOffers).toHaveBeenCalledExactlyOnceWith([WHATS_NEW_2_2_ID]);
  });

  it("shows only the Cohere step under Lockdown, and nothing when no step applies", () => {
    renderHost({ lockdownEnabled: true });
    expect(screen.queryByRole("heading", { name: "Sign in with ChatGPT" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Cohere Transcribe 2 is here" })).toBeTruthy();
    cleanup();

    const { onShow } = renderHost({ config: cfg(NANO), lockdownEnabled: true });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onShow).not.toHaveBeenCalled();
  });

  it("waits for its gates and never shows once resolved", () => {
    const { onShow } = renderHost({ gatesClear: false });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onShow).not.toHaveBeenCalled();
    cleanup();
    renderHost({ config: cfg(T1, [WHATS_NEW_2_2_ID]) });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
