"""AI or Not as a ``MediaAuthenticityProvider``. This is the only module that knows the vendor.

Endpoints (https://docs.aiornot.com):
  * video  POST /v2/video/sync   multipart ``video``;  ``only`` = ai_video, ai_voice, deepfake_video
  * image  POST /v2/image/sync   multipart ``image``;  ``only`` = ai_generated, deepfake
  * voice  POST /v1/reports/voice multipart ``file``

``only`` is ALWAYS sent for video and image, so a vendor default (the image endpoint defaults to several
paid reports) can never run something TrustLens did not ask for. The API key is held privately, goes only
into the Authorization header at send time, and is scrubbed from anything that could be shown.
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from sourceroot.authenticity.errors import (
    InvalidApiKey,
    MalformedResponse,
    MissingApiKey,
    ProviderTimeout,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
    TransportError,
    TransportTimeout,
    UnsupportedMedia,
)
from sourceroot.authenticity.models import (
    AI_SIGNAL,
    AI_SIGNAL_MIN_CONFIDENCE,
    DETECTED,
    HUMAN_SIGNAL,
    NOT_DETECTED,
    REPORT_DEEPFAKE,
    REPORT_VISUAL,
    REPORT_VOICE,
    UNAVAILABLE,
    UNKNOWN,
    ProviderReport,
)
from sourceroot.authenticity.provider import HttpRequest, HttpResponse, Transport, httpx_transport

BASE_URL = "https://api.aiornot.com"            # fixed on purpose: a configurable host could receive the key
VIDEO_PATH = "/v2/video/sync"
IMAGE_PATH = "/v2/image/sync"
VOICE_PATH = "/v1/reports/voice"
IMAGE_MAX_BYTES = 10 * 1024 * 1024               # the image endpoint's documented limit

# Bump when the way vendor reports are read changes: it is part of every cache key.
REPORT_VERSION = "video-v2.image-v2.voice-v1.r1"

VIDEO_REPORT_TYPES = {REPORT_VISUAL: "ai_video", REPORT_VOICE: "ai_voice", REPORT_DEEPFAKE: "deepfake_video"}
IMAGE_REPORT_TYPES = {REPORT_VISUAL: "ai_generated", REPORT_DEEPFAKE: "deepfake"}

# Words in an error body that mean "out of credits" rather than "bad key" or "slow down".
_QUOTA_WORDS = ("quota", "credit", "balance", "billing", "insufficient", "exhaust", "exceeded your", "plan limit")


def _content_type_for(kind: str, data: bytes, filename: str | None) -> str:
    if kind == "video":
        if data[4:8] == b"ftyp":
            return "video/quicktime" if data[8:12] in (b"qt  ", b"mov ") else "video/mp4"
        if data.startswith(b"\x1a\x45\xdf\xa3"):
            return "video/webm"
        return "video/mp4"
    if kind == "image":
        if data.startswith(b"\x89PNG"):
            return "image/png"
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return "image/webp"
        return "image/jpeg"
    return "audio/mp4" if data[4:8] == b"ftyp" else "audio/mpeg"


def _number(value: Any) -> float | None:
    """A real confidence in [0, 1], or None. Booleans and out-of-range numbers are not confidences."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if 0.0 <= number <= 1.0 else None


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _detection(entry: Any, warnings: list[str], label: str) -> tuple[str, float | None]:
    """``{"is_detected": bool, "confidence": 0..1}`` to (status, confidence). Never invents a confidence."""
    if not isinstance(entry, dict) or not isinstance(entry.get("is_detected"), bool):
        warnings.append(f"{label} report was not in the expected form")
        return UNKNOWN, None
    confidence = _number(entry.get("confidence"))
    if entry["is_detected"]:
        if confidence is None or confidence < AI_SIGNAL_MIN_CONFIDENCE:
            return UNKNOWN, confidence
        return AI_SIGNAL, confidence
    return HUMAN_SIGNAL, confidence


