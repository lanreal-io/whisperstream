import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WaveformPlayer } from "./WaveformPlayer";

// The packaged app's <audio> needs a tokened URL from the backend. A load error
// (the backend restarted while the window stayed open) fetches a fresh URL and
// resumes from the same position.
describe("WaveformPlayer audio source", () => {
  afterEach(cleanup);

  it("loads the tokened URL before playing", async () => {
    const load = vi.fn(() => Promise.resolve("http://localhost/a.wav?playback=t1"));
    const { container } = render(<WaveformPlayer peaks={[]} loadAudioUrl={load} durationMs={60_000} />);
    const audio = container.querySelector("audio") as HTMLAudioElement;
    await waitFor(() => expect(audio.getAttribute("src")).toBe("http://localhost/a.wav?playback=t1"));
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("refreshes the URL after a load error and resumes where it was", async () => {
    let n = 0;
    const load = vi.fn(() => Promise.resolve(`http://localhost/a.wav?playback=t${++n}`));
    const { container } = render(<WaveformPlayer peaks={[]} loadAudioUrl={load} durationMs={60_000} />);
    const audio = container.querySelector("audio") as HTMLAudioElement;
    await waitFor(() => expect(audio.getAttribute("src")).toContain("t1"));

    let t = 0;
    Object.defineProperty(audio, "currentTime", { get: () => t, set: (v: number) => (t = v), configurable: true });
    const play = vi.fn(() => Promise.resolve());
    Object.defineProperty(audio, "play", { value: play, configurable: true });
    Object.defineProperty(audio, "load", { value: vi.fn(), configurable: true });
    act(() => {
      audio.dispatchEvent(new Event("play"));
    });
    t = 42;
    act(() => {
      audio.dispatchEvent(new Event("error"));
    });
    await waitFor(() => expect(audio.src).toContain("t2"));
    expect(load).toHaveBeenCalledTimes(2);

    t = 0; // a fresh source starts at zero
    act(() => {
      audio.dispatchEvent(new Event("loadedmetadata"));
    });
    expect(t).toBe(42);
    expect(play).toHaveBeenCalled();

    // A second error right away does not loop.
    act(() => {
      audio.dispatchEvent(new Event("error"));
    });
    await Promise.resolve();
    expect(load).toHaveBeenCalledTimes(2);
  });
});
