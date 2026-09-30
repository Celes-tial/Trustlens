"""Opt-in live localization against a previously acquired real FAO PDF.

    pytest -m live_localization

Requires the 226-page FAO blob already sitting in data/blobs/ (produced by
eval/acquire_smoke.py --claim livestock --rank 7). Does not download anything.
Skipped when the blob is absent so a clean checkout stays offline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.retrieve_smoke import TARGETS
from sourceroot.config import load_settings
from sourceroot.parsing import parse_bytes
from sourceroot.parsing.models import ParsedDocument
from sourceroot.pipeline.chunk import chunk
from sourceroot.pipeline.localize import localize

pytestmark = pytest.mark.live_localization

# The livestock-rank-7 FAO PDF from the acquisition smoke (i3288e.pdf).
FAO_SHA256 = "d38c9b0e4fccd64e4c79c7ec3c9f82c95e84e438e39c7d706973cf6b57f63a12"


def _fao_blob() -> Path:
    settings = load_settings()
    path = Path(settings.blob_dir) / f"{FAO_SHA256}.pdf"
    if not path.is_file():
        pytest.skip(f"FAO blob not present at {path}; run eval/acquire_smoke.py --claim livestock --rank 7")
    return path


def test_fao_14_5_cp_list_is_not_accepted_as_livestock_ghg_evidence():
    path = _fao_blob()
    parsed = parse_bytes("pdf", path.read_bytes(), sha256=FAO_SHA256)
    assert isinstance(parsed, ParsedDocument), parsed
    chunked = chunk(parsed)

    cp_passages = [p for p in chunked.passages if "14.5" in p.text and "percent CP" in p.text]
    assert cp_passages, "expected the known '14.5 … percent CP' occurrence to survive chunking"
    # numbers.py attaches '%' to the last item of '16.6, 14.5, and 11.3 percent', so 14.5 is a count.
    assert all(
        not any(abs(f.number.value - 14.5) < 0.01 and f.number.kind == "percent" for f in p.numeric_facts)
        for p in cp_passages
    )

    result = localize(parsed, TARGETS["livestock"][1], passages=chunked.passages, chunk_trace=chunked.trace)
    if result.top is not None:
        assert "percent CP" not in result.top.passage.text
        assert "silage" not in result.top.passage.text.lower()
    ranked_cp = [r for r in result.ranked if "14.5" in r.passage.text and "percent CP" in r.passage.text]
    assert ranked_cp == [] or not ranked_cp[0].passes_threshold
