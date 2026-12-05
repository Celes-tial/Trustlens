"""The security gateway: the one place that turns an input and its extracted content into a ``SecurityAssessment``.

    submitted input
        |  preflight()      BEFORE any fetch or parse: URL shape + SSRF policy, file magic bytes. May BLOCK.
        v
    normal TrustLens extraction (existing adapters; the existing fetcher validates every redirect hop)
        |  assess()         AFTER extraction: links, redirect chain, QR codes, file findings, scam wording,
        v                   identity vs domain, prompt-injection text, and (only when warranted) a security evidence search
    SecurityAssessment      its own report section; claim verification, media authenticity and social recovery
                            neither feed it nor read it

Only continuing that would itself create technical risk blocks (a private or metadata destination, a program arriving as
a document). Everything else, including a look-alike domain, a crypto giveaway, a suspicious QR code or a credential
request, is a warning: the user still gets the explanation and the investigation carries on.

No URL found anywhere in the content is ever opened here. Analysis is of text.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

from sourceroot.security.aggregate import RiskPolicy, aggregate
from sourceroot.security.brands import BRANDS
from sourceroot.security.evidence import SecurityEvidenceSearch, plan_from
from sourceroot.security.explain import action_for, build_summary, headline_for, kind_of, why_lines
from sourceroot.security.files import analyze_file
from sourceroot.security.metrics import METRICS, SecurityMetrics
from sourceroot.security.models import (
    Category,
    FileFinding,
    QrAnalysis,
    RedirectAnalysis,
    RiskLevel,
    ScamAnalysis,
    SecurityAssessment,
    SecurityEvidence,
    SecuritySignal,
    SecurityStatus,
    UrlAnalysis,
    make_signal,
    unavailable,
)
from sourceroot.security.prompt_injection import scan_sources
from sourceroot.security.qr import DEFAULT_MAX_CODES, analyze_qr, qr_signals
from sourceroot.security.redirect import analyze_redirects
from sourceroot.security.scam import TextSegment, analyze_text
from sourceroot.security.url import MAX_URLS, analyze_url
from sourceroot.services.urlsafe import canonical_url

_POLICY_BLOCK_REASONS = frozenset({"private_ip", "blocked_host", "credentials", "scheme"})
_FILE_INPUTS = {"image": "image", "document": "document", "video": "video"}
_HEAD_BYTES = {"image": 32 * 1024 * 1024, "document": 8 * 1024 * 1024, "video": 64 * 1024}
_INJECTION_SOURCES = {"post_text": "post", "image_text": "ocr", "video_text": "ocr"}


@dataclass
class Preflight:
    """What was learned about the submission before anything was fetched or parsed."""

    url: UrlAnalysis | None = None
    file: FileFinding | None = None
    blocked: SecurityAssessment | None = None


def _read(artifact: Any, limit: int) -> tuple[bytes | None, int | None]:
    """(bytes up to ``limit``, total size). Never raises; None when there is nothing readable."""
    try:
        if artifact.payload is not None:
            return bytes(artifact.payload[:limit]), len(artifact.payload)
        if artifact.blob_path:
            size = os.path.getsize(artifact.blob_path)
            with open(artifact.blob_path, "rb") as handle:
                return handle.read(limit), size
    except OSError:
        return None, None
    return None, None


def _humanize_block(signals: list[SecuritySignal], reason: str) -> str:
    codes = {s.code for s in signals}
    if "METADATA_IP_DESTINATION" in codes:
        return "the destination is a cloud instance-metadata address"
    if "PRIVATE_NETWORK_DESTINATION" in codes:
        return "the destination is a private, local or internal network address"
    if "EXECUTABLE_AS_DOCUMENT" in codes:
        return "the file is a program, not a document, image or video"
    if "DANGEROUS_URI_SCHEME" in codes:
        return "the link would run code or read local data instead of opening a page"
    return {
        "credentials": "the link carries a username or password",
        "scheme": "only http and https links are fetched",
    }.get(reason, "the destination is not allowed by the security policy")


class SecurityGateway:
    def __init__(
        self, settings: Any | None = None, *, evidence: SecurityEvidenceSearch | None = None,
        metrics: SecurityMetrics | None = None, policy: RiskPolicy | None = None,
    ) -> None:
        self.settings = settings
        self.evidence = evidence
        self.metrics = metrics or METRICS
        self.policy = policy or RiskPolicy.from_settings(settings)

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "security_enabled", True))

    # -- before anything is fetched or parsed ---------------------------------------------------------------------------

    def preflight(self, artifact: Any) -> Preflight:
        """Cheap, offline, never raises. ``blocked`` is set only when continuing would itself create technical risk."""
        result = Preflight()
        if not self.enabled:
            return result
        try:
            kind = artifact.input_type.value
            if kind == "url" and artifact.source_url:
                analysis = analyze_url(artifact.source_url, origin="shared_url")
                result.url = analysis
                if analysis.blocked and analysis.block_reason in _POLICY_BLOCK_REASONS:
                    result.blocked = self.blocked_assessment(
                        [*analysis.signals], reason=analysis.block_reason, urls=[analysis],
                    )
            elif kind in _FILE_INPUTS:
                expected = _FILE_INPUTS[kind]
                data, total = _read(artifact, _HEAD_BYTES[expected])
                if data:
                    complete = total is not None and len(data) >= total
                    finding = analyze_file(
                        data, filename=artifact.filename, declared_mime=artifact.mime_type, expected=expected,  # type: ignore[arg-type]
                        max_bytes=int(getattr(self.settings, "api_max_upload_bytes", 0) or 0) or None if expected == "image" else None,
                        max_pixels=int(getattr(self.settings, "security_max_image_pixels", 25_000_000)),
                        total_size=total, complete=complete,
                    )
                    result.file = finding
                    if finding.blocked:
                        result.blocked = self.blocked_assessment(finding.signals, reason="file", file=finding)
        except Exception:                                                    # noqa: BLE001 - never fail an input for this
            return Preflight()
        if result.blocked is not None:
            self.metrics.add("security_blocked")
            if result.url is not None:
                self.metrics.add("security_ssrf_blocks")
            if result.file is not None and any(s.code == "EXECUTABLE_AS_DOCUMENT" for s in result.file.signals):
                self.metrics.add("security_file_mismatches")
        return result

    def blocked_assessment(
        self, signals: list[SecuritySignal], *, reason: str, urls: list[UrlAnalysis] | None = None,
        file: FileFinding | None = None, redirect: RedirectAnalysis | None = None,
    ) -> SecurityAssessment:
        """The result for an input that is not processed further. Nothing was fetched, opened or parsed."""
        outcome = aggregate(signals, blocked=True, policy=self.policy)
        reason_text = _humanize_block(signals, reason)
        assessment = SecurityAssessment(
            status=outcome.status, risk_level=outcome.risk, confidence=outcome.confidence,
            headline=headline_for(outcome.status, outcome.risk, signals, "review"),
            why=[reason_text[0].upper() + reason_text[1:]], recommended_action=action_for(outcome.status, "review"),
            signals=signals, technical_signals=[s.code for s in signals], url_analysis=list(urls or []),
            redirect_analysis=redirect, file_analysis=file, blocked=True, blocked_reason=reason_text,
            aggregation=outcome.aggregation,
        )
        assessment.summary = [
            f"{assessment.headline}: {reason_text}.", "Recommended action: " + assessment.recommended_action,
            "Nothing was fetched, opened or run.",
        ]
        return assessment

    def blocked_from_fetch(self, artifact: Any, fetch: Any) -> SecurityAssessment | None:
        """A fetch the existing validator refused on a hop (not the first URL): explain it, with the hop and the reason."""
        if not self.enabled or fetch is None or getattr(fetch, "reason_code", None) != "source_fetch_failed:ssrf_blocked":
            return None
        redirect = analyze_redirects(
            artifact.source_url or "", list(fetch.redirect_chain or []), final_url=fetch.final_url,
            blocked_url=fetch.blocked_url, reason_code=fetch.reason_code, error=fetch.error,
        )
        shared = analyze_url(artifact.source_url or "", origin="shared_url")
        signals = [*shared.signals, *((redirect.signals) if redirect else [])]
        self.metrics.add("security_blocked")
        self.metrics.add("security_redirect_blocks" if (fetch.redirect_chain) else "security_ssrf_blocks")
        blocked_url = analyze_url(fetch.blocked_url, origin="redirect") if fetch.blocked_url else None
        if blocked_url is not None:
            signals.extend(s for s in blocked_url.signals if s.code in {"PRIVATE_NETWORK_DESTINATION", "METADATA_IP_DESTINATION"})
        if not any(s.code in {"PRIVATE_NETWORK_DESTINATION", "METADATA_IP_DESTINATION", "REDIRECT_TO_BLOCKED_DESTINATION"} for s in signals):
            signals.append(make_signal("PRIVATE_NETWORK_DESTINATION", source="redirect", detail="the destination resolves to a non-public address"))
        return self.blocked_assessment(signals, reason="private_ip", urls=[shared], redirect=redirect)

    # -- after extraction ------------------------------------------------------------------------------------------------

    def assess(self, content: Any, *, preflight: Preflight | None = None) -> SecurityAssessment | None:
        """None when the gateway is disabled. Never raises: an internal error is an UNAVAILABLE assessment."""
        if not self.enabled:
            return None
        started = time.perf_counter()
        try:
            assessment = self._assess(content, preflight)
        except Exception as exc:                                             # noqa: BLE001
            assessment = unavailable(f"the security analysis failed ({type(exc).__name__})")
        elapsed = (time.perf_counter() - started) * 1000.0
        self._count(assessment, elapsed)
        return assessment

    def _assess(self, content: Any, preflight: Preflight | None) -> SecurityAssessment:
        meta = content.metadata or {}
        input_kind = content.input_type.value
        signals: list[SecuritySignal] = []
        limits: list[str] = []
        warnings: list[str] = []

        # ---- URLs: the shared address, then every link the content carries. Analysed as text, never opened. ----
        wanted: list[tuple[str, str]] = []
        if content.source_url:
            wanted.append(("shared_url", content.source_url))
        social = meta.get("social_source") if isinstance(meta.get("social_source"), dict) else None
        if input_kind == "url" and content.final_url and content.final_url != content.source_url:
            wanted.append(("shared_url", content.final_url))
        qr_payloads = [str(p) for p in (meta.get("qr_payloads") or [])]
        qr_urls = {canonical_url(u) or u for p in qr_payloads for u in _urls_in(p)}
        post_links = {canonical_url(u) or u for u in (social or {}).get("links", []) if isinstance(u, str)}
        for url in content.extracted_urls or []:
            key = canonical_url(url) or url
            if key in qr_urls:
                continue
            wanted.append(("post_link" if key in post_links else "text_link", url))
        url_analyses: list[UrlAnalysis] = []
        seen: set[str] = set()
        for origin, url in wanted:
            key = canonical_url(url) or url
            if key in seen:
                continue
            seen.add(key)
            url_analyses.append(analyze_url(url, origin=origin))
            if len(url_analyses) >= MAX_URLS:
                break
        for analysis in url_analyses:
            signals.extend(analysis.signals)

        # ---- redirects: the chain the fetcher recorded (every hop was validated before it was requested) ----
        redirect = None
        if content.redirect_chain and len(content.redirect_chain) > 1:
            redirect = analyze_redirects(content.source_url or "", list(content.redirect_chain), final_url=content.final_url)
            if redirect is not None:
                signals.extend(redirect.signals)

        # ---- QR codes decoded from an image or frames: text only ----
        qr: QrAnalysis | None = None
        caps = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
        if input_kind in {"image", "video"} or qr_payloads:
            max_codes = int(getattr(self.settings, "security_qr_max_codes", DEFAULT_MAX_CODES))
            state = caps.get("qr")
            qr = analyze_qr(qr_payloads, max_codes=max_codes,
                            status=state if state in {"unavailable", "failed"} else None)
            if qr.status == "unavailable":
                limits.append("QR codes were not decoded (no QR decoder is configured)")
            elif qr.status == "failed":
                limits.append("QR decoding failed")
            signals.extend(qr_signals(qr))

        # ---- files ----
        file_finding = (preflight.file if preflight is not None else None) or _file_from_meta(meta)
        if file_finding is not None:
            signals.extend(file_finding.signals)
            if any(s.code == "SECURITY_ANALYSIS_LIMITED" for s in file_finding.signals):
                limits.append("the file's contents could not be inspected")

        # ---- visible text: scam wording, identity vs domain, prompt injection ----
        segments, injection_texts = self._segments(content, meta, social)
        if input_kind in {"image", "video"} and caps.get("ocr") in {"unavailable", "failed"}:
            limits.append("text in the picture was not read (no OCR engine available)")
        if input_kind == "video" and caps.get("transcription") in {"unavailable", "failed"}:
            limits.append("speech was not transcribed")
        if social and any((m or {}).get("access") not in {"MEDIA_AVAILABLE", None} for m in social.get("media", [])):
            limits.append("the post's picture or video was not available to examine")
        scanned = analyze_text(
            segments, urls=[*url_analyses, *(f.url_analysis for f in (qr.findings if qr else []) if f.url_analysis)],
            author_handle=(social or {}).get("author_handle"),
        )
        signals.extend(scanned.signals)
        injection, injection_signals = scan_sources(injection_texts)
        signals.extend(injection_signals)

        # ---- decide, then (only if warranted) look for authoritative evidence about the pattern ----
        analyzed = bool(segments or url_analyses or (qr and qr.findings) or file_finding)
        signals = list({(s.code, s.source, s.evidence): s for s in signals}.values())
        outcome = aggregate(signals, limits=limits, analyzed_anything=analyzed, policy=self.policy)
        evidence: list[SecurityEvidence] = []
        search_info = None
        if self._should_search(outcome, signals):
            result = self._search(signals, scanned.analysis)
            if result is not None:
                evidence, search_info = result.items, result.info
                if evidence:
                    best = min((e for e in evidence), key=lambda e: ("law_enforcement", "government", "official_company", "security_organization", "reputable_reporting").index(e.authority))
                    strength = "moderate" if best.authority == "reputable_reporting" else "strong"
                    signals.append(make_signal(
                        "SECURITY_EVIDENCE_MATCH", source="security_search", strength=strength, layer="content",
                        detail=f"{len(evidence)} authoritative source(s) describe this kind of scam", evidence=best.url.split("//", 1)[-1].split("/", 1)[0],
                    ))
                    outcome = aggregate(signals, limits=limits, analyzed_anything=analyzed, policy=self.policy)

        return self._build(
            outcome, signals, limits, warnings, url_analyses, redirect, qr, file_finding, scanned.analysis, injection,
            evidence, search_info,
        )

    # -- helpers ------------------------------------------------------------------------------------------------------------

    def _segments(self, content: Any, meta: dict[str, Any], social: dict | None) -> tuple[list[TextSegment], dict[str, str | None]]:
        text = content.text or ""
        input_kind = content.input_type.value
        segments: list[TextSegment] = []
        injection: dict[str, str | None] = {}
        if social is not None and isinstance(meta.get("social_text_segments"), list):
            for part in meta["social_text_segments"]:
                try:
                    chunk = text[int(part["start"]):int(part["end"])]
                except (KeyError, TypeError, ValueError):
                    continue
                source = str(part.get("source") or "post_text")
                segments.append(TextSegment(source=source, text=chunk, location=f"{source} chars {part['start']}-{part['end']}"))
                label = _INJECTION_SOURCES.get(source, "post")
                injection[label] = (injection.get(label) or "") + "\n" + chunk
            return segments, injection
        if input_kind in {"image", "video"}:
            ocr = [s for s in (meta.get("ocr_segments") or []) if isinstance(s, dict) and (s.get("text") or "").strip()]
            for index, item in enumerate(ocr):
                when = item.get("start_seconds")
                where = f"on-screen text {index + 1}" + (f" at {when:g}s" if isinstance(when, (int, float)) else "")
                conf = item.get("confidence")
                segments.append(TextSegment(source="ocr", text=str(item["text"]), confidence=conf if isinstance(conf, (int, float)) else None, location=where))
            injection["ocr"] = "\n".join(str(i["text"]) for i in ocr) or None
            if input_kind == "video":
                spoken = " ".join(str(s.get("text") or "") for s in (meta.get("transcript_segments") or []) if isinstance(s, dict)).strip()
                if not spoken and "transcript" in (meta.get("text_sources") or []):
                    spoken = text.strip()                       # an engine that returned text but no timed segments
                if spoken:
                    segments.append(TextSegment(source="transcript", text=spoken, location="spoken audio"))
                    injection["transcript"] = spoken
            if not ocr and input_kind == "image" and text.strip():
                segments.append(TextSegment(source="ocr", text=text, location="image text"))
                injection["ocr"] = text
            return segments, injection
        source = {"text": "input_text", "url": "page", "document": "document"}.get(input_kind, "text")
        if text.strip():
            segments.append(TextSegment(source=source, text=text))
            injection[{"input_text": "post", "page": "page", "document": "document"}.get(source, source)] = text
        if content.title:
            injection["title"] = content.title
        return segments, injection

    def _should_search(self, outcome: Any, signals: list[SecuritySignal]) -> bool:
        if self.evidence is None or not getattr(self.settings, "security_evidence_search_enabled", True):
            return False
        if outcome.risk not in (RiskLevel.MEDIUM, RiskLevel.HIGH):
            return False
        content_level = [s for s in signals if s.category in {Category.PAYMENT_CREDENTIAL, Category.SOCIAL_ENGINEERING, Category.IDENTITY} and s.rank >= 2]
        return bool(content_level) and kind_of(signals) != "review"

    def _search(self, signals: list[SecuritySignal], analysis: ScamAnalysis):
        brands = {b.name for b in BRANDS}
        identities = [(c.name, c.official_domains if c.name in brands else []) for c in analysis.claimed_identities]
        plan = plan_from(signals, identities, kind_of(signals))
        try:
            return self.evidence.search(plan)                                 # type: ignore[union-attr]
        except Exception:                                                     # noqa: BLE001
            return None

    def _build(
        self, outcome: Any, signals: list[SecuritySignal], limits: list[str], warnings: list[str],
        urls: list[UrlAnalysis], redirect: RedirectAnalysis | None, qr: QrAnalysis | None, file: FileFinding | None,
        scam: ScamAnalysis, injection: Any, evidence: list[SecurityEvidence], search_info: Any,
    ) -> SecurityAssessment:
        kind = kind_of(signals)
        assessment = SecurityAssessment(
            status=outcome.status, risk_level=outcome.risk, confidence=outcome.confidence,
            headline=headline_for(outcome.status, outcome.risk, signals, kind), why=why_lines(signals),
            recommended_action=action_for(outcome.status, kind), signals=signals,
            technical_signals=list(dict.fromkeys(s.code for s in signals if s.layer == "technical")),
            content_signals=list(dict.fromkeys(s.code for s in signals if s.layer == "content")),
            url_analysis=urls, redirect_analysis=redirect, qr_analysis=qr, file_analysis=file,
            scam_analysis=scam if scam.text_chars else None,
            prompt_injection=injection if injection.detected else None,
            evidence=evidence, aggregation=outcome.aggregation, limits=limits, warnings=warnings,
        )
        if search_info is not None:
            assessment.evidence_search = search_info
        assessment.summary = build_summary(assessment, kind)
        return assessment

    def _count(self, assessment: SecurityAssessment, elapsed_ms: float) -> None:
        m = self.metrics
        m.add("security_checks")
        m.add("security_total_ms", elapsed_ms)
        codes = {s.code for s in assessment.signals}
        if assessment.status is SecurityStatus.REVIEW_RECOMMENDED:
            m.add("security_review_recommended")
        if assessment.risk_level in (RiskLevel.HIGH, RiskLevel.CRITICAL):
            m.add("security_high_risk")
        if assessment.qr_analysis and assessment.qr_analysis.findings:
            m.add("security_qr_detected", len(assessment.qr_analysis.findings))
        for name, group in (
            ("security_lookalike_domains", {"LOOKALIKE_DOMAIN", "CONFUSABLE_DOMAIN", "QR_LOOKALIKE_DOMAIN"}),
            ("security_impersonation_signals", {"IMPERSONATION_SIGNAL", "PUBLIC_FIGURE_IMPERSONATION", "IDENTITY_DOMAIN_MISMATCH"}),
            ("security_crypto_scam_signals", {"CRYPTO_GIVEAWAY", "DOUBLE_YOUR_CRYPTO", "CRYPTO_WALLET_REQUEST", "QR_CRYPTO_WALLET", "SEED_PHRASE_REQUEST"}),
            ("security_credential_requests", {"CREDENTIAL_REQUEST", "PASSWORD_REQUEST", "MFA_CODE_REQUEST", "SEED_PHRASE_REQUEST"}),
            ("security_prompt_injection_signals", {"PROMPT_INJECTION_SIGNAL"}),
            ("security_file_mismatches", {"FILE_TYPE_MISMATCH", "EXECUTABLE_AS_DOCUMENT"}),
        ):
            hits = len(codes & group)
            if hits:
                m.add(name, hits)
        from sourceroot.pipeline.timing import log_timing

        log_timing(
            "security_assessment", status=assessment.status.value, risk=assessment.risk_level.value,
            confidence=assessment.confidence.value, rule=assessment.aggregation.rule if assessment.aggregation else None,
            signal_count=len(assessment.signals), categories=",".join(assessment.aggregation.categories) if assessment.aggregation else "",
            evidence_items=len(assessment.evidence), blocked=assessment.blocked, ms=round(elapsed_ms, 1),
        )


def _urls_in(text: str) -> list[str]:
    from sourceroot.security.qr import _URL

    return [u.rstrip(".,;)") for u in _URL.findall(text or "")]


def _file_from_meta(meta: dict[str, Any]) -> FileFinding | None:
    raw = meta.get("security_file")
    if isinstance(raw, dict):
        try:
            return FileFinding.model_validate(raw)
        except Exception:                                                     # noqa: BLE001
            return None
    return None
