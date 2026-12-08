import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WaveformPlayer } from "./WaveformPlayer";

// Segment playback: a position outside every kept span jumps to the next span,
// and playback pauses after the last one.
describe("WaveformPlayer segments", () => {
  let frames: FrameRequestCallback[] = [];
  beforeEach(() => {
    frames = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
    vi.stubGlobal("cancelAnimationFrame", () => {});
  });
  afterEach(() => vi.unstubAllGlobals());

  function step() {
    const run = frames;
    frames = [];
    act(() => run.forEach((cb) => cb(0)));
  }

  it("skips to the next kept span and stops after the last", () => {
    render(<WaveformPlayer peaks={[]} loadAudioUrl={() => Promise.resolve("/a.wav")} durationMs={60_000} segments={[{ start: 10, end: 12 }, { start: 30, end: 35 }]} />);
    const audio = document.querySelector("audio") as HTMLAudioElement;
    let t = 0;
    Object.defineProperty(audio, "currentTime", { get: () => t, set: (v: number) => (t = v), configurable: true });
    const pause = vi.fn();
    Object.defineProperty(audio, "pause", { value: pause, configurable: true });
    act(() => {
      audio.dispatchEvent(new Event("play"));
    });
    step();
    expect(t).toBe(10);
    t = 12.2;
    step();
    expect(t).toBe(30);
    t = 35.1;
    step();
    expect(pause).toHaveBeenCalled();
  });
});
