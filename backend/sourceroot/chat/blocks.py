"""Build the structured blocks the chat shows, from stored investigations only.

A block is typed data. It carries an investigation id the backend already verified belongs to the caller, plus facts
copied from the stored result. It never carries HTML, a URL of the app, or a sentence the model wrote. Button labels
come from the fixed table below; the frontend maps a typed action (``OPEN_REPORT``) to its own route.
"""

from __future__ import annotations

from sourceroot.chat.facts import (
    ClaimFacts, InvestigationFacts, investigation_facts, media_brief, security_brief, social_brief,
)
from sourceroot.chat.models import (
    Block, CardAction, ChatActionType, CompareDifference, CompareSide, ComparisonCardBlock, HistoryItemBlock,
    HistoryQueryInfo, HistoryResultsBlock, InvestigationCardBlock, InvestigationProgressBlock,
    MediaAuthenticitySummaryBlock, NavigationActionBlock, ReportSummaryBlock, SecuritySummaryBlock, SignalBrief,
)
from sourceroot.investigation.models import InvestigationResult
from sourceroot.persistence.history import SearchRecord
from sourceroot.safe_text import safe_text

LABELS = {
    ChatActionType.OPEN_REPORT: "Open full report",
    ChatActionType.SET_ACTIVE: "Ask about this",
    ChatActionType.EXPLAIN_REPORT: "Summarize report",
    ChatActionType.EXPLAIN_VERDICT: "Why this verdict?",
    ChatActionType.EXPLAIN_EVIDENCE: "Show evidence",
    ChatActionType.EXPLAIN_SOURCE_TRAIL: "Source trail",
    ChatActionType.EXPLAIN_SECURITY: "Security check",
    ChatActionType.EXPLAIN_MEDIA_AUTHENTICITY: "Media authenticity",
    ChatActionType.GET_INVESTIGATION_STATUS: "Check progress",
    ChatActionType.OPEN_NEW_INVESTIGATION: "Open the investigation form",
}

# The stages a person can follow, in the order the pipeline runs them.
PROGRESS_STAGES = (
    "RECEIVED", "UNDERSTANDING_CONTENT", "EXTRACTING_CLAIMS", "SEARCHING_SOURCES", "TRACING_SOURCES",
    "COMPARING_EVIDENCE", "ANALYZING_STANCE", "ANALYZING_SOURCES", "APPLYING_VERDICT", "BUILDING_REPORT",
)
POLL_MS = 3000


def action(kind: ChatActionType, investigation_id: str | None = None) -> CardAction:
    return CardAction(type=kind, investigation_id=investigation_id, label=LABELS[kind])


def open_report_action(investigation_id: str) -> NavigationActionBlock:
    return NavigationActionBlock(
        action=ChatActionType.OPEN_REPORT, investigation_id=investigation_id, label=LABELS[ChatActionType.OPEN_REPORT],
    )


def _card_actions(facts: InvestigationFacts) -> list[CardAction]:
    actions = [action(ChatActionType.OPEN_REPORT, facts.investigation_id)]
    if facts.claims:
        primary = facts.claims[0]
        if primary.verdict is not None and primary.verdict.label:
            actions.append(action(ChatActionType.EXPLAIN_VERDICT, facts.investigation_id))
        if primary.evidence:
            actions.append(action(ChatActionType.EXPLAIN_EVIDENCE, facts.investigation_id))
        if primary.trail or primary.timeline or primary.earliest:
            actions.append(action(ChatActionType.EXPLAIN_SOURCE_TRAIL, facts.investigation_id))
    if facts.security is not None:
        actions.append(action(ChatActionType.EXPLAIN_SECURITY, facts.investigation_id))
    if facts.media is not None:
        actions.append(action(ChatActionType.EXPLAIN_MEDIA_AUTHENTICITY, facts.investigation_id))
    return actions


def progress_block(facts: InvestigationFacts, result: InvestigationResult, *, reused: bool = False,
                   restated: bool = False) -> InvestigationProgressBlock:
    done: list[str] = []
    for event in sorted(result.stage_events, key=lambda item: item.sequence):
        name = event.stage.value
        if event.status == "completed" and name in PROGRESS_STAGES and name not in done:
            done.append(name)
    return InvestigationProgressBlock(
        investigation_id=facts.investigation_id, status=facts.status, title=facts.title,
        current_stage=result.investigation.current_stage.value if result.investigation is not None else "RECEIVED",
        completed_stages=done, restated=restated, reused=reused, poll_after_ms=POLL_MS,
        actions=[action(ChatActionType.OPEN_REPORT, facts.investigation_id)],
    )


