"""Always-on segment splitting shared by the capture adapters."""
from __future__ import annotations

import numpy as np


def split_frames(frames: list[np.ndarray], offset: int) -> tuple[np.ndarray, list[np.ndarray]]:
    """Split captured blocks at ``offset`` samples from their start.

    Returns the owned segment before the offset and the blocks after it. The
    offset is clamped to the available audio, so a stale split yields an empty
    segment and never drops samples.
    """
    total = sum(block.size for block in frames)
    offset = min(max(int(offset), 0), total)
    if offset == 0:
        return np.empty(0, dtype=np.float32), list(frames)
    flat = frames[0] if len(frames) == 1 else np.concatenate(frames)
    segment = np.array(flat[:offset], dtype=np.float32, copy=True)
    rest = np.array(flat[offset:], dtype=np.float32, copy=True)
    return segment, ([rest] if rest.size else [])