class AIOrNotProvider:
    """Calls AI or Not. ``transport`` is injectable so tests (and the offline suite) never touch the network."""

    name = "aiornot"

    def __init__(
        self,
        api_key: str | None,
        *,
        timeout_s: float = 120.0,
        transport: Transport | None = None,
        base_url: str = BASE_URL,
    ):
        self.__key = (api_key or "").strip() or None
        self.timeout_s = float(timeout_s)
        self._transport: Transport = transport or httpx_transport
        self._base = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"AIOrNotProvider(configured={self.is_configured()})"

    # -- interface -------------------------------------------------------------------------------------

    def is_configured(self) -> bool:
        return self.__key is not None

    def cache_identity(self) -> str:
        return f"{self.name}:{REPORT_VERSION}"

    def analyze_video(self, data: bytes, *, reports: Sequence[str], filename: str | None = None) -> ProviderReport:
        only = self._only(reports, VIDEO_REPORT_TYPES)
        body = self._post(VIDEO_PATH, "video", data, "video", filename or "video.mp4", [("only", o) for o in only])
        report = self._report(body)
        warnings: list[str] = []
        meta = report.get("meta") if isinstance(report.get("meta"), dict) else {}
        out = ProviderReport(provider=self.name, media_kind="video", warnings=warnings)
        asked = set(reports)
        if REPORT_VISUAL in asked:
            self._video_modality(out, report, meta, "ai_video", "video", "visual", warnings)
        if REPORT_VOICE in asked:
            self._video_modality(out, report, meta, "ai_voice", "audio", "audio", warnings)
        if REPORT_DEEPFAKE in asked:
            self._deepfake(out, report.get("deepfake_video"), warnings, video=True)
        out.duration_analyzed_s = _positive(meta.get("duration"))
        out.warnings = warnings
        return out

    def analyze_image(self, data: bytes, *, reports: Sequence[str], filename: str | None = None) -> ProviderReport:
        only = self._only(reports, IMAGE_REPORT_TYPES)
        if len(data) > IMAGE_MAX_BYTES:
            raise UnsupportedMedia("the image is larger than the provider accepts")
        body = self._post(IMAGE_PATH, "image", data, "image", filename or "image", [("only", o) for o in only])
        report = self._report(body)
        warnings: list[str] = []
        out = ProviderReport(provider=self.name, media_kind="image", warnings=warnings)
        asked = set(reports)
        if REPORT_VISUAL in asked:
            entry = report.get("ai_generated")
            if entry is None:
                out.missing.append(REPORT_VISUAL)
            else:
                out.visual_status, out.visual_confidence = self._image_verdict(entry, warnings)
        if REPORT_DEEPFAKE in asked:
            self._deepfake(out, report.get("deepfake"), warnings, video=False)
        return out

    def analyze_audio(self, data: bytes, *, reports: Sequence[str] = (), filename: str | None = None) -> ProviderReport:
        # The voice endpoint has one report and no ``only``: voice is the only thing it can run.
        body = self._post(VOICE_PATH, "audio", data, "file", filename or "audio", [])
        report = self._report(body)
        warnings: list[str] = []
        out = ProviderReport(provider=self.name, media_kind="audio", warnings=warnings)
        verdict = report.get("verdict")
        confidence = _number(report.get("confidence"))
        if verdict == "ai":
            out.audio_status = AI_SIGNAL if confidence is not None and confidence >= AI_SIGNAL_MIN_CONFIDENCE else UNKNOWN
        elif verdict == "human":
            out.audio_status = HUMAN_SIGNAL
        elif verdict is None:
            out.missing.append(REPORT_VOICE)
        else:
            out.audio_status = UNKNOWN
        out.audio_confidence = confidence if out.audio_status != UNAVAILABLE else None
        out.duration_analyzed_s = _positive(report.get("duration"))
        return out

    # -- request ---------------------------------------------------------------------------------------

    @staticmethod
    def _only(reports: Sequence[str], mapping: dict[str, str]) -> list[str]:
        only: list[str] = []
        for name in reports:
            mapped = mapping.get(name)
            if mapped is None:
                raise UnsupportedMedia("this report type is not available for this kind of media")
            if mapped not in only:
                only.append(mapped)
        if not only:
            raise UnsupportedMedia("no report type was requested")
        return only

    def _post(
        self, path: str, kind: str, data: bytes, field_name: str, filename: str, params: list[tuple[str, str]],
    ) -> bytes:
        key = self.__key
        if key is None:
            raise MissingApiKey()
        request = HttpRequest(
            method="POST",
            url=f"{self._base}{path}",
            params=params,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            files={field_name: (filename, data, _content_type_for(kind, data, filename))},
            timeout_s=self.timeout_s,
        )
        try:
            response = self._transport(request)
        except TransportTimeout:
            raise ProviderTimeout() from None
        except TransportError:
            raise ProviderUnavailable() from None
        except Exception:                                   # noqa: BLE001 - a transport bug is not shown or logged raw
            raise ProviderUnavailable() from None
        self._raise_for_status(response)
        return response.body

    def _raise_for_status(self, response: HttpResponse) -> None:
        status = response.status
        if 200 <= status < 300:
            return
        text = response.body[:2000].decode("utf-8", "replace").lower() if response.body else ""
        retry_after = self._retry_after(response)
        quota_words = any(word in text for word in _QUOTA_WORDS)
        if status == 401:
            raise InvalidApiKey(http_status=status)
        if status == 402:
            raise QuotaExhausted(http_status=status)
        if status == 403:
            raise (QuotaExhausted if quota_words else InvalidApiKey)(http_status=status)
        if status == 429:
            if quota_words:
                raise QuotaExhausted(http_status=status)
            raise RateLimited(http_status=status, retry_after_s=retry_after)
        if status in (408, 504):
            raise ProviderTimeout(http_status=status)
        if status in (400, 413, 415, 422):
            raise UnsupportedMedia(http_status=status)
        raise ProviderUnavailable(http_status=status)

    @staticmethod
    def _retry_after(response: HttpResponse) -> float | None:
        raw = response.headers.get("retry-after") if response.headers else None
        try:
            value = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None
        return value if value is not None and value >= 0 else None

    # -- response --------------------------------------------------------------------------------------

    @staticmethod
    def _report(body: bytes) -> dict[str, Any]:
        try:
            parsed = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeError, ValueError):
            raise MalformedResponse() from None
        report = parsed.get("report") if isinstance(parsed, dict) else None
        if not isinstance(report, dict):
            raise MalformedResponse()
        return report

    @staticmethod
    def _video_modality(
        out: ProviderReport, report: dict[str, Any], meta: dict[str, Any], key: str, meta_key: str,
        which: str, warnings: list[str],
    ) -> None:
        neutral = REPORT_VISUAL if which == "visual" else REPORT_VOICE
        processed = meta.get(meta_key)
        entry = report.get(key)
        if entry is None or (isinstance(processed, str) and processed != "processed"):
            out.missing.append(neutral)
            if isinstance(processed, str) and processed != "processed":
                warnings.append(f"the provider did not process the {which} track ({processed})")
            return
        status, confidence = _detection(entry, warnings, which)
        setattr(out, f"{which}_status", status)
        setattr(out, f"{which}_confidence", confidence)

    @staticmethod
    def _image_verdict(entry: Any, warnings: list[str]) -> tuple[str, float | None]:
        """The vendor's own ``verdict`` decides (its docs say it is more reliable than the raw score)."""
        if not isinstance(entry, dict):
            warnings.append("image report was not in the expected form")
            return UNKNOWN, None
        verdict = entry.get("verdict")
        ai = entry.get("ai") if isinstance(entry.get("ai"), dict) else {}
        human = entry.get("human") if isinstance(entry.get("human"), dict) else {}
        if verdict == "ai":
            confidence = _number(ai.get("confidence"))
            return (AI_SIGNAL, confidence) if confidence is not None else (UNKNOWN, None)
        if verdict == "human":
            return HUMAN_SIGNAL, _number(human.get("confidence"))
        if verdict is not None and verdict != "unknown":
            warnings.append("image verdict was not recognised")
        return UNKNOWN, None

    @staticmethod
    def _deepfake(out: ProviderReport, entry: Any, warnings: list[str], *, video: bool) -> None:
        if entry is None:
            out.deepfake_status = UNAVAILABLE
            out.missing.append(REPORT_DEEPFAKE)
            return
        if not isinstance(entry, dict) or not isinstance(entry.get("is_detected"), bool):
            out.deepfake_status = UNAVAILABLE
            warnings.append("deepfake report was not in the expected form")
            return
        if entry.get("no_faces_found") is True:
            out.deepfake_status = UNAVAILABLE
            warnings.append("the provider found no face to check for a deepfake")
            return
        out.deepfake_status = DETECTED if entry["is_detected"] else NOT_DETECTED
        out.deepfake_confidence = _number(entry.get("confidence"))
