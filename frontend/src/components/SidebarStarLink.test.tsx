import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SidebarStarLink } from "./SidebarStarLink";

const mocks = vi.hoisted(() => ({
  hidden: vi.fn(async (): Promise<boolean | null> => false),
  dismissReview: vi.fn(async () => {}),
  open: vi.fn(async () => {}),
  lockdown: vi.fn(async () => ({ enabled: false, managed: false })),
}));
vi.mock("../lib/api/feedback", () => ({ dismissReview: mocks.dismissReview, isStarLinkHidden: mocks.hidden }));
vi.mock("../lib/api/lockdown", () => ({ getLockdownStatus: mocks.lockdown }));
vi.mock("@tauri-apps/plugin-shell", () => ({ open: mocks.open }));

const LINK = "Star on GitHub, opens in your browser";
const onError = vi.fn();
const view = (lockdown = false) => <SidebarStarLink connected lockdown={lockdown} onError={onError} />;
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it("opens GitHub, ends the card's asks and stays", async () => {
  render(view());
  fireEvent.click(await screen.findByRole("button", { name: LINK }));
  await waitFor(() => expect(mocks.dismissReview).toHaveBeenCalledWith("github"));
  expect(mocks.open).toHaveBeenCalledWith("https://whisperstream.io/star?from=app_sidebar");
  expect(screen.getByRole("button", { name: LINK })).toBeInTheDocument();
});

it("goes away for good from its X", async () => {
  render(view());
  fireEvent.click(await screen.findByRole("button", { name: "Hide star link" }));
  expect(screen.queryByRole("button", { name: LINK })).toBeNull();
  expect(mocks.dismissReview).toHaveBeenCalledWith("hide-link");
  expect(mocks.open).not.toHaveBeenCalled();
});

it("stays hidden once hidden, and in Lockdown", async () => {
  mocks.hidden.mockResolvedValueOnce(true);
  const { rerender } = render(view());
  await waitFor(() => expect(mocks.lockdown).toHaveBeenCalled());
  expect(screen.queryByRole("button")).toBeNull();
  rerender(view(true));
  expect(screen.queryByRole("button")).toBeNull();
});

it("reports a browser that won't open", async () => {
  mocks.open.mockRejectedValueOnce(new Error("no browser"));
  render(view());
  fireEvent.click(await screen.findByRole("button", { name: LINK }));
  await waitFor(() => expect(onError).toHaveBeenCalledWith("Couldn't open your browser. Try again."));
  expect(mocks.dismissReview).not.toHaveBeenCalled();
});
