import type { Monitor } from "@tauri-apps/api/window";

/** Transparent room around the card for its shadow. */
export const CARD_PAD = 8;
/** Gap between the card and the edges of the usable screen. */
const EDGE_GAP = 16;

interface Point {
  x: number;
  y: number;
}

/** The monitor under the pointer. Windows shares one physical pixel space. On
 *  Mac the shared space is logical: tao scales the pointer by the primary
 *  display and each monitor by its own scale. */
export function monitorAt(
  monitors: Monitor[],
  cursor: Point,
  primaryScale: number,
  mac: boolean,
): Monitor | null {
  const point = mac ? { x: cursor.x / primaryScale, y: cursor.y / primaryScale } : cursor;
  return (
    monitors.find((monitor) => {
      const scale = mac ? monitor.scaleFactor || 1 : 1;
      const x = monitor.position.x / scale;
      const y = monitor.position.y / scale;
      return (
        point.x >= x && point.x < x + monitor.size.width / scale
        && point.y >= y && point.y < y + monitor.size.height / scale
      );
    }) ?? null
  );
}

/** Logical window bounds that put the card in the work area's bottom right. */
export function cardBounds(monitor: Monitor, cardWidth: number, cardHeight: number) {
  const scale = monitor.scaleFactor || 1;
  const area = monitor.workArea ?? { position: monitor.position, size: monitor.size };
  const width = cardWidth + CARD_PAD * 2;
  const height = cardHeight + CARD_PAD * 2;
  const gap = EDGE_GAP - CARD_PAD;
  return {
    x: (area.position.x + area.size.width) / scale - width - gap,
    y: (area.position.y + area.size.height) / scale - height - gap,
    width,
    height,
  };
}
