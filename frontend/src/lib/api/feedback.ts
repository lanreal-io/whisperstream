import { BASE, logApiRequest, logApiError, logApiResponse } from "./client";
import { errorType } from "../logCapture";


export async function dismissReview(reason: "shown" | "later" | "not-now" | "never" | "github" | "hide-link"): Promise<void> {
  const method = "POST";
  const path = "/api/review/dismiss";
  const t0 = performance.now();
  logApiRequest(method, path);
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    });
  } catch (fetchErr) {
    logApiError(method, path, "network", errorType(fetchErr));
    return;
  }
  const durationMs = performance.now() - t0;
  if (!res.ok) {
    logApiError(method, path, res.status, "HttpError");
  } else {
    logApiResponse(method, path, res.status, durationMs);
  }
}

/** Whether the user hid the sidebar star link. Null when it can't be read. */
export async function isStarLinkHidden(): Promise<boolean | null> {
  const method = "GET";
  const path = "/api/review/state";
  const t0 = performance.now();
  logApiRequest(method, path);
  try {
    const res = await fetch(`${BASE}${path}`);
    if (!res.ok) {
      logApiError(method, path, res.status, "HttpError");
      return null;
    }
    logApiResponse(method, path, res.status, performance.now() - t0);
    return (await res.json()).star_link_hidden === true;
  } catch (err) {
    logApiError(method, path, "network", errorType(err));
    return null;
  }
}
