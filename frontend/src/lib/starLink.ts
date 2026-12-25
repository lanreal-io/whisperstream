import { open } from "@tauri-apps/plugin-shell";
import { getLockdownStatus } from "./api/lockdown";
import { errorType } from "./logCapture";

// whisperstream.io counts the click and forwards to our GitHub page. The link
// says only where in the app it was clicked: no content, version or install ID.
export const STAR_LINKS = {
  card: "https://whisperstream.io/star?from=app_card",
  sidebar: "https://whisperstream.io/star?from=app_sidebar",
} as const;

export type StarSource = keyof typeof STAR_LINKS;
export type StarOutcome = "opened" | "error" | "lockdown";

export const STAR_FAILURE_COPY: Record<Exclude<StarOutcome, "opened">, string> = {
  error: "Couldn't open your browser. Try again.",
  lockdown: "Unavailable in Lockdown Mode.",
};

/** Open GitHub after a fresh Lockdown check; an unknown policy blocks. */
export async function openStarLink(source: StarSource): Promise<StarOutcome> {
  let allowed = false;
  try {
    const status = await getLockdownStatus();
    allowed = status.enabled === false && status.managed === false;
  } catch {
    allowed = false;
  }
  if (!allowed) {
    console.log(`[Review] star link blocked source=${source} reason=lockdown`);
    return "lockdown";
  }
  try {
    await open(STAR_LINKS[source]);
    console.log(`[Review] star link opened source=${source}`);
    return "opened";
  } catch (err) {
    console.warn(`[Review] star link failed source=${source} error_type=${errorType(err)}`);
    return "error";
  }
}
