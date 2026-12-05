"""Parsing stage: verified bytes (a FetchResult / blob) -> ParsedDocument | ParseFailure.

    parse(fetch_result)            the normal entry point after acquisition
    parse_blob(kind, path, ...)    re-parse an existing content-addressed blob (no network)
    parse_bytes(kind, data, ...)   in-process parsing (used by the subprocess child and tests)

Parsers never touch the network and never decide URL safety. By default parsing runs
in a bounded subprocess (Settings.parse_in_subprocess / parse_timeout_s).
"""

from __future__ import annotations

import os

from sourceroot.config import Settings, load_settings
from sourceroot.parsing.models import (
    MIN_CHARS_PER_PAGE,
    MIN_HTML_CHARS,
    ParsedBlock,
    ParsedDocument,
    ParsedTable,
    ParseError,
    ParseFailure,
    ParseOutcome,
)
from sourceroot.parsing.subprocess_runner import parse_in_process, run_parse_subprocess
from sourceroot.services.fetch import FetchResult


def parse_bytes(kind: str, data: bytes, *, sha256: str | None = None, source_url: str | None = None,
                final_url: str | None = None) -> ParseOutcome:
    return parse_in_process(kind, data, sha256=sha256, source_url=source_url, final_url=final_url)


def parse_blob(kind: str, path: str | os.PathLike[str], *, settings: Settings | None = None,
               isolate: bool | None = None, timeout_s: float | None = None, sha256: str | None = None,
               source_url: str | None = None, final_url: str | None = None) -> ParseOutcome:
    s = settings or load_settings()
    isolate = s.parse_in_subprocess if isolate is None else isolate
    timeout = s.parse_timeout_s if timeout_s is None else timeout_s
    if isolate:
        return run_parse_subprocess(kind, path, timeout_s=timeout, sha256=sha256, source_url=source_url,
                                    final_url=final_url)
    try:
        data = open(path, "rb").read()
    except OSError as exc:
        return ParseFailure(reason_code="source_parse_failed:corrupt", detail=f"cannot read blob: {exc}", parser="none")
    return parse_in_process(kind, data, sha256=sha256, source_url=source_url, final_url=final_url)


def parse(fetch: FetchResult, *, settings: Settings | None = None, isolate: bool | None = None,
          timeout_s: float | None = None) -> ParseOutcome:
    """Parse the document a successful FetchResult points at."""
    if not fetch.ok or not fetch.blob_path:
        return ParseFailure(reason_code="source_parse_failed:unsupported_format",
                            detail=f"nothing to parse: fetch failed ({fetch.reason_code or 'no blob'})", parser="none")
    if fetch.detected_type not in ("pdf", "html"):
        return ParseFailure(reason_code="source_parse_failed:unsupported_format",
                            detail=f"detected type {fetch.detected_type!r} has no parser", parser="none")
    return parse_blob(fetch.detected_type, fetch.blob_path, settings=settings, isolate=isolate, timeout_s=timeout_s,
                      sha256=fetch.sha256, source_url=fetch.source_url, final_url=fetch.final_url)


__all__ = [
    "MIN_CHARS_PER_PAGE",
    "MIN_HTML_CHARS",
    "ParseError",
    "ParseFailure",
    "ParseOutcome",
    "ParsedBlock",
    "ParsedDocument",
    "ParsedTable",
    "parse",
    "parse_blob",
    "parse_bytes",
]
