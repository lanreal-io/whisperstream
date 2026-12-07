/* ---------------------------------------------------------------------------
   Stream-1 "Try now". The check itself is the shared speed check
   (useBenchmarkFlow); this module only decides who gets the Stream-1 Mini
   fallback.

   - No cleanup: check Stream-1 with Stream-1 Mini as its fallback, exactly
     like picking Stream-1 in the model picker.
   - On Stream-1 Mini, a cloud provider or Customizable: check Stream-1 only.
     Their cleanup already works, so a failure keeps the current setup.
--------------------------------------------------------------------------- */
import type { AppConfig } from "./api/config";
import { AUTO_BENCHMARK_MODEL_ID } from "./localModels";

export const STREAM_1_MODEL_ID = "stream-1";
export const STREAM_1_MINI_MODEL_ID = AUTO_BENCHMARK_MODEL_ID;

export type Stream1TrialGroup = "mini" | "none" | "other";

export function stream1TrialGroup(
  config: Pick<AppConfig, "enhancement_enabled" | "enhancement_provider" | "enhancement_local_model">,
  lockdown: boolean,
): Stream1TrialGroup {
  if (!config.enhancement_enabled) return "none";
  const provider = lockdown ? "local" : config.enhancement_provider || "local";
  const model = config.enhancement_local_model || STREAM_1_MINI_MODEL_ID;
  return provider === "local" && model === STREAM_1_MINI_MODEL_ID ? "mini" : "other";
}

/** Only people without working cleanup get Stream-1 Mini as a fallback. */
export function stream1TryUsesFallback(group: Stream1TrialGroup): boolean {
  return group === "none";
}

/** Whether a catalog response lets the app offer Stream-1: a production row
 *  the backend lists in `available_ids` (pinned source or installed). */
export function stream1Available(res: {
  bundled?: readonly { id: string; source?: string }[];
  available_ids?: readonly string[];
}): boolean {
  const row = res.bundled?.find((m) => m.id === STREAM_1_MODEL_ID);
  return !!row && (row.source ?? "production") === "production" && (res.available_ids ?? []).includes(STREAM_1_MODEL_ID);
}
