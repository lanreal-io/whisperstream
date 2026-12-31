import { act, render } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnchoredPopover } from "./AnchoredPopover";

// jsdom has no layout: stub the anchor's rect and the content's height.
let contentHeight = 100;
let resize: (() => void) | null = null;

function setup(keepTop: boolean) {
  vi.stubGlobal("innerHeight", 600);
  vi.stubGlobal("innerWidth", 800);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(() => contentHeight);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(cb: () => void) {
        resize = cb;
      }
      observe() {}
      disconnect() {}
    },
  );
  const anchor = document.createElement("span");
  // Near the window bottom, so the menu opens above it.
  anchor.getBoundingClientRect = () => ({ top: 500, bottom: 520, left: 100, right: 200, width: 100, height: 20, x: 100, y: 500, toJSON() {} }) as DOMRect;
  document.body.appendChild(anchor);
  const ref = createRef<HTMLElement>();
  (ref as { current: HTMLElement | null }).current = anchor;
  const view = render(
    <AnchoredPopover anchorRef={ref} gap={6} width={240} keepTop={keepTop}>
      <div>menu</div>
    </AnchoredPopover>,
  );
  const panel = () => document.body.querySelector<HTMLElement>("div[style*='position: fixed']")!;
  return { view, panel };
}

async function grow(to: number) {
  contentHeight = to;
  await act(async () => resize?.());
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  contentHeight = 100;
  resize = null;
  document.body.innerHTML = "";
});

describe("AnchoredPopover", () => {
  it("flips above and moves up as its content grows by default", async () => {
    const { panel } = setup(false);
    await act(async () => new Promise<void>((r) => requestAnimationFrame(() => r())));
    expect(panel().style.top).toBe("394px"); // 500 - 6 - 100
    await grow(160);
    expect(panel().style.top).toBe("334px");
  });

  it("keeps its top edge with keepTop when its content grows", async () => {
    const { panel } = setup(true);
    await act(async () => new Promise<void>((r) => requestAnimationFrame(() => r())));
    expect(panel().style.top).toBe("394px");
    await grow(160);
    expect(panel().style.top).toBe("394px");
  });

  it("still lifts with keepTop to stay inside the window", async () => {
    const { panel } = setup(true);
    await act(async () => new Promise<void>((r) => requestAnimationFrame(() => r())));
    await grow(300); // 394 + 300 > 600 - 8
    expect(panel().style.top).toBe("292px");
  });
});
