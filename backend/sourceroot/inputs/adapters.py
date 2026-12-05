"""TrustLens input adapters.

Text is copied. A URL goes through the existing Fetcher (SSRF validation, redirect
checks, sniffing, blob store) and the existing parse(). A local document goes
through the existing parsers only. There is no second HTTP or HTML/PDF stack.

Images and videos never fetch URLs found in OCR, QR, or a transcript.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from sourceroot.config import Settings
from sourceroot.inputs.convert import parsed_document_to_extracted_content, urls_in_text
from sourceroot.inputs.image import ImageInputAdapter
from sourceroot.inputs.image_services import OCRService, QRDecoder
from sourceroot.inputs.video import VideoInputAdapter
from sourceroot.inputs.link_preview import is_social, link_preview_content
from sourceroot.inputs.youtube import youtube_content, youtube_video_id
from sourceroot.inputs.video_services import TranscriptionService, VideoMediaService
from sourceroot.inputs.models import (
    ExtractedContent,
    InputArtifact,
    InputProcessingError,
    InputType,
)
from sourceroot.parsing import parse, parse_blob, parse_bytes
from sourceroot.security.models import SECURITY_BLOCKED
from sourceroot.parsing.models import ParseFailure
from sourceroot.services.contentsafety import (
    CONTENT_NOT_ALLOWED, USER_MESSAGE, adult_link_reason, adult_page_reason,
)
from sourceroot.services.fetch import Fetcher

_PDF_MIME = frozenset({"application/pdf", "application/x-pdf"})
_HTML_MIME = frozenset({"text/html", "application/xhtml+xml"})


def document_kind(artifact: InputArtifact) -> str | None:
    """pdf or html, from MIME then filename then blob path. None if we cannot tell."""
    mime = (artifact.mime_type or "").split(";", 1)[0].strip().lower()
    if mime in _PDF_MIME:
        return "pdf"
    if mime in _HTML_MIME:
        return "html"
    name = (artifact.filename or artifact.blob_path or "").lower()
    if name.endswith(".pdf"):
        return "pdf"
    if name.endswith(".html") or name.endswith(".htm"):
        return "html"
    return None


@runtime_checkable
class InputAdapter(Protocol):
    def supports(self, artifact: InputArtifact) -> bool: ...

    def extract(self, artifact: InputArtifact) -> ExtractedContent: ...


class TextInputAdapter:
    """Copy the submitted string. No model call, no network, no rewriting."""

    def supports(self, artifact: InputArtifact) -> bool:
        return artifact.input_type is InputType.TEXT

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        if not self.supports(artifact):
            raise InputProcessingError("invalid", f"{artifact.input_type.value} is not text")
        text = artifact.original_text or ""
        return ExtractedContent(
            artifact_id=artifact.artifact_id,
            input_type=InputType.TEXT,
            title=None,
            text=text,
            source_url=None,
            language=None,
            document=None,
            extracted_urls=urls_in_text(text),
            warnings=[],
            metadata=dict(artifact.metadata),
            filename=artifact.filename,
            mime_type=artifact.mime_type,
            status="ok",
        )


def _page_start(fetched) -> bytes | None:
    """The first part of a fetched page, for the adult-label check. None when there is no stored body."""
    if not getattr(fetched, "blob_path", None):
        return None
    try:
        with open(fetched.blob_path, "rb") as handle:
            return handle.read(200_000)
    except OSError:
        return None


class UrlInputAdapter:
    """Fetch and parse one URL with the existing acquisition stack.

    `fetcher` is required so this adapter cannot open a network connection by
    accident. The fetcher already validates every hop; this class does not.
    """

    def __init__(self, fetcher: Fetcher, *, isolate: bool | None = None):
        self.fetcher = fetcher
        self.isolate = isolate

    def supports(self, artifact: InputArtifact) -> bool:
        return artifact.input_type is InputType.URL

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        if not self.supports(artifact) or not artifact.source_url:
            raise InputProcessingError("invalid", "URL adapter requires a URL artifact")
        if adult_link_reason(artifact.source_url):
            raise InputProcessingError("invalid", USER_MESSAGE, code=CONTENT_NOT_ALLOWED)
        fetched = self.fetcher.fetch(artifact.source_url)
        if "blocked_content" in (getattr(fetched, "error", None) or ""):
            raise InputProcessingError("invalid", USER_MESSAGE, code=CONTENT_NOT_ALLOWED)
        if not fetched.ok:
            raise InputProcessingError(
                "fetch",
                fetched.error or fetched.reason_code or "fetch failed",
                reason_code=fetched.reason_code,
                fetch=fetched,
            )
        final_url = getattr(fetched, "final_url", None)
        if (final_url and adult_link_reason(final_url)) or adult_page_reason(_page_start(fetched)):
            raise InputProcessingError("invalid", USER_MESSAGE, code=CONTENT_NOT_ALLOWED)
        video_id = youtube_video_id(artifact.source_url)
        page: str | None = None
        if fetched.blob_path and (video_id or is_social(artifact.source_url)):
            with open(fetched.blob_path, "rb") as handle:
                page = handle.read().decode("utf-8", errors="replace")
        if video_id and page is not None:
            # A YouTube page is a script shell with no article text; read its public title and description.
            return youtube_content(artifact, fetched, page, video_id)
        if page is not None:
            # Social pages are script shells too; read the preview text the site publishes before the page itself.
            preview = link_preview_content(artifact, fetched, page)
            if preview is not None:
                return preview
        parsed = parse(fetched, settings=self.fetcher.settings, isolate=self.isolate)
        if isinstance(parsed, ParseFailure) and page is None and fetched.blob_path:
            with open(fetched.blob_path, "rb") as handle:
                page = handle.read().decode("utf-8", errors="replace")
            preview = link_preview_content(artifact, fetched, page)
            if preview is not None:
                return preview
        if isinstance(parsed, ParseFailure):
            raise InputProcessingError(
                "parse",
                f"{parsed.detail}. This site gives automated readers no text for this link; "
                "upload the video or a screenshot, or paste the text",
                reason_code=parsed.reason_code,
                fetch=fetched,
                parse_failure=parsed,
            )
        return parsed_document_to_extracted_content(
            parsed,
            artifact,
            source_url=artifact.source_url,
            final_url=fetched.final_url,
            redirect_chain=fetched.redirect_chain,
            sha256=fetched.sha256,
            mime_type=fetched.declared_content_type,
        )


class DocumentInputAdapter:
    """Parse a local PDF or HTML payload or blob. No network."""

    def __init__(self, *, settings: Settings | None = None, isolate: bool | None = None):
        self.settings = settings
        self.isolate = isolate

    def supports(self, artifact: InputArtifact) -> bool:
        return artifact.input_type is InputType.DOCUMENT

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        if not self.supports(artifact):
            raise InputProcessingError("invalid", f"{artifact.input_type.value} is not a document")
        kind = document_kind(artifact)
        if kind is None:
            raise InputProcessingError(
                "parse",
                "document type is not pdf or html",
                reason_code="source_parse_failed:unsupported_format",
            )
        if artifact.payload is not None:
            parsed = parse_bytes(kind, artifact.payload)
        elif artifact.blob_path:
            parsed = parse_blob(
                kind,
                artifact.blob_path,
                settings=self.settings,
                isolate=self.isolate,
            )
        else:
            raise InputProcessingError("invalid", "DOCUMENT input requires blob_path or payload")
        if isinstance(parsed, ParseFailure):
            raise InputProcessingError(
                "parse",
                parsed.detail,
                reason_code=parsed.reason_code,
                parse_failure=parsed,
            )
        return parsed_document_to_extracted_content(parsed, artifact, mime_type=artifact.mime_type)


class InputAdapterRegistry:
    def __init__(self, *, fetcher: Fetcher | None = None, settings: Settings | None = None,
                 isolate: bool | None = None, ocr: OCRService | None = None, qr: QRDecoder | None = None,
                 media: VideoMediaService | None = None, transcription: TranscriptionService | None = None,
                 social: Any = None, security: Any = None):
        # A shared social URL is recovered by sourceroot/social (an adapter that falls back to the ordinary URL
        # path for anything that is not a recognised post). None leaves every URL on the original path.
        self._social = social
        # The security gateway (sourceroot/security). Its preflight runs BEFORE any fetch or parse and may refuse an
        # input whose processing would itself create technical risk. None leaves every input on the original path.
        self._security = security
        self._text = TextInputAdapter()
        self._url = UrlInputAdapter(fetcher, isolate=isolate) if fetcher is not None else None
        self._document = DocumentInputAdapter(settings=settings, isolate=isolate)
        self._image = ImageInputAdapter(ocr=ocr, qr=qr, settings=settings)
        self._video = VideoInputAdapter(media=media, ocr=ocr, transcription=transcription, settings=settings, qr=qr)

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        security = self._security
        pre = security.preflight(artifact) if security is not None else None
        if pre is not None and pre.blocked is not None:
            is_url = artifact.input_type is InputType.URL
            raise InputProcessingError(
                "fetch" if is_url else "invalid", pre.blocked.blocked_reason or "blocked by the security policy",
                reason_code="source_fetch_failed:ssrf_blocked" if is_url else None,
                code=SECURITY_BLOCKED, security=pre.blocked,
            )
        try:
            content = self._dispatch(artifact)
        except InputProcessingError as exc:
            blocked = security.blocked_from_fetch(artifact, exc.fetch) if security is not None and exc.fetch is not None else None
            if blocked is None:
                raise
            # A redirect hop (or a name that resolves to a non-public address) the validator refused: say why, typed.
            raise InputProcessingError(
                exc.kind, str(exc), reason_code=exc.reason_code, fetch=exc.fetch, code=SECURITY_BLOCKED, security=blocked,
            ) from exc
        if pre is not None and pre.file is not None and pre.file.signals:
            content = content.model_copy(update={"metadata": {**content.metadata, "security_file": pre.file.model_dump(mode="json")}})
        return content

    def _dispatch(self, artifact: InputArtifact) -> ExtractedContent:
        if artifact.input_type is InputType.TEXT:
            return self._text.extract(artifact)
        if artifact.input_type is InputType.URL:
            if self._url is None:
                raise InputProcessingError("invalid", "URL extraction requires an injected Fetcher")
            if self._social is not None and self._social.handles(artifact):
                return self._social.extract(artifact, generic=self._url, image=self._image, video=self._video)
            return self._url.extract(artifact)
        if artifact.input_type is InputType.DOCUMENT:
            return self._document.extract(artifact)
        if artifact.input_type is InputType.IMAGE:
            return self._image.extract(artifact)
        if artifact.input_type is InputType.VIDEO:
            return self._video.extract(artifact)
        raise InputProcessingError(
            "unsupported",
            f"{artifact.input_type.value} input is not implemented",
        )


def extract_input(
    artifact: InputArtifact,
    *,
    fetcher: Fetcher | None = None,
    settings: Settings | None = None,
    isolate: bool | None = None,
    ocr: OCRService | None = None,
    qr: QRDecoder | None = None,
    media: VideoMediaService | None = None,
    transcription: TranscriptionService | None = None,
    social: Any = None,
    security: Any = None,
) -> ExtractedContent:
    return InputAdapterRegistry(
        fetcher=fetcher, settings=settings, isolate=isolate, ocr=ocr, qr=qr,
        media=media, transcription=transcription, social=social, security=security,
    ).extract(artifact)
