import { useEffect, useRef, useState } from "react";
import { cancelDownload, startSttQualityUpdate } from "../lib/api/models";
import { MODEL_QUALITY_UPDATE_ID, type ModelQualityUpdates } from "../lib/modelQualityUpdate";
import type { AppEvent } from "../lib/socket/events";
import { useSpotlightPopupGate } from "../lib/useSpotlightPopupGate";
import { ModelQualityUpdateDialog } from "./ModelQualityUpdateDialog";

interface Props {
  state: ModelQualityUpdates | null;
  /** The notice has not been answered yet. */
  due: boolean;
  gatesClear: boolean;
  /** Increments when the user opens the pop-up from Home. */
  openRequest: number;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onShow: () => void;
  onResolveOffer: (offerId: string) => void;
  /** An update ended; re-read which models are installed. */
  onSettled: () => void;
}

/** Opens the quality update once after an app update, and again only from Home.
 *  Once open it stays, because dictation continues during the download. */
export function ModelQualityUpdateHost({
  state, due, gatesClear, openRequest, subscribe, onShow, onResolveOffer, onSettled,
}: Props) {
  const [open, setOpen] = useState(false);
  const handledRequest = useRef(openRequest);
  const popupsClear = useSpotlightPopupGate(gatesClear && due && !open);

  useEffect(() => {
    if (!due || !gatesClear || !popupsClear) return;
    setOpen(true);
    onShow();
  }, [due, gatesClear, popupsClear, onShow]);

  useEffect(() => {
    if (handledRequest.current === openRequest) return;
    handledRequest.current = openRequest;
    setOpen(true);
  }, [openRequest]);

  if (!open || !state) return null;
  return (
    <ModelQualityUpdateDialog
      updates={state.updates}
      configuredId={state.configuredId}
      subscribe={subscribe}
      onStart={startSttQualityUpdate}
      onCancelDownload={cancelDownload}
      onSettled={onSettled}
      onClose={() => {
        setOpen(false);
        onResolveOffer(MODEL_QUALITY_UPDATE_ID);
      }}
    />
  );
}
