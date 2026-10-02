"""One TrustLens investigation, from a submitted artifact to per-claim reports.

The runner calls the existing input, claim, search, provenance, comparison,
stance, source-intelligence, verdict, and report stages. It does not replace them.
"""

from sourceroot.investigation.models import (
    ClaimInvestigation,
    ClaimRunStatus,
    InputSummary,
    Investigation,
    InvestigationFailure,
    InvestigationResult,
    InvestigationStage,
    InvestigationStatus,
    StageEvent,
    validate_transitions,
)
from sourceroot.investigation.runner import InvestigationRunner, run_investigation

__all__ = [
    "ClaimInvestigation",
    "ClaimRunStatus",
    "InputSummary",
    "Investigation",
    "InvestigationFailure",
    "InvestigationResult",
    "InvestigationRunner",
    "InvestigationStage",
    "InvestigationStatus",
    "StageEvent",
    "run_investigation",
    "validate_transitions",
]
