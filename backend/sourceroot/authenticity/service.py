"""Media authenticity orchestration: hash, cache, circuit, window, provider, result.

The order is fixed and the order is the point:

    media bytes -> SHA-256 -> authenticity cache lookup -> (miss only) circuit check -> provider call -> cache

A cache hit never reaches the provider, and never consults the circuit. The service never raises: every
failure becomes a typed ``MediaAuthenticityResult`` and the investigation carries on. It does not read the
claim, the evidence or the verdict, and nothing it returns is read by them.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from sourceroot.authenticity import errors
from sourceroot.authenticity.circuit import CircuitBreaker, shared_breaker
from sourceroot.authenticity.clip import (
    DEFAULT_FULL_VIDEO_MAX_S,
    DEFAULT_WINDOW_S,
    ClipExtractor,
    ClipError,
    FFmpegClipExtractor,
    Window,
    plan_window,
)
from sourceroot.authenticity.metrics import METRICS, AuthenticityMetrics
from sourceroot.authenticity.models import (
    DF_NOT_CHECKED,
    NOT_ASSESSED,
    REPORT_DEEPFAKE,
    REPORT_VISUAL,
    REPORT_VOICE,
    UNAVAILABLE,
    MediaAuthenticityResult,
    ProviderReport,
    assess,
    is_suspicious,
    summary_lines,
)
from sourceroot.authenticity.provider import MediaAuthenticityProvider
from sourceroot.cache.artifacts import ArtifactCache, stable_key
from sourceroot.pipeline.timing import log_timing
from sourceroot.services.blobstore import sha256_hex

# Bumped when how reports are combined or interpreted changes. Part of every cache key, with the provider's
# own report version, so either one invalidates what was stored.
AUTHENTICITY_PROCESSING_VERSION = "1"
NAMESPACE = "authenticity"
DEFAULT_CACHE_TTL_S = 7 * 24 * 3600
# The provider may analyze a little less than it was sent (it reports the time it tested).
_COVERAGE_SLACK_S = 1.5


@dataclass(frozen=True)
class MediaRequest:
    """One media file to check. Carries bytes lazily (a cache hit never reads them) and no user identity."""

    kind: str                                   # image | video | audio
    load_bytes: Callable[[], bytes]
    sha256: str | None = None                   # reuse the hash the input stage already computed
    container: str = "mp4"                      # video container, for cutting a segment
    duration_s: float | None = None
    has_audio: bool | None = None               # video only; False means no voice report is asked for
    claim_start_s: float | None = None          # the selected claim's timestamp, for long videos
    claim_end_s: float | None = None
    request_deepfake: bool = False              # an explicit user request (never set automatically)


class FaceDetector(Protocol):
    def has_face(self, data: bytes, kind: str) -> bool | None:
        """True / False when known, None when this deployment cannot tell."""
        ...


class NullFaceDetector:
    """No face detector is installed. Face presence is unknown, so a deepfake check is never run."""

    def has_face(self, data: bytes, kind: str) -> bool | None:
        return None


class MediaAuthenticityService:
    def __init__(
        self,
        provider: MediaAuthenticityProvider,
        *,
        cache: ArtifactCache | None = None,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
        enabled: bool = True,
        deepfake_enabled: bool = False,
        breaker: CircuitBreaker | None = None,
        metrics: AuthenticityMetrics | None = None,
        clip_extractor: ClipExtractor | None = None,
        face_detector: FaceDetector | None = None,
        full_video_max_s: float = DEFAULT_FULL_VIDEO_MAX_S,
        window_s: float = DEFAULT_WINDOW_S,
    ) -> None:
        self.provider = provider
        self.cache = cache
        self.cache_ttl_s = float(cache_ttl_s)
        self.enabled = bool(enabled)
        self.deepfake_enabled = bool(deepfake_enabled)
        self.breaker = breaker or shared_breaker(provider.name)
        self.metrics = metrics or METRICS
        self.clips: ClipExtractor = clip_extractor or FFmpegClipExtractor()
        self.faces: FaceDetector = face_detector or NullFaceDetector()
        self.full_video_max_s = float(full_video_max_s)
        self.window_s = float(window_s)

    # -- entry point -----------------------------------------------------------------------------------

    def analyze(self, request: MediaRequest) -> MediaAuthenticityResult | None:
        """The result, or None when the feature is off. Never raises."""
        if not self.enabled:
            return None
        started = time.perf_counter()
        try:
            result = self._analyze(request)
        except Exception:                                    # noqa: BLE001 - authenticity never fails a run
            result = self._failure(request.kind, errors.ProviderUnavailable(), [])
        result.summary = summary_lines(result)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.metrics.add("authenticity_total_ms", elapsed_ms)
        self._log(result, elapsed_ms)
        return result

    # -- the flow --------------------------------------------------------------------------------------

    def _analyze(self, request: MediaRequest) -> MediaAuthenticityResult:
        kind = request.kind
        if kind not in ("image", "video", "audio"):
            return self._failure("video", errors.UnsupportedMedia(), [])
        raw = _Once(request.load_bytes)
        digest = request.sha256 or sha256_hex(raw())
        window = self._window(request) if kind == "video" else None
        reports = self._base_reports(request)
        warnings: list[str] = []
        if kind == "video" and request.has_audio is False:
            warnings.append("the video has no audio track, so no voice check was requested")
        if window is not None and window.note:
            warnings.append(window.note)

        payload = _Once(lambda: self._payload(request, raw, window))
        deepfake_with_base = False
        face_checked = False
        if self.deepfake_enabled and request.request_deepfake:
            face_checked = True
            if self._face(raw, kind) is True:
                deepfake_with_base = True
                reports = [*reports, REPORT_DEEPFAKE]
            else:
                warnings.append("a deepfake check was requested but no face could be confirmed, so it was not run")

        try:
            base, cached = self._report(kind, digest, window, reports, payload)
        except errors.AuthenticityError as exc:
            return self._failure(kind, exc, reports, warnings=warnings, window=window)

        result = self._build(request, base, cached, window, reports, warnings)

        # The deterministic policy: a deepfake check only when enabled, a face is confirmed, and the signals
        # themselves look suspicious. It never reads the claim or the verdict.
        if (
            self.deepfake_enabled and not deepfake_with_base and not face_checked
            and result.status in (errors.COMPLETED, errors.PARTIAL)
            and is_suspicious(kind, result.visual_status, result.audio_status, result.assessment)
            and self._face(raw, kind) is True
        ):
            try:
                extra, extra_cached = self._report(kind, digest, window, [REPORT_DEEPFAKE], payload)
            except errors.AuthenticityError as exc:
                result.deepfake_status = UNAVAILABLE
                result.warnings.append(f"the deepfake check could not run ({exc.reason})")
            else:
                result.deepfake_status = extra.deepfake_status
                result.deepfake_confidence = extra.deepfake_confidence
                result.warnings.extend(extra.warnings)
                result.reports_requested = [*result.reports_requested, REPORT_DEEPFAKE]
                result.cached = result.cached and extra_cached
                result.assessment = assess(kind, result.visual_status, result.audio_status, result.deepfake_status)
        result.warnings = _unique(result.warnings)
        return result

    # -- planning --------------------------------------------------------------------------------------

    @staticmethod
    def _base_reports(request: MediaRequest) -> list[str]:
        """The cheapest request that answers the question. Video: one call for picture and voice together."""
        if request.kind == "image":
            return [REPORT_VISUAL]
        if request.kind == "audio":
            return [REPORT_VOICE]
        return [REPORT_VISUAL] if request.has_audio is False else [REPORT_VISUAL, REPORT_VOICE]

    def _window(self, request: MediaRequest) -> Window:
        return plan_window(
            request.duration_s, request.claim_start_s, request.claim_end_s,
            full_max_s=self.full_video_max_s, window_s=self.window_s,
        )

    def _payload(self, request: MediaRequest, raw: "_Once", window: Window | None) -> bytes:
        """The bytes to send: the file itself, or for a long video the bounded segment."""
        if request.kind != "video" or window is None or window.full or window.end <= window.start:
            return raw()
        try:
            return self.clips.extract(raw(), start_s=window.start, end_s=window.end, container=request.container)
        except ClipError:
            raise errors.ClipFailed() from None

    def _face(self, raw: "_Once", kind: str) -> bool | None:
        try:
            return self.faces.has_face(raw(), kind)
        except Exception:                                    # noqa: BLE001
            return None

    # -- cache + provider ------------------------------------------------------------------------------

    def _key(self, kind: str, digest: str, window: Window | None, reports: list[str]) -> str:
        span = "-" if window is None else f"{window.start:.3f}:{window.end:.3f}:{int(window.full)}"
        return stable_key(
            NAMESPACE, AUTHENTICITY_PROCESSING_VERSION, self.provider.cache_identity(), kind, digest,
            ",".join(sorted(reports)), span,
        )

    def _report(
        self, kind: str, digest: str, window: Window | None, reports: list[str], payload: "_Once",
    ) -> tuple[ProviderReport, bool]:
        """Cache first. Only a miss may reach the provider, and only when the circuit allows it."""
        key = self._key(kind, digest, window, reports)
        if self.cache is not None:
            stored = self.cache.get(NAMESPACE, key)
            if stored is not None:
                try:
                    report = ProviderReport.model_validate(stored)
                except Exception:                            # noqa: BLE001 - an unreadable entry is a miss
                    report = None
                if report is not None:
                    self.metrics.add("authenticity_cache_hits")
                    return report, True
        self.metrics.add("authenticity_cache_misses")

        if not self.provider.is_configured():
            raise errors.MissingApiKey()
        allowed, status, reason = self.breaker.allow()
        if not allowed:
            raise _circuit_error(status, reason)

        try:
            data = payload()
        except errors.AuthenticityError as exc:
            self.breaker.record_failure(exc)                  # releases a half-open trial; not a health failure
            raise
        self.metrics.add("authenticity_api_calls")
        self.metrics.add("authenticity_reports_requested", len(reports))
        try:
            report = self._call(kind, data, reports)
        except errors.AuthenticityError as exc:
            self._count_error(exc)
            self.breaker.record_failure(exc)
            raise
        except Exception:                                    # noqa: BLE001 - a provider bug is not shown raw
            exc = errors.ProviderUnavailable()
            self._count_error(exc)
            self.breaker.record_failure(exc)
            raise exc from None
        self.breaker.record_success()
        if kind == "video" and window is not None:
            self.metrics.add("authenticity_video_seconds_analyzed", _analyzed_seconds(window, report))
        if self.cache is not None and not report.missing:
            self.cache.put(NAMESPACE, key, report.model_dump(), ttl_s=self.cache_ttl_s)
        return report, False

    def _call(self, kind: str, data: bytes, reports: list[str]) -> ProviderReport:
        if kind == "video":
            return self.provider.analyze_video(data, reports=reports)
        if kind == "image":
            return self.provider.analyze_image(data, reports=reports)
        return self.provider.analyze_audio(data, reports=reports)

    def _count_error(self, exc: errors.AuthenticityError) -> None:
        if exc.status == errors.TIMEOUT:
            self.metrics.add("authenticity_timeout_count")
        elif exc.status == errors.QUOTA_EXHAUSTED:
            self.metrics.add("authenticity_quota_errors")
        elif exc.status == errors.RATE_LIMITED:
            self.metrics.add("authenticity_rate_limit_errors")

    # -- results ---------------------------------------------------------------------------------------

    def _build(
        self, request: MediaRequest, report: ProviderReport, cached: bool, window: Window | None,
        reports: list[str], warnings: list[str],
    ) -> MediaAuthenticityResult:
        kind = request.kind
        base_asked = [name for name in reports if name != REPORT_DEEPFAKE]
        usable = [name for name in base_asked if name not in report.missing]
        if not usable:
            return self._failure(kind, errors.MalformedResponse(), reports, warnings=[*warnings, *report.warnings],
                                 window=window)
        status, reason = errors.COMPLETED, None
        if report.missing:
            status, reason = errors.PARTIAL, errors.PARTIAL_RESPONSE
            warnings = [*warnings, "the provider answered only part of what was asked: "
                        + ", ".join(sorted(report.missing))]
        visual, audio, deepfake = report.visual_status, report.audio_status, report.deepfake_status
        if REPORT_DEEPFAKE not in reports:
            deepfake = DF_NOT_CHECKED
        start, end, full, coverage_warnings = self._coverage(request, window, report)
        return MediaAuthenticityResult(
            provider=self.provider.name,
            status=status,
            assessment=assess(kind, visual, audio, deepfake),
            media_kind=kind,  # type: ignore[arg-type]
            visual_status=visual if kind != "audio" else UNAVAILABLE,
            visual_confidence=report.visual_confidence if kind != "audio" else None,
            audio_status=audio if kind != "image" else UNAVAILABLE,
            audio_confidence=report.audio_confidence if kind != "image" else None,
            deepfake_status=deepfake,
            deepfake_confidence=report.deepfake_confidence if deepfake != DF_NOT_CHECKED else None,
            cached=cached,
            full_media_analyzed=full,
            analyzed_start=start,
            analyzed_end=end,
            reports_requested=list(reports),
            reason=reason,
            warnings=_unique([*warnings, *report.warnings, *coverage_warnings]),
        )

    def _failure(
        self, kind: str, exc: errors.AuthenticityError, reports: list[str], *,
        warnings: list[str] | None = None, window: Window | None = None,
    ) -> MediaAuthenticityResult:
        return failed_result(self.provider.name, kind, exc, reports=reports, warnings=warnings)

    @staticmethod
    def _coverage(
        request: MediaRequest, window: Window | None, report: ProviderReport,
    ) -> tuple[float | None, float | None, bool, list[str]]:
        """What was really analyzed. The whole media is claimed only when the whole media was sent AND the
        provider did not say it tested less."""
        warnings: list[str] = []
        tested = report.duration_analyzed_s
        if request.kind == "image":
            return None, None, True, warnings
        if request.kind == "audio":
            total = request.duration_s
            full = tested is None or total is None or tested >= total - _COVERAGE_SLACK_S
            if not full:
                warnings.append("the provider analyzed only part of the audio")
            return 0.0, (tested if tested is not None else total), full, warnings
        assert window is not None
        if window.end <= window.start:                         # unknown length: nothing can be called full
            return 0.0, tested, False, warnings
        length = window.end - window.start
        covered = min(length, tested) if tested is not None else length
        full = window.full and covered >= length - _COVERAGE_SLACK_S
        if tested is not None and tested < length - _COVERAGE_SLACK_S:
            warnings.append(f"the provider analyzed only {tested:.0f}s of the {length:.0f}s sent")
        return window.start, round(window.start + covered, 3), full, warnings

    # -- logging ---------------------------------------------------------------------------------------

    def _log(self, result: MediaAuthenticityResult, elapsed_ms: float) -> None:
        try:
            log_timing(
                "media_authenticity",
                provider=result.provider,
                media_kind=result.media_kind,
                status=result.status,
                assessment=result.assessment,
                reason=result.reason,
                cached=result.cached,
                reports=",".join(result.reports_requested),
                full_media_analyzed=result.full_media_analyzed,
                analyzed_start=result.analyzed_start,
                analyzed_end=result.analyzed_end,
                total_ms=round(elapsed_ms, 1),
                circuit=self.breaker.state,
            )
        except Exception:                                    # noqa: BLE001
            return


class _Once:
    """Calls a loader at most once. Bytes are read only when something needs them."""

    def __init__(self, loader: Callable[[], Any]) -> None:
        self._loader = loader
        self._done = False
        self._value: Any = None

    def __call__(self) -> Any:
        if not self._done:
            self._value = self._loader()
            self._done = True
        return self._value


def failed_result(
    provider: str, kind: str, exc: errors.AuthenticityError, *,
    reports: list[str] | None = None, warnings: list[str] | None = None,
) -> MediaAuthenticityResult:
    """A typed "could not be checked" result. Carries the state and a fixed-wording warning, nothing else."""
    result = MediaAuthenticityResult(
        provider=provider,
        status=exc.status,
        assessment=NOT_ASSESSED,
        media_kind=kind if kind in ("image", "video", "audio") else "video",  # type: ignore[arg-type]
        full_media_analyzed=False,
        reports_requested=list(reports or []),
        reason=exc.reason,
        warnings=_unique([*(warnings or []), _safe_message(exc)]),
    )
    result.summary = summary_lines(result)
    return result


def _circuit_error(status: str | None, reason: str | None) -> errors.AuthenticityError:
    """The state that opened the circuit, so the report says "quota exhausted", not just "unavailable"."""
    mapping = {
        errors.QUOTA_EXHAUSTED: errors.QuotaExhausted,
        errors.RATE_LIMITED: errors.RateLimited,
        errors.TIMEOUT: errors.ProviderTimeout,
    }
    exc = mapping.get(status or "", errors.ProviderUnavailable)()
    exc.reason = errors.CIRCUIT_OPEN
    return exc


def _analyzed_seconds(window: Window, report: ProviderReport) -> float:
    length = max(0.0, window.end - window.start)
    return min(length, report.duration_analyzed_s) if report.duration_analyzed_s is not None else length


def _safe_message(exc: errors.AuthenticityError) -> str:
    return f"{exc.status}: {exc.reason}" if exc.reason else exc.status


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen
