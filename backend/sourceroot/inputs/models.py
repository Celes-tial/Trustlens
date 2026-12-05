"""TrustLens input models.

Additive and separate from the frozen contracts in sourceroot/contracts.py.
InputArtifact is what a user submitted. ExtractedContent is the only object later
claim extraction should see. Page, section, heading, table, and caption structure
stays on the existing ParsedDocument — this module does not define a passage type.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID, uuid4

import base64

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from sourceroot.parsing.models import ParsedBlock, ParsedDocument, ParsedTable
from sourceroot.services.fetch import FetchResult


SourceChannel = Literal["manual_upload", "pasted_url", "direct_text", "shared_content"]


class InputType(str, Enum):
    TEXT = "text"
    URL = "url"
    DOCUMENT = "document"
    IMAGE = "image"
    VIDEO = "video"


class InputProcessingError(RuntimeError):
    """A submitted artifact could not be turned into content.

    Fetch and parse failures keep the existing reason codes
    (`source_fetch_failed:*`, `source_parse_failed:*`) and the original result
    objects. This is never a successful empty document.
    """

    def __init__(
        self,
        kind: Literal["unsupported", "fetch", "parse", "invalid"],
        detail: str,
        *,
        reason_code: str | None = None,
        fetch: FetchResult | None = None,
        parse_failure: Any = None,
        code: str | None = None,
        social: Any = None,
        security: Any = None,
    ):
        super().__init__(detail)
        self.kind = kind
        self.reason_code = reason_code
        # Optional investigation-level failure code (see inputs/capabilities.py).
        # None keeps the generic INPUT_FAILED.
        self.code = code
        self.fetch = fetch
        self.parse_failure = parse_failure
        # Optional: how a shared social post was (not) recovered (a SocialSourceSection). Public, no credentials.
        self.social = social
        # Optional: a SecurityAssessment that explains a block (a private destination, a program sent as a document).
        self.security = security


class InputArtifact(BaseModel):
    """One user submission. Irrelevant fields stay unset; they are not required."""

    model_config = ConfigDict(frozen=True)

    artifact_id: UUID = Field(default_factory=uuid4)
    input_type: InputType
    original_text: str | None = None
    source_url: str | None = None
    filename: str | None = None
    mime_type: str | None = None
    blob_path: str | None = None
    payload: bytes | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    # What the user asked about this input, in their own words. Optional. When present, the
    # runner investigates only the claims that answer it instead of every sentence found.
    question: str | None = None
    # How the content reached TrustLens. Internal and optional: nothing reads it yet, it is not
    # part of the HTTP request, and it is NOT part of the result-reuse fingerprint (the same
    # content investigates the same way whatever carried it). A future share-to-TrustLens
    # integration creates the same InputArtifact with ``shared_content`` and needs no new pipeline.
    source_channel: SourceChannel | None = None

    @field_validator("question", mode="before")
    @classmethod
    def _blank_question_is_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = " ".join(value.split())
            return value or None
        return value

    @field_serializer("payload", when_used="json")
    def _payload_json(self, value: bytes | None) -> str | None:
        if value is None:
            return None
        return "base64:" + base64.b64encode(value).decode("ascii")

    @field_validator("payload", mode="before")
    @classmethod
    def _payload_from_json(cls, value: object) -> object:
        if isinstance(value, str) and value.startswith("base64:"):
            return base64.b64decode(value[7:])
        if isinstance(value, str):
            return value.encode("utf-8")
        return value

    @model_validator(mode="after")
    def _required_for_type(self) -> InputArtifact:
        if self.input_type is InputType.TEXT:
            if self.original_text is None or not self.original_text.strip():
                raise ValueError("TEXT input requires non-empty original_text")
        elif self.input_type is InputType.URL:
            if self.source_url is None or not str(self.source_url).strip():
                raise ValueError("URL input requires source_url")
        elif self.input_type is InputType.DOCUMENT:
            if not self.blob_path and not self.payload:
                raise ValueError("DOCUMENT input requires blob_path or payload")
        return self


class ExtractedContent(BaseModel):
    """Normalized content. `document` is the parser's structure when one was used.

    `text` is the string a later claim extractor will read. For a text submission
    it is the exact original string. For a parsed document it is ParsedDocument.full_text(),
    while pages, sections, tables, and captions remain on `document`.
    """

    model_config = ConfigDict(frozen=True)

    artifact_id: UUID
    input_type: InputType
    title: str | None = None
    text: str
    source_url: str | None = None
    final_url: str | None = None
    language: str | None = None
    document: ParsedDocument | None = None
    extracted_urls: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    filename: str | None = None
    mime_type: str | None = None
    sha256: str | None = None
    redirect_chain: list[str] = Field(default_factory=list)
    status: Literal["ok"] = "ok"

    @property
    def sections(self) -> list[ParsedBlock]:
        return list(self.document.blocks) if self.document else []

    @property
    def pages(self) -> list[int]:
        if self.document is None:
            return []
        seen: list[int] = []
        for block in self.document.blocks:
            if block.page is not None and block.page not in seen:
                seen.append(block.page)
        for table in self.document.tables:
            if table.page is not None and table.page not in seen:
                seen.append(table.page)
        return seen

    @property
    def tables(self) -> list[ParsedTable]:
        return list(self.document.tables) if self.document else []
