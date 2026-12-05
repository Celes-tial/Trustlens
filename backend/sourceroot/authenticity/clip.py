"""Which part of a long video is sent for analysis, and cutting that part out.

``plan_window`` is pure. ``FFmpegClipExtractor`` runs ffmpeg with an argument list (never a shell), through
the same bounded command runner the video input uses, and is injectable so tests never start a process.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Callable, Protocol

from sourceroot.inputs.video_services import CommandResult, VideoMediaError, subprocess_runner

# AI or Not analyzes only a portion of a video longer than about 30 s and recommends 30 s segments, so a
# video is called "whole" only up to that length, and a longer one is cut to a window of that size.
DEFAULT_FULL_VIDEO_MAX_S = 30.0
DEFAULT_WINDOW_S = 30.0
CLIP_TIMEOUT_S = 90.0


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    full: bool                    # True only when the whole video is covered
    note: str | None = None       # why a segment was chosen the way it was (shown as a warning)


def plan_window(
    duration_s: float | None,
    claim_start_s: float | None,
    claim_end_s: float | None,
    *,
    full_max_s: float = DEFAULT_FULL_VIDEO_MAX_S,
    window_s: float = DEFAULT_WINDOW_S,
) -> Window:
    """Short video: all of it. Long video: ``window_s`` around the selected claim's timestamp, or the opening
    ``window_s`` when no timestamp is known. An unknown duration is never reported as a full analysis."""
    if duration_s is None or duration_s <= 0:
        return Window(0.0, 0.0, False, "the video length is unknown, so it cannot be called fully analyzed")
    if duration_s <= full_max_s:
        return Window(0.0, round(duration_s, 3), True)
    window = max(1.0, min(window_s, duration_s))
    if claim_start_s is None:
        return Window(0.0, round(window, 3), False,
                      f"no claim timestamp was available, so the first {window:.0f}s were analyzed")
    end_of_claim = claim_end_s if claim_end_s is not None and claim_end_s >= claim_start_s else claim_start_s
    middle = (claim_start_s + end_of_claim) / 2.0
    # A claim longer than the window is covered from its start; a short one is centred.
    start = claim_start_s if (end_of_claim - claim_start_s) >= window else middle - window / 2.0
    start = min(max(0.0, start), max(0.0, duration_s - window))
    return Window(round(start, 3), round(start + window, 3), False)


class ClipExtractor(Protocol):
    def extract(self, data: bytes, *, start_s: float, end_s: float, container: str) -> bytes: ...


class ClipError(RuntimeError):
    """The segment could not be cut. Fixed wording only."""


class FFmpegClipExtractor:
    """Re-encodes ``[start, end]`` of a video to a small mp4 (a bounded, deterministic-length clip)."""

    def __init__(
        self,
        *,
        ffmpeg: str | None = None,
        runner: Callable[[list[str], float], CommandResult] | None = None,
        timeout_s: float = CLIP_TIMEOUT_S,
        max_bytes: int = 50 * 1024 * 1024,
    ) -> None:
        self._ffmpeg = shutil.which("ffmpeg") if ffmpeg is None else ffmpeg
        self._run = runner or subprocess_runner
        self._timeout = timeout_s
        self._max_bytes = max_bytes

    def extract(self, data: bytes, *, start_s: float, end_s: float, container: str) -> bytes:
        if not self._ffmpeg:
            raise ClipError("ffmpeg is not installed")
        if end_s <= start_s:
            raise ClipError("the segment is empty")
        directory = tempfile.mkdtemp(prefix="trustlens-clip-")
        source = os.path.join(directory, f"in.{container}")
        target = os.path.join(directory, "out.mp4")
        try:
            with open(source, "wb") as handle:
                handle.write(data)
            argv = [
                self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-ss", f"{start_s:.3f}", "-t", f"{end_s - start_s:.3f}", "-i", source,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-c:a", "aac", "-movflags", "+faststart",
                target,
            ]
            try:
                result = self._run(argv, self._timeout)
            except VideoMediaError:
                raise ClipError("ffmpeg could not cut the segment") from None
            if result.returncode != 0 or not os.path.exists(target):
                raise ClipError("ffmpeg could not cut the segment")
            size = os.path.getsize(target)
            if size == 0 or size > self._max_bytes:
                raise ClipError("the cut segment was empty or too large")
            with open(target, "rb") as handle:
                return handle.read()
        except OSError:
            raise ClipError("the segment could not be written") from None
        finally:
            shutil.rmtree(directory, ignore_errors=True)
