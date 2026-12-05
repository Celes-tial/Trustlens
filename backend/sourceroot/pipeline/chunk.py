"""ParsedDocument -> document-aware Passage[] with numeric facts.

Passages follow the structure the parser recovered, never a blind character window:

    paragraph / list item   -> one passage (very short adjacent ones are merged; very long
                               ones are split at sentence boundaries); the enclosing heading
                               stays SEPARATE as `context` — it is never quoted as evidence
    heading                 -> context for what follows; a passage only if it carries a number
    caption                 -> one passage (also context for tables on that page)
    table row               -> one passage per data row, text = "Header: cell | Header: cell";
                               raw cells + column headers kept as fields so the UI can show
                               the original row and the header context separately

Every passage keeps page / section / table index / row index / block refs, so later
stages can point back to the exact document location. Numeric facts come from the
existing numbers.extract_numeric_facts — there is no second statistic engine.

The pipeline-local Passage exists because the frozen contracts.Passage has no room
for table/row/header metadata; `Passage.as_contract()` converts when needed.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from sourceroot.contracts import NumericFact
from sourceroot.contracts import Passage as ContractPassage
from sourceroot.numbers import extract_numeric_facts
from sourceroot.parsing.models import ParsedBlock, ParsedDocument, ParsedTable

PassageType = Literal["paragraph", "heading_context", "table_row", "caption", "list_item", "abstract", "other"]

# A block longer than this is split at sentence boundaries into windows <= MAX_PASSAGE_CHARS.
MAX_PASSAGE_CHARS = 1200
# Consecutive paragraph/list blocks shorter than this (same page + section) are merged.
MIN_MERGE_CHARS = 60
MERGE_TARGET_CHARS = 400
# Exact-duplicate texts (normalized) seen at least this often are running headers/footers.
HEADER_FOOTER_REPEATS = 3
# Short exact duplicates are dropped too (page headers appearing twice); longer repeated
# sentences are kept — a genuinely repeated statistic in two places is two locations.
SHORT_DUPLICATE_CHARS = 100

_WS = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\"'])")
_ABSTRACT = re.compile(r"^(abstract|summary|executive summary)\b", re.IGNORECASE)


class Passage(BaseModel):
    id: str
    document_hash: str | None = None
    document_type: str
    index: int                                   # position in document order
    passage_type: PassageType
    text: str                                    # what could be quoted to a user
    context: str | None = None                   # section heading / caption — NOT part of the quote
    page: int | None = None
    section: str | None = None
    table_index: int | None = None
    row_index: int | None = None                 # 0-based data-row index (header row excluded)
    caption: str | None = None
    column_headers: list[str] | None = None
    row_cells: list[str] | None = None
    block_refs: list[int] = Field(default_factory=list)   # ParsedBlock ordinals (or table ordinal)
    numeric_facts: list[NumericFact] = Field(default_factory=list)

    @property
    def char_count(self) -> int:
        return len(self.text)

    def as_contract(self, document_id: UUID, ordinal: int | None = None) -> ContractPassage:
        kind = {"table_row": "table_row", "caption": "caption", "abstract": "abstract"}.get(self.passage_type, "paragraph")
        return ContractPassage(document_id=document_id, ordinal=self.index if ordinal is None else ordinal,
                               location_kind=kind, section=self.section, page=self.page, text=self.text,  # type: ignore[arg-type]
                               numeric_facts=list(self.numeric_facts))


class ChunkTrace(BaseModel):
    document_hash: str | None = None
    block_count: int
    table_count: int
    passage_count: int
    passage_types: dict[str, int] = Field(default_factory=dict)
    passages_with_numeric_facts: int
    numeric_fact_count: int
    blocks_split: int = 0
    blocks_merged: int = 0
    duplicates_dropped: int = 0
    duration_ms: float


class ChunkResult(BaseModel):
    passages: list[Passage]
    trace: ChunkTrace


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


_EDGE_INT = re.compile(r"^\d{1,4}\s+|\s+\d{1,4}$")


def _header_key(d: dict) -> str:
    text = d["text"].lower()
    if d["passage_type"] == "table_row":
        return text
    return _EDGE_INT.sub("", _EDGE_INT.sub("", text)).strip()


def _split_long(text: str, max_chars: int) -> list[str]:
    """Split at sentence boundaries into windows <= max_chars (a single oversized sentence is
    cut at the last whitespace before the limit). No overlap: no near-duplicate passages."""
    if len(text) <= max_chars:
        return [text]
    sentences = _SENTENCE_END.split(text)
    windows: list[str] = []
    current = ""
    for sentence in sentences:
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if current:
                windows.append(current)
                current = ""
            windows.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > max_chars:
            windows.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        windows.append(current)
    return [w for w in windows if w]


def _cell_is_numeric(cell: str) -> bool:
    """A cell whose content is essentially a number ("14.5%", "120", "7.1 Gt"), as opposed to
    a label that merely contains a digit ("Emissions (Gt CO2-eq)", "Table 2 notes")."""
    facts = extract_numeric_facts(cell)
    return any((f.char_end - f.char_start) >= 0.5 * len(cell.strip()) for f in facts)


def _is_header_row(row: list[str]) -> bool:
    """The first row is the header when none of its cells is numeric."""
    return len([c for c in row if c]) >= 2 and not any(_cell_is_numeric(c) for c in row if c)


def _meaningful_facts(facts: list[NumericFact]) -> list[NumericFact]:
    """Facts other than bare small integers (section numbering, years, page references)."""
    return [f for f in facts
            if not (f.number.kind == "count" and f.number.unit is None and f.number.raw.strip().isdigit()
                    and len(f.number.raw.strip()) <= 4)]


def _row_text(headers: list[str] | None, cells: list[str]) -> str:
    parts: list[str] = []
    for i, cell in enumerate(cells):
        if not cell:
            continue
        header = headers[i] if headers and i < len(headers) and headers[i] else None
        parts.append(f"{header}: {cell}" if header else cell)
    return " | ".join(parts)


def chunk(doc: ParsedDocument, *, max_chars: int = MAX_PASSAGE_CHARS, merge_short: bool = True) -> ChunkResult:
    started = time.perf_counter()
    draft: list[dict] = []          # passage fields before dedupe / numbering
    split_count = 0
    merged_count = 0

    # --- prose blocks in document order -----------------------------------------------
    section: str | None = None
    pending: list[ParsedBlock] = []   # short consecutive blocks waiting to be merged

    def flush_pending() -> None:
        nonlocal merged_count
        if not pending:
            return
        first = pending[0]
        text = _norm(" ".join(b.text for b in pending))
        kind: PassageType = "list_item" if all(b.kind == "list_item" for b in pending) else "paragraph"
        if len(pending) > 1:
            merged_count += len(pending) - 1
        draft.append(dict(passage_type=kind, text=text, context=first.section, page=first.page, section=first.section,
                          block_refs=[b.ordinal for b in pending]))
        pending.clear()

    for block in doc.blocks:
        text = _norm(block.text)
        if not text:
            continue
        if block.kind == "heading":
            flush_pending()
            section = text
            if _meaningful_facts(extract_numeric_facts(text)):   # a heading that itself states a statistic
                draft.append(dict(passage_type="heading_context", text=text, context=block.section, page=block.page,
                                  section=block.section, block_refs=[block.ordinal]))
            continue
        if block.kind == "caption":
            flush_pending()
            draft.append(dict(passage_type="caption", text=text, context=block.section or section, page=block.page,
                              section=block.section or section, caption=text, block_refs=[block.ordinal]))
            continue
        # paragraph / list_item
        block_section = block.section or section
        if merge_short and len(text) < MIN_MERGE_CHARS:
            if pending and (pending[0].page != block.page or (pending[0].section or section) != block_section
                            or sum(len(b.text) for b in pending) >= MERGE_TARGET_CHARS):
                flush_pending()
            pending.append(block)
            continue
        flush_pending()
        kind: PassageType = "list_item" if block.kind == "list_item" else "paragraph"
        if kind == "paragraph" and block_section and _ABSTRACT.match(block_section):
            kind = "abstract"
        pieces = _split_long(text, max_chars)
        if len(pieces) > 1:
            split_count += 1
        for piece in pieces:
            draft.append(dict(passage_type=kind, text=piece, context=block_section, page=block.page,
                              section=block_section, block_refs=[block.ordinal]))
    flush_pending()

    # --- table rows -------------------------------------------------------------------
    for table in doc.tables:
        rows = [[_norm(c) for c in row] for row in table.rows if any(_norm(c) for c in row)]
        if not rows:
            continue
        headers = rows[0] if len(rows) > 1 and _is_header_row(rows[0]) else None
        data_rows = rows[1:] if headers else rows
        context_bits = [b for b in (table.section, table.caption) if b]
        for r, cells in enumerate(data_rows):
            if sum(1 for c in cells if c) < 2 and not any(_cell_is_numeric(c) for c in cells):
                continue                  # a one-word leftover, not a row of evidence
            text = _row_text(headers, cells)
            if not text:
                continue
            draft.append(dict(passage_type="table_row", text=text, context=" — ".join(context_bits) or None,
                              page=table.page, section=table.section, table_index=table.ordinal, row_index=r,
                              caption=table.caption, column_headers=headers, row_cells=cells,
                              block_refs=[table.ordinal]))

    # --- dedupe running headers/footers and short exact repeats ---------------------------
    # Running headers differ only by page number ("... livestock production 140" / "... 142"),
    # so prose is ALSO counted under a key with leading/trailing bare integers removed; that
    # relaxed key only drops at HEADER_FOOTER_REPEATS. Table rows use their exact text.
    exact_counts = Counter(d["text"].lower() for d in draft)
    relaxed_counts = Counter(_header_key(d) for d in draft)
    seen_exact: set[str] = set()
    seen_relaxed: set[str] = set()
    dropped = 0
    passages: list[Passage] = []
    for d in draft:
        exact, relaxed = d["text"].lower(), _header_key(d)
        if (exact in seen_exact and (exact_counts[exact] >= HEADER_FOOTER_REPEATS or len(exact) < SHORT_DUPLICATE_CHARS)
                or relaxed in seen_relaxed and relaxed_counts[relaxed] >= HEADER_FOOTER_REPEATS):
            dropped += 1
            continue
        seen_exact.add(exact)
        seen_relaxed.add(relaxed)
        index = len(passages)
        prefix = (doc.sha256 or "doc")[:12]
        passages.append(Passage(id=f"{prefix}:{index}", document_hash=doc.sha256, document_type=doc.document_type,
                                index=index, numeric_facts=extract_numeric_facts(d["text"]), **d))

    types = Counter(p.passage_type for p in passages)
    trace = ChunkTrace(
        document_hash=doc.sha256, block_count=len(doc.blocks), table_count=len(doc.tables),
        passage_count=len(passages), passage_types=dict(sorted(types.items())),
        passages_with_numeric_facts=sum(1 for p in passages if p.numeric_facts),
        numeric_fact_count=sum(len(p.numeric_facts) for p in passages),
        blocks_split=split_count, blocks_merged=merged_count, duplicates_dropped=dropped,
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )
    return ChunkResult(passages=passages, trace=trace)
