import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useCallback, useState, type ReactNode } from "react";
import { Stream1UpdateTourHost } from "./Stream1UpdateTourHost";
import { STREAM_1_BENCHMARK_URL, STREAM_1_TOUR_ID, WHATS_NEW_ID, stream1TourGate } from "../lib/whatsNew";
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


afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
});

const cfg = (dismissed: string[] = []) => ({ dismissed_offer_ids: dismissed }) as unknown as AppConfig;

function renderHost(props: Partial<Parameters<typeof Stream1UpdateTourHost>[0]> = {}) {
  const onResolveOffer = vi.fn();
  const onTryStream1 = vi.fn();
  const openExternal = vi.fn();
  const utils = render(
    <Stream1UpdateTourHost
      config={cfg([WHATS_NEW_ID])}
      gatesClear
      lockdownEnabled={false}
      meetingsAvailable
      onResolveOffers={onResolveOffer}
      onTryStream1={onTryStream1}
      openExternal={openExternal}
      {...props}
    />,
  );
  return { ...utils, onResolveOffer, onTryStream1, openExternal };
}

describe("Stream1UpdateTourHost", () => {
  it("stays hidden while gates are closed or once resolved", () => {
    renderHost({ gatesClear: false });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    cleanup();
    renderHost({ config: cfg([WHATS_NEW_ID, STREAM_1_TOUR_ID]) });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("Try now resolves the tour and the Meetings offer, then hands off", () => {
    const { onResolveOffer, onTryStream1, openExternal } = renderHost();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    fireEvent.click(screen.getByRole("button", { name: "See benchmark (opens website)" }));
    expect(openExternal).toHaveBeenCalledWith(STREAM_1_BENCHMARK_URL);
    expect(onResolveOffer).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Try now" }));
    expect(onResolveOffer.mock.calls).toEqual([[[STREAM_1_TOUR_ID, "meeting-notes"]]]);
    expect(onTryStream1).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("Not now resolves without starting a check", () => {
    const { onResolveOffer, onTryStream1 } = renderHost({ meetingsAvailable: false });
    expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual(["See benchmark", "Not now", "Try now"]);
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(onResolveOffer.mock.calls).toEqual([[[STREAM_1_TOUR_ID]]]);
    expect(onTryStream1).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("quitting mid-tour leaves the ID unresolved", () => {
    const { unmount, onResolveOffer } = renderHost();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    unmount();
    expect(onResolveOffer).not.toHaveBeenCalled();
  });

  it("hides See benchmark under Lockdown", () => {
    renderHost({ lockdownEnabled: true, meetingsAvailable: false });
    expect(screen.queryByRole("button", { name: /See benchmark/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try now" })).toBeInTheDocument();
  });

  it("dev preview shows regardless of gates and never persists", () => {
    window.history.replaceState({}, "", `/?forceSpotlight=${STREAM_1_TOUR_ID}`);
    const { onResolveOffer } = renderHost({ gatesClear: false });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    fireEvent.click(screen.getByRole("button", { name: "Try now" }));
    expect(onResolveOffer).not.toHaveBeenCalled();
  });
});

/** App's wiring: the gate is recomputed from session state that the host's own
 *  onShow updates, so a gate that counts the tour's own appearance closes it. */
function AppWiredHost({ whatsNew20Shown = false }: { whatsNew20Shown?: boolean }) {
  const [, setAnyTourShown] = useState(false);
  const markShown = useCallback(() => setAnyTourShown(true), []);
  const config = cfg([WHATS_NEW_ID]);
  const gatesClear = stream1TourGate({
    overlaysClear: true,
    dismissedOfferIds: config.dismissed_offer_ids ?? [],
    whatsNew20ShownThisSession: whatsNew20Shown,
    stream1Available: true,
  });
  return (
    <Stream1UpdateTourHost
      config={config}
      gatesClear={gatesClear}
      lockdownEnabled={false}
      meetingsAvailable
      onResolveOffers={() => {}}
      onTryStream1={() => {}}
      onShow={markShown}
    />
  );
}

describe("Stream1UpdateTourHost with App wiring", () => {
  it("stays open after reporting that it showed", async () => {
    render(<AppWiredHost />);
    await act(async () => {});
    expect(screen.queryByText("Record meetings and get notes")).not.toBeNull();
  });

  it("waits for a later launch when the 2.0 tour showed this session", async () => {
    render(<AppWiredHost whatsNew20Shown />);
    await act(async () => {});
    expect(screen.queryByText("Record meetings and get notes")).toBeNull();
  });
});
