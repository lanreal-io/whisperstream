/* Dev-only switch that keeps launch overlays (What's new tours and feature
   spotlights, including the one-time recovery-key offer) from opening, so a dev
   build can be driven for screenshots or QA without dismissing them first.

   Turn it on with `?disableSpotlights` in the URL or `VITE_DISABLE_SPOTLIGHTS=1` when
   starting Vite. Production builds ignore both. `?forceSpotlight=<id>` previews
   bypass the launch gates, so they still work while this is on. Nothing is
   persisted: dismissed_offer_ids is untouched. */

export function launchOverlaysDisabledFrom(
  dev: boolean,
  search: string,
  envValue: string | undefined,
): boolean {
  if (!dev) return false;
  if (envValue === "1" || envValue === "true") return true;
  const value = new URLSearchParams(search).get("disableSpotlights");
  return value !== null && value !== "0" && value !== "false";
}

// Read once at load so in-app navigation that rewrites the URL cannot turn
// overlays back on mid-session.
const DISABLED = launchOverlaysDisabledFrom(
  import.meta.env.DEV,
  typeof window === "undefined" ? "" : window.location.search,
  import.meta.env.VITE_DISABLE_SPOTLIGHTS,
);

export function launchOverlaysDisabled(): boolean {
  return DISABLED;
}
