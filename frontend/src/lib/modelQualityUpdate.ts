import { useCallback, useEffect, useState } from "react";
import { getSttStatus, type SttArtifactId, type SttQualityUpdate } from "./api/models";
import { errorType } from "./logCapture";

/** Persisted in `dismissed_offer_ids` once the user updates or chooses Not now. */
export const MODEL_QUALITY_UPDATE_ID = "quality-fix-cohere-transcribe-2";

const NAMES: Partial<Record<SttArtifactId, { full: string; short: string }>> = {
  "cohere-transcribe-2-int8": { full: "Cohere Transcribe 2", short: "Transcribe 2" },
  "cohere-transcribe-2-nano-int8": { full: "Cohere Transcribe 2 Nano", short: "Nano" },
};

export function qualityUpdateName(id: SttArtifactId): string {
  return NAMES[id]?.full ?? id;
}

export function formatDownloadSize(bytes: number): string {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e7) * 10} MB`;
}

/** The Home link. It names the model only when that isn't the selected one. */
export function qualityUpdateLinkLabel(
  updates: readonly SttQualityUpdate[],
  configuredId: SttArtifactId,
): string {
  if (updates.some((update) => update.id === configuredId)) return "Update available";
  return `Update available for ${updates.map((update) => NAMES[update.id]?.short ?? update.id).join(" and ")}`;
}

export interface ModelQualityUpdates {
  updates: SttQualityUpdate[];
  configuredId: SttArtifactId | null;
}

/** Installed models with corrected files. `null` until the first answer, so launch
 *  tours can wait for it; a failed read counts as none rather than blocking them. */
export function useModelQualityUpdates(enabled: boolean, revision: number) {
  const [state, setState] = useState<ModelQualityUpdates | null>(null);
  const refresh = useCallback(async () => {
    try {
      const status = await getSttStatus();
      setState({ updates: status.quality_updates ?? [], configuredId: status.configured_artifact_id });
    } catch (err) {
      console.warn(`[Stt] quality update check failed error_type=${errorType(err)}`);
      setState((current) => current ?? { updates: [], configuredId: null });
    }
  }, []);
  useEffect(() => {
    if (enabled) void refresh();
  }, [enabled, revision, refresh]);
  return { state, refresh };
}
