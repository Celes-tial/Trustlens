"""Evidence localization: deterministic lexical/proximity scoring of passages.

    terms.py    claim terms from ClaimTarget (reuses retrieval's content_terms), tokenizer with
                positions, the same plural/hyphen term-matching rule retrieval uses
    scoring.py  numeric match via numbers.match_numbers + inspectable context components,
                the minimum-relevance threshold

No LLM, no embeddings, no synonym expansion. Same number != same evidence.
"""

from sourceroot.localization.scoring import (
    MIN_CONTEXT_SCORE,
    NUMERIC_WEIGHTS,
    PROXIMITY_WINDOW_CHARS,
    STRONG_KINDS,
    ContextScore,
    NumericHit,
    best_numeric_hit,
    passes_threshold,
    score_context,
)
from sourceroot.localization.terms import ClaimTerms, claim_terms, term_positions, tokenize

__all__ = [
    "MIN_CONTEXT_SCORE",
    "NUMERIC_WEIGHTS",
    "PROXIMITY_WINDOW_CHARS",
    "STRONG_KINDS",
    "ClaimTerms",
    "ContextScore",
    "NumericHit",
    "best_numeric_hit",
    "claim_terms",
    "passes_threshold",
    "score_context",
    "term_positions",
    "tokenize",
]
