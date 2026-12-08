"""Import audio files as meetings into a dev data directory.

DEV ONLY. Gives you real meetings to work on without recording them live:
each file is decoded with ffmpeg to 16 kHz mono, written to the encrypted
meeting store as one capture channel (the other stays silent) and left in the
``recovering`` state. The next backend start (or history unlock) picks the
meetings up through the normal crash-recovery path: transcription from the
stored audio, the per-channel speaker pass and, when enabled, notes.

Usage (stop the dev backend first, then start it again afterwards):

    uv run python scripts/import_meeting_audio.py path/to/a.m4a path/to/b.wav
    uv run python scripts/import_meeting_audio.py --channel mic --title-prefix "Bench " *.m4a

Defaults to ``%LOCALAPPDATA%\\Whisperstream-dev``. Refuses the installed
app's data directory. Files whose title already exists are skipped, so a
rerun only adds what is missing.

# ============================================================================
# MEETING DATA - DO NOT LOG
# Titles, audio and transcripts stay out of output and logs; this script
# prints file names the developer passed in, counts and durations only.
# ============================================================================
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000
BLOCK_SECONDS = 60


def _default_data_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        return Path(local_app) / "Whisperstream-dev"
    return Path.home() / ".local" / "share" / "Whisperstream-dev"


def _installed_data_dir() -> Path | None:
    local_app = os.environ.get("LOCALAPPDATA", "")
    return (Path(local_app) / "Whisperstream").resolve() if local_app else None


def _decode_blocks(path: Path, ffmpeg: str):
    """Yield float32 mono 16 kHz blocks of ``path``."""
    proc = subprocess.Popen(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(path),
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"],
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    block_bytes = BLOCK_SECONDS * SAMPLE_RATE * 4
    try:
        while True:
            raw = proc.stdout.read(block_bytes)
            if not raw:
                break
            usable = len(raw) - len(raw) % 4
            if usable:
                yield np.frombuffer(raw[:usable], dtype=np.float32)
    finally:
        proc.stdout.close()
        if proc.wait() != 0:
            raise RuntimeError(f"ffmpeg could not decode {path.name}")


def _existing_titles(store) -> set[str]:
    titles: set[str] = set()
    before = None
    while True:
        page = store.list_meetings(before=before, limit=100)
        for item in page.get("items", []):
            titles.add(str(item.get("title") or ""))
        before = page.get("next_cursor")
        if not before:
            return titles


def _import_one(store, path: Path, title: str, channel: str, ffmpeg: str) -> tuple[str, int]:
    from whisperstream.meetings.segment_writer import CHANNELS, SegmentWriter, quantize

    row = CHANNELS.index(channel)
    created_at = int(path.stat().st_mtime * 1000)
    meeting_id = store.create_meeting(title=title, created_at=created_at, state="recording")
    try:
        writer = SegmentWriter(store, meeting_id)
        writer.open()
        for samples in _decode_blocks(path, ffmpeg):
            block = np.zeros((len(CHANNELS), samples.size), dtype=np.int16)
            block[row] = quantize(samples)
            writer.append(block)
        writer.finalize()
    except BaseException:
        store.delete_meeting(meeting_id)
        raise
    frames = writer.frames
    if frames <= 0:
        store.delete_meeting(meeting_id)
        raise RuntimeError(f"{path.name} has no audio")
    duration_ms = frames * 1000 // SAMPLE_RATE
    store.update_meeting(
        meeting_id,
        state="recovering",
        duration_ms=duration_ms,
        ended_at=created_at + duration_ms,
        audio_path=f"meetings/{meeting_id}",
    )
    return meeting_id, duration_ms


def main() -> int:
    parser = argparse.ArgumentParser(description="Import audio files as dev meetings.")
    parser.add_argument("files", nargs="+", type=Path, help="Audio files ffmpeg can read")
    parser.add_argument("--data-dir", type=Path, default=_default_data_dir(),
                        help="Target data directory (default: Whisperstream-dev)")
    parser.add_argument("--channel", choices=("computer", "mic"), default="computer",
                        help="Channel the audio is stored on (default: computer, like remote participants)")
    parser.add_argument("--title-prefix", default="", help="Prefix for meeting titles (title is the file stem)")
    args = parser.parse_args()

    data_dir = args.data_dir.expanduser().resolve()
    if data_dir == _installed_data_dir():
        print("Refusing to import into the installed app's data directory.", file=sys.stderr)
        return 2
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("ffmpeg is not on PATH.", file=sys.stderr)
        return 2
    missing = [f for f in args.files if not f.is_file()]
    if missing:
        print("Not found: " + ", ".join(str(f) for f in missing), file=sys.stderr)
        return 2

    os.environ["WHISPERSTREAM_DATA_DIR"] = str(data_dir)
    from whisperstream.transcript_store import TranscriptStore

    store = TranscriptStore()
    if not store.decryptable:
        print("History is locked or its key is unavailable in this data directory.", file=sys.stderr)
        return 1

    existing = _existing_titles(store)
    imported = 0
    for path in args.files:
        title = f"{args.title_prefix}{path.stem}"
        if title in existing:
            print(f"skip   {path.name} (already imported)")
            continue
        started = time.monotonic()
        _, duration_ms = _import_one(store, path, title, args.channel, ffmpeg)
        existing.add(title)
        imported += 1
        print(f"import {path.name}: {duration_ms / 60000:.1f} min audio in {time.monotonic() - started:.0f}s")

    print(f"{imported} meeting(s) imported to {data_dir}. Start the dev backend to process them.")
    if sys.platform == "win32":
        from whisperstream.meetings.diarizer_nemotron_windows import find_runtime

        if find_runtime() is None:
            print("Note: the speaker-label runtime is not staged in this checkout, so meetings "
                  "will finish without speakers. Run scripts/fetch_nemo_speech.py first.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
