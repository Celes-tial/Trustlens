"""One row of a user's investigation history, and the paging cursor.

A history row is a summary built from columns and a few JSON fields. It never loads the
whole snapshot or a report, so listing stays cheap however large the investigations are.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
PREVIEW_CHARS = 140


@dataclass(frozen=True)
class HistoryRecord:
    id: str
    status: str
    input_type: str
    terminal_code: str | None
    preview: str
    claim_count: int
    report_available: bool
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True)
class SearchRecord:
    """A history row found by a filtered search: a ``HistoryRecord`` plus the claim and its verdict label.

    ``claim_text`` and ``verdict_label`` come from the first claim of the investigation (``None`` until a claim exists).
    Like ``HistoryRecord`` it is built from columns and a few JSON fields, never the whole snapshot.
    """

    id: str
    status: str
    input_type: str
    terminal_code: str | None
    preview: str
    claim_text: str | None
    verdict_label: str | None
    claim_count: int
    report_available: bool
    created_at: datetime
    completed_at: datetime | None

    @property
    def title(self) -> str:
        return make_preview(self.claim_text, self.preview)


@dataclass(frozen=True)
class SearchFilter:
    """An owner-scoped history search. ``terms`` must all appear (any of: input text, link, file name, a claim, a
    report's claim). Everything is a bound parameter; there is no free-form query text."""

    terms: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    verdict: str | None = None
    date_from: datetime | None = None     # inclusive
    date_to: datetime | None = None       # exclusive
    limit: int = 10


_SEARCH_STOPWORDS = frozenset({
    "the", "and", "for", "with", "about", "from", "that", "this", "have", "did", "does", "were", "was", "are",
    "any", "all", "you", "your", "mine", "what", "which", "where", "when", "show", "find", "search", "list", "give",
    "investigation", "investigations", "investigate", "investigated", "report", "reports", "claim", "claims", "fact",
    "check", "checked", "checks", "previous", "earlier", "old", "past", "last", "recent", "latest", "ago", "week",
    "weeks", "month", "months", "year", "years", "day", "days", "today", "yesterday", "one", "ones", "done", "made",
    "ran", "run", "had", "has", "his", "her", "its", "our", "than", "then", "them", "there", "these", "those",
})
MAX_TERMS = 6


def _term_stem(word: str) -> str:
    for suffix in ("ing", "es", "ed", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def search_terms(topic: str | None) -> tuple[str, ...]:
    """Lowercase, de-duplicated search words from a topic phrase. Filler and history words are dropped, and each word is
    cut back a little ("flooding" -> "flood") so it matches as a substring of its other forms."""
    import re

    seen: list[str] = []
    for raw in re.findall(r"[0-9A-Za-z][0-9A-Za-z'\-]*", (topic or "").lower()):
        word = raw.strip("'-")
        if len(word) < 3 or word in _SEARCH_STOPWORDS:
            continue
        stem = _term_stem(word)
        if stem not in seen:
            seen.append(stem)
        if len(seen) >= MAX_TERMS:
            break
    return tuple(seen)


def like_pattern(term: str) -> str:
    """``%term%`` with LIKE wildcards in the term escaped (escape character is backslash)."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def make_preview(*candidates: str | None) -> str:
    """First non-blank candidate (filename, then URL, then text), whitespace collapsed and clipped."""
    for value in candidates:
        text = " ".join(str(value or "").split())
        if text:
            return text if len(text) <= PREVIEW_CHARS else text[: PREVIEW_CHARS - 1].rstrip() + "\u2026"
    return ""


def aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def encode_cursor(created_at: datetime, investigation_id: str) -> str:
    raw = f"{aware(created_at).isoformat()}|{investigation_id}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    """Raise ValueError for anything this module did not produce."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        stamp, _, identifier = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").partition("|")
        moment = datetime.fromisoformat(stamp)
    except Exception:
        raise ValueError("invalid cursor") from None
    if not identifier or len(identifier) > 80:
        raise ValueError("invalid cursor")
    return aware(moment), identifier
