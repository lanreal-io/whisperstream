import { useState } from "react";
import { type LocalModel, formatModelSizeShort } from "./localModels";
import { AUTO_BENCHMARK_MODEL_ID } from "../../lib/localModels";

/** Snapshot benchmark target and failure route when the flow opens. */
export function useBenchmarkFlow({ localBundledModels, currentLocalModelId, availableLocalModelIds, verdicts, isLockdown, provider }: {
  localBundledModels: LocalModel[];
  currentLocalModelId: string;
  availableLocalModelIds: string[];
  /** config.enhancement_local_gpu_verdicts. Empty = no local check has ever
   *  produced a verdict, which makes a Stream-1 Mini check a first setup. */
  verdicts: Record<string, string> | undefined;
  isLockdown: boolean;
  provider: string;
}) {
  // ---- Benchmark flow state (local-gpu-benchmark Task 3.3) ----
  // BenchmarkFlow is the single evolving modal that replaces the old
  // EnableLocalConfirmDialog seat. It mounts when the user enables AI
  // Enhancement while provider=local AND (the GGUF is not on disk OR the GPU
  // verdict has not been run yet), opening at the "intro" phase. The slow-result
  // "Check again" link reopens it at "prefilter" (skip the intro). The toggle
  // stays visually off the entire time — enhancement_enabled is only flipped
  // true inside the SINGLE combined patch the onVerdict handler issues.
  // `failureFallback` is snapshotted from the provider AT FLOW-OPEN so the
  // failure card + verdict routing know whether to push Gemini (ordinary local),
  // stay on the user's existing cloud provider, or stay local in Lockdown.
  const [benchmarkFlow, setBenchmarkFlow] = useState<
    null | {
      start: "intro" | "prefilter";
      mode: "setup" | "recheck";
      failureFallback: "gemini" | "current" | "local";
      // "auto" = the first-setup check of Stream-1 Mini (the intro reads "Set
      // up local enhancement"). Every other check measures the chosen model
      // manually.
      benchMode?: "auto" | "manual";
      benchModelId?: string;
      // Stream-1 Mini, checked when the chosen model is not fast enough.
      fallbackModelId?: string;
      applyModelOnSuccess?: boolean;
    }
  >(null);
  /** Open the shared bench flow for the chosen model (`modelId`, default the
   *  stored selection). One flow serves every model: Stream-1 Mini alone, or
   *  any other managed model with Mini as its fallback. `keepSetup` checks the
   *  chosen model alone and keeps the current setup when it fails (for people
   *  whose cleanup already works). Returns false when no managed model can be
   *  checked. */
  const openBenchmarkFlow = (
    start: "intro" | "prefilter",
    mode: "setup" | "recheck" = "setup",
    modelId?: string,
    { keepSetup = false }: { keepSetup?: boolean } = {},
  ) => {
    const targetId = modelId ?? currentLocalModelId;
    const selectedModel = localBundledModels.find((model) => model.id === targetId);
    // Development candidates are activated as developer-owned artifacts and
    // intentionally cannot enter the managed production benchmark/download
    // path.
    if (selectedModel?.source === "candidate") {
      if (mode === "recheck" || modelId) return false;
    }

    const availableManagedModels = localBundledModels.filter(
      (model) =>
        model.source !== "candidate"
        && model.selectable !== false
        && model.downloadable !== false
        && availableLocalModelIds.includes(model.id),
    );
    const failureFallback = isLockdown
      ? "local"
      : keepSetup
        ? "current"
        : (provider || "local") === "local"
        ? "gemini"
        : "current";

    // The user's own choice is checked, never silently swapped for Mini.
    const benchmarkModel =
      availableManagedModels.find((model) => model.id === targetId)
      ?? (modelId ? undefined : availableManagedModels[0]);
    if (!benchmarkModel) return false;
    const benchModelId = benchmarkModel.id;
    const miniAvailable = availableManagedModels.some(
      (model) => model.id === AUTO_BENCHMARK_MODEL_ID,
    );

    // First setup of Mini keeps its own intro copy.
    const firstSetup =
      mode === "setup"
      && benchModelId === AUTO_BENCHMARK_MODEL_ID
      && Object.keys(verdicts ?? {}).length === 0;
    setBenchmarkFlow({
      start,
      mode,
      failureFallback,
      benchMode: firstSetup ? "auto" : "manual",
      benchModelId,
      // A hardware recheck re-measures the current model only.
      fallbackModelId:
        mode === "setup" && !keepSetup && benchModelId !== AUTO_BENCHMARK_MODEL_ID && miniAvailable
          ? AUTO_BENCHMARK_MODEL_ID
          : undefined,
      applyModelOnSuccess: mode === "setup" || benchModelId !== currentLocalModelId,
    });
    return true;
  };

  return { benchmarkFlow, setBenchmarkFlow, openBenchmarkFlow };
}

/** Size shown on the speed-check intro: the total of the files the check will
 *  download (the chosen model and its fallback, when not on disk yet). When
 *  both are present, the chosen model's own size. Undefined = unknown. */
export function benchmarkDownloadSize(
  models: readonly Pick<LocalModel, "id" | "disk_mb">[],
  installedIds: readonly string[],
  benchModelId: string | undefined,
  fallbackModelId: string | undefined,
): string | undefined {
  const sizeOf = (id: string | undefined) =>
    models.find((model) => model.id === id)?.disk_mb ?? 0;
  const pending = [benchModelId, fallbackModelId].filter(
    (id): id is string => !!id && !installedIds.includes(id),
  );
  const mb = pending.length > 0
    ? pending.reduce((sum, id) => sum + sizeOf(id), 0)
    : sizeOf(benchModelId);
  return mb > 0 ? formatModelSizeShort(mb) : undefined;
}
