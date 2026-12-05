"""ParsedDocument -> ExtractedContent. The only conversion path.

URL and document adapters both call this. It does not re-parse and it does not
build a passage list.
"""

from __future__ import annotations

import re

from sourceroot.inputs.models import ExtractedContent, InputArtifact
from sourceroot.parsing.models import ParsedDocument

_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+")


def urls_in_text(text: str) -> list[str]:
    """URLs written in the extracted text. Nothing here is fetched."""
    found: list[str] = []
    for match in _URL_IN_TEXT.findall(text):
        url = match.rstrip(").,;]")
        if url not in found:
            found.append(url)
    return found


def parsed_document_to_extracted_content(
    document: ParsedDocument,
    artifact: InputArtifact,
    *,
    source_url: str | None = None,
    final_url: str | None = None,
    redirect_chain: list[str] | None = None,
    sha256: str | None = None,
    mime_type: str | None = None,
) -> ExtractedContent:
    text = document.full_text()
    return ExtractedContent(
        artifact_id=artifact.artifact_id,
        input_type=artifact.input_type,
        title=document.title,
        text=text,
        source_url=source_url if source_url is not None else (artifact.source_url or document.source_url),
        final_url=final_url if final_url is not None else document.final_url,
        language=None,
        document=document,
        extracted_urls=urls_in_text(text),
        warnings=list(document.warnings),
        metadata=dict(artifact.metadata),
        filename=artifact.filename,
        mime_type=mime_type if mime_type is not None else artifact.mime_type,
        sha256=sha256 if sha256 is not None else document.sha256,
        redirect_chain=list(redirect_chain or []),
    )
