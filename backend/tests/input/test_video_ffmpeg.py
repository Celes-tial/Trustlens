"""ffprobe/ffmpeg command construction. No binary and no network."""

from __future__ import annotations

import json
import os

import pytest

from sourceroot.config import Settings
from sourceroot.inputs.video_services import (
    CommandResult,
    FFmpegVideoMediaService,
    VideoMediaError,
    probe_from_ffprobe_json,
)


def _runner(stdout: bytes, code: int = 0):
    seen: dict = {}

    def run(argv: list[str], timeout_s: float) -> CommandResult:
        seen["argv"] = list(argv)
        seen["timeout"] = timeout_s
        seen["during"] = os.path.isfile(argv[-1]) if argv[-1] != "pipe:1" else os.path.isfile(argv[argv.index("-i") + 1])
        return CommandResult(code, stdout, b"")

    return run, seen


def test_missing_ffprobe_fails_before_any_command():
    service = FFmpegVideoMediaService(Settings(), ffprobe="", ffmpeg="")
    with pytest.raises(VideoMediaError, match="not installed"):
        service.probe(b"\x00" * 16, container="mp4")


def test_probe_uses_an_argument_list_and_deletes_the_temp_file():
    body = {
        "format": {"duration": "12.5"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360, "avg_frame_rate": "25/1"},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }
    run, seen = _runner(json.dumps(body).encode())
    service = FFmpegVideoMediaService(Settings(video_probe_timeout_s=9), runner=run, ffprobe="ffprobe", ffmpeg="ffmpeg")
    probe = service.probe(b"ftyp-bytes", container="mp4")
    assert seen["argv"][:6] == ["ffprobe", "-v", "error", "-print_format", "json", "-show_format"]
    assert isinstance(seen["argv"], list)
    assert seen["timeout"] == 9
    assert seen["during"] is True
    assert not os.path.exists(seen["argv"][-1])
    assert probe.duration_s == 12.5
    assert probe.width == 640 and probe.height == 360
    assert probe.frame_rate == 25.0
    assert probe.video_codec == "h264" and probe.has_audio and probe.audio_codec == "aac"


def test_ffprobe_without_a_video_stream_is_rejected():
    with pytest.raises(VideoMediaError, match="no video stream"):
        probe_from_ffprobe_json({"streams": [{"codec_type": "audio"}]}, container="mp4")


def test_frame_extraction_is_bounded_and_keeps_only_pngs():
    png = b"\x89PNG\r\n\x1a\nrest"
    run, seen = _runner(png)
    service = FFmpegVideoMediaService(
        Settings(video_max_keyframes=1, video_frame_timeout_s=4),
        runner=run, ffprobe="ffprobe", ffmpeg="ffmpeg",
    )
    extracted = service.extract_keyframes(b"video", timestamps=[1.5, 9.0], container="webm")
    assert seen["argv"][0] == "ffmpeg"
    assert "-ss" in seen["argv"] and "1.500" in seen["argv"]
    assert "shell" not in seen["argv"]
    assert seen["timeout"] == 4
    assert not os.path.exists(seen["argv"][seen["argv"].index("-i") + 1])
    assert len(extracted.frames) == 1
    assert extracted.frames[0].timestamp_s == 1.5
    assert extracted.frames[0].image_bytes == png