def security_block(facts: InvestigationFacts) -> SecuritySummaryBlock:
    """The security result as stored. Also the dedicated card for a run that SECURITY_BLOCKED stopped."""
    security = facts.security
    actions = [action(ChatActionType.OPEN_REPORT, facts.investigation_id)]
    if security is None:
        return SecuritySummaryBlock(
            investigation_id=facts.investigation_id, available=False,
            headline="No security result is stored for this investigation.", actions=actions,
        )
    blocked = bool(security.blocked) or facts.terminal_code == "SECURITY_BLOCKED"
    return SecuritySummaryBlock(
        investigation_id=facts.investigation_id,
        status=str(getattr(security.status, "value", security.status)),
        risk_level=str(getattr(security.risk_level, "value", security.risk_level)),
        headline=safe_text(security.headline or "", limit=200),
        blocked=blocked,
        blocked_reason=safe_text(security.blocked_reason, limit=200) if security.blocked_reason else None,
        why=[safe_text(item, limit=200) for item in security.why[:5]],
        recommended_action=safe_text(security.recommended_action or "", limit=240),
        signals=[
            SignalBrief(code=signal.code, strength=signal.strength, category=str(getattr(signal.category, "value", signal.category)))
            for signal in security.signals[:8]
        ],
        limits=[safe_text(item, limit=160) for item in security.limits[:4]],
        destinations_opened=bool(security.destinations_opened),
        actions=actions,
    )


def media_block(facts: InvestigationFacts) -> MediaAuthenticitySummaryBlock:
    media = facts.media
    actions = [action(ChatActionType.OPEN_REPORT, facts.investigation_id)]
    if media is None:
        return MediaAuthenticitySummaryBlock(investigation_id=facts.investigation_id, available=False, actions=actions)
    return MediaAuthenticitySummaryBlock(
        investigation_id=facts.investigation_id, status=media.status, assessment=media.assessment,
        media_kind=media.media_kind, visual_status=media.visual_status, visual_confidence=media.visual_confidence,
        audio_status=media.audio_status, audio_confidence=media.audio_confidence,
        deepfake_status=media.deepfake_status, deepfake_confidence=media.deepfake_confidence,
        full_media_analyzed=media.full_media_analyzed,
        summary=[safe_text(item, limit=200) for item in media.summary[:6]],
        warnings=[safe_text(item, limit=120) for item in media.warnings[:4]],
        actions=actions,
    )


def card_block(facts: InvestigationFacts, *, reused: bool = False, restated: bool = False) -> InvestigationCardBlock:
    primary = facts.claims[0] if facts.claims else None
    return InvestigationCardBlock(
        investigation_id=facts.investigation_id, status=facts.status, title=facts.title,
        claim=primary.claim if primary is not None else None, claim_count=facts.claim_count,
        input_type=facts.input_type, terminal_code=facts.terminal_code, failure_codes=facts.failure_codes,
        created_at=facts.created_at, completed_at=facts.completed_at,
        verdict=primary.verdict if primary is not None else None,
        evidence=primary.counts if primary is not None else None,
        security=security_brief(facts.security), media_authenticity=media_brief(facts.media),
        social_source=social_brief(facts.social),
        earliest_source=primary.earliest if primary is not None else None,
        primary_source_status=primary.primary_source_status if primary is not None else None,
        limitations=list(primary.limitations) if primary is not None else [],
        warnings=list(facts.warnings), reused=reused, restated=restated, actions=_card_actions(facts),
    )


def investigation_blocks(result: InvestigationResult, *, reused: bool = False, restated: bool = False) -> list[Block]:
    """The block that represents this investigation right now: progress while it runs, otherwise a card.

    A run stopped by the security policy gets the dedicated security card (why it stopped, what was blocked, whether any
    destination was opened) instead of a verdict card, because there is no verdict to show.
    """
    facts = investigation_facts(result)
    if facts.active:
        return [progress_block(facts, result, reused=reused, restated=restated)]
    if facts.terminal_code == "SECURITY_BLOCKED":
        return [security_block(facts)]
    return [card_block(facts, reused=reused, restated=restated)]


def history_block(
    records: list[SearchRecord], *, query: HistoryQueryInfo, ambiguous: bool = False, prompt: str | None = None,
    truncated: bool = False,
) -> HistoryResultsBlock:
    items = [
        HistoryItemBlock(
            ordinal=index, investigation_id=record.id, title=safe_text(record.title, limit=160) or "Untitled investigation",
            status=record.status, verdict_label=record.verdict_label, terminal_code=record.terminal_code,
            input_type=record.input_type, created_at=record.created_at, report_available=record.report_available,
            actions=[action(ChatActionType.OPEN_REPORT, record.id), action(ChatActionType.SET_ACTIVE, record.id)],
        )
        for index, record in enumerate(records, start=1)
    ]
    return HistoryResultsBlock(query=query, items=items, ambiguous=ambiguous, truncated=truncated, prompt=prompt)


def report_summary_block(facts: InvestigationFacts, focus: str, highlights: list[str]) -> ReportSummaryBlock:
    primary = facts.claims[0] if facts.claims else None
    actions = [action(ChatActionType.OPEN_REPORT, facts.investigation_id)]
    return ReportSummaryBlock(
        investigation_id=facts.investigation_id, focus=focus,  # type: ignore[arg-type]
        claim=primary.claim if primary is not None else None,
        verdict=primary.verdict if primary is not None else None,
        highlights=highlights,
        evidence=list(primary.evidence) if primary is not None and focus in {"evidence", "report"} else [],
        source_trail=list(primary.trail) if primary is not None and focus in {"source_trail", "report"} else [],
        limitations=list(primary.limitations) if primary is not None else [],
        claims_total=max(facts.claim_count, len(facts.claims), 1), actions=actions,
    )


def _side(facts: InvestigationFacts) -> CompareSide:
    primary: ClaimFacts | None = facts.claims[0] if facts.claims else None
    return CompareSide(
        investigation_id=facts.investigation_id, title=facts.title, status=facts.status,
        verdict_label=primary.verdict.label if primary is not None and primary.verdict is not None else None,
        created_at=facts.created_at or facts.completed_at,
        sources_examined=primary.counts.sources_examined if primary is not None else 0,
        independent_support_origins=primary.counts.independent_support_origins if primary is not None else 0,
        independent_contradiction_origins=primary.counts.independent_contradiction_origins if primary is not None else 0,
        security_status=str(getattr(facts.security.status, "value", facts.security.status)) if facts.security is not None else None,
        media_assessment=facts.media.assessment if facts.media is not None else None,
        limitations=list(primary.limitations) if primary is not None else [],
    )


def comparison_block(left: InvestigationFacts, right: InvestigationFacts) -> ComparisonCardBlock:
    """A field-by-field difference of two stored investigations. Pure comparison of stored values; no new judgement."""
    a, b = _side(left), _side(right)
    rows = [
        ("Claim", a.title, b.title),
        ("Status", a.status, b.status),
        ("Verdict", a.verdict_label, b.verdict_label),
        ("Sources examined", str(a.sources_examined), str(b.sources_examined)),
        ("Independent supporting origins", str(a.independent_support_origins), str(b.independent_support_origins)),
        ("Independent contradicting origins", str(a.independent_contradiction_origins), str(b.independent_contradiction_origins)),
        ("Security check", a.security_status, b.security_status),
        ("Media authenticity", a.media_assessment, b.media_assessment),
        ("Limitations", ", ".join(a.limitations) or None, ", ".join(b.limitations) or None),
    ]
    differences: list[CompareDifference] = []
    same: list[str] = []
    for name, first, second in rows:
        if first == second:
            if first not in (None, ""):
                same.append(name)
        else:
            differences.append(CompareDifference(field=name, left=first, right=second))
    return ComparisonCardBlock(
        left=a, right=b, differences=differences, same=same,
        actions=[action(ChatActionType.OPEN_REPORT, a.investigation_id), action(ChatActionType.OPEN_REPORT, b.investigation_id)],
    )
