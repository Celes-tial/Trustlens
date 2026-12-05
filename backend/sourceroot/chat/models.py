"""Typed shapes for the TrustLens investigation assistant.

Nothing here is free-form. The assistant can only do what these enums name:

* ``ChatIntent`` is the closed set of things a message can mean. There is no "answer generally" member, so a
  message that is not about TrustLens cannot be routed anywhere that answers it.
* ``ChatToolName`` is the allowlist of operations the backend will run on the assistant's behalf.
* The blocks are the only structured things the assistant returns besides a sentence of text. The assistant never
  writes HTML, a URL or an id of its own: a block carries an investigation id the backend already verified belongs to
  the caller, and the frontend turns a typed action into its own route.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

MESSAGE_MAX_CHARS = 2000
ID_MAX_CHARS = 80
TEXT_MAX_CHARS = 1600


class ChatIntent(str, Enum):
    """Everything a chat message can be. Anything the classifier cannot map to one of these is OUT_OF_SCOPE."""

    CREATE_INVESTIGATION = "CREATE_INVESTIGATION"
    SEARCH_INVESTIGATIONS = "SEARCH_INVESTIGATIONS"
    LIST_RECENT_INVESTIGATIONS = "LIST_RECENT_INVESTIGATIONS"
    GET_INVESTIGATION = "GET_INVESTIGATION"
    GET_INVESTIGATION_STATUS = "GET_INVESTIGATION_STATUS"
    EXPLAIN_REPORT = "EXPLAIN_REPORT"
    EXPLAIN_VERDICT = "EXPLAIN_VERDICT"
    EXPLAIN_EVIDENCE = "EXPLAIN_EVIDENCE"
    EXPLAIN_SOURCE_TRAIL = "EXPLAIN_SOURCE_TRAIL"
    EXPLAIN_SECURITY = "EXPLAIN_SECURITY"
    EXPLAIN_MEDIA_AUTHENTICITY = "EXPLAIN_MEDIA_AUTHENTICITY"
    COMPARE_INVESTIGATIONS = "COMPARE_INVESTIGATIONS"
    NAVIGATE_REPORT = "NAVIGATE_REPORT"
    TRUSTLENS_HELP = "TRUSTLENS_HELP"
    CLARIFY_INVESTIGATION = "CLARIFY_INVESTIGATION"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


# Intents that talk about one existing investigation and so need one to be resolved first.
SINGLE_INVESTIGATION_INTENTS = frozenset({
    ChatIntent.GET_INVESTIGATION, ChatIntent.GET_INVESTIGATION_STATUS, ChatIntent.EXPLAIN_REPORT,
    ChatIntent.EXPLAIN_VERDICT, ChatIntent.EXPLAIN_EVIDENCE, ChatIntent.EXPLAIN_SOURCE_TRAIL,
    ChatIntent.EXPLAIN_SECURITY, ChatIntent.EXPLAIN_MEDIA_AUTHENTICITY, ChatIntent.NAVIGATE_REPORT,
})
EXPLAIN_INTENTS = frozenset({
    ChatIntent.EXPLAIN_REPORT, ChatIntent.EXPLAIN_VERDICT, ChatIntent.EXPLAIN_EVIDENCE,
    ChatIntent.EXPLAIN_SOURCE_TRAIL, ChatIntent.EXPLAIN_SECURITY, ChatIntent.EXPLAIN_MEDIA_AUTHENTICITY,
})


class ChatToolName(str, Enum):
    """The allowlist. No SQL, no web search, no shell, no filesystem, no arbitrary HTTP, no free-form answering."""

    CREATE_INVESTIGATION = "create_investigation"
    GET_INVESTIGATION = "get_investigation"
    GET_INVESTIGATION_STATUS = "get_investigation_status"
    GET_REPORT = "get_report"
    SEARCH_INVESTIGATIONS = "search_investigations"
    LIST_RECENT_INVESTIGATIONS = "list_recent_investigations"
    COMPARE_INVESTIGATIONS = "compare_investigations"


class ChatActionType(str, Enum):
    """What a button on a card does. The frontend maps OPEN_REPORT to its own report route."""

    OPEN_REPORT = "OPEN_REPORT"
    SET_ACTIVE = "SET_ACTIVE"
    EXPLAIN_REPORT = "EXPLAIN_REPORT"
    EXPLAIN_VERDICT = "EXPLAIN_VERDICT"
    EXPLAIN_EVIDENCE = "EXPLAIN_EVIDENCE"
    EXPLAIN_SOURCE_TRAIL = "EXPLAIN_SOURCE_TRAIL"
    EXPLAIN_SECURITY = "EXPLAIN_SECURITY"
    EXPLAIN_MEDIA_AUTHENTICITY = "EXPLAIN_MEDIA_AUTHENTICITY"
    GET_INVESTIGATION_STATUS = "GET_INVESTIGATION_STATUS"
    OPEN_NEW_INVESTIGATION = "OPEN_NEW_INVESTIGATION"


# Actions a client may send in place of a message. They carry an investigation id that the backend checks against
# the caller before anything happens, and they skip the classifier because they carry no free text.
CLIENT_ACTIONS = frozenset({
    ChatActionType.OPEN_REPORT, ChatActionType.SET_ACTIVE, ChatActionType.EXPLAIN_REPORT,
    ChatActionType.EXPLAIN_VERDICT, ChatActionType.EXPLAIN_EVIDENCE, ChatActionType.EXPLAIN_SOURCE_TRAIL,
    ChatActionType.EXPLAIN_SECURITY, ChatActionType.EXPLAIN_MEDIA_AUTHENTICITY,
    ChatActionType.GET_INVESTIGATION_STATUS,
})
ACTION_INTENT = {
    ChatActionType.OPEN_REPORT: ChatIntent.NAVIGATE_REPORT,
    ChatActionType.SET_ACTIVE: ChatIntent.GET_INVESTIGATION,
    ChatActionType.EXPLAIN_REPORT: ChatIntent.EXPLAIN_REPORT,
    ChatActionType.EXPLAIN_VERDICT: ChatIntent.EXPLAIN_VERDICT,
    ChatActionType.EXPLAIN_EVIDENCE: ChatIntent.EXPLAIN_EVIDENCE,
    ChatActionType.EXPLAIN_SOURCE_TRAIL: ChatIntent.EXPLAIN_SOURCE_TRAIL,
    ChatActionType.EXPLAIN_SECURITY: ChatIntent.EXPLAIN_SECURITY,
    ChatActionType.EXPLAIN_MEDIA_AUTHENTICITY: ChatIntent.EXPLAIN_MEDIA_AUTHENTICITY,
    ChatActionType.GET_INVESTIGATION_STATUS: ChatIntent.GET_INVESTIGATION_STATUS,
}


# --- request ---------------------------------------------------------------------------------------------------


class ClientContext(BaseModel):
    """What only the browser knows. Used to read "last week" in the person's own time zone."""

    model_config = ConfigDict(extra="forbid")

    utc_offset_minutes: int | None = Field(default=None, ge=-840, le=840)
    timezone: str | None = Field(default=None, max_length=64)


class ChatActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ChatActionType
    investigation_id: str = Field(min_length=1, max_length=ID_MAX_CHARS)


class AttachmentRef(BaseModel):
    """Reserved. A later version can point a message at an input the ingestion pipeline already holds
    (an uploaded file, a shared link). No upload happens in chat, and a non-empty list is refused today."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["investigation_input"]
    reference_id: str = Field(min_length=1, max_length=ID_MAX_CHARS)


class ChatRequest(BaseModel):
    """``owner_id`` is not a field and is not accepted: the caller is the authenticated user, always."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = Field(default=None, max_length=ID_MAX_CHARS)
    message: str | None = Field(default=None, max_length=MESSAGE_MAX_CHARS)
    action: ChatActionRequest | None = None
    client: ClientContext | None = None
    attachments: list[AttachmentRef] = Field(default_factory=list)


# --- blocks ----------------------------------------------------------------------------------------------------


class CardAction(BaseModel):
    """A button. ``label`` is chosen by the backend from a fixed list, never by the model."""

    type: ChatActionType
    investigation_id: str | None = None
    label: str


class VerdictInfo(BaseModel):
    label: str | None = None
    status: str | None = None
    reason_codes: list[str] = Field(default_factory=list)


class EvidenceCounts(BaseModel):
    sources_examined: int = 0
    sources_with_evidence: int = 0
    support_passages: int = 0
    contradict_passages: int = 0
    independent_support_origins: int = 0
    independent_contradiction_origins: int = 0


class SecurityBrief(BaseModel):
    status: str
    risk_level: str
    headline: str = ""
    blocked: bool = False


class MediaBrief(BaseModel):
    status: str
    assessment: str
    media_kind: str


class SocialBrief(BaseModel):
    platform: str
    author_handle: str | None = None
    status: str
    wording_status: str
    recovery_confidence: str


class SourceBrief(BaseModel):
    title: str | None = None
    published_date: str | None = None
    status: str | None = None


class InvestigationCardBlock(BaseModel):
    type: Literal["investigation_card"] = "investigation_card"
    investigation_id: str
    status: str
    title: str
    claim: str | None = None
    claim_count: int = 0
    input_type: str = "text"
    terminal_code: str | None = None
    failure_codes: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    completed_at: datetime | None = None
    verdict: VerdictInfo | None = None
    evidence: EvidenceCounts | None = None
    security: SecurityBrief | None = None
    media_authenticity: MediaBrief | None = None
    social_source: SocialBrief | None = None
    earliest_source: SourceBrief | None = None
    primary_source_status: str | None = None
    limitations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    reused: bool = False
    restated: bool = False
    actions: list[CardAction] = Field(default_factory=list)


class InvestigationProgressBlock(BaseModel):
    type: Literal["investigation_progress"] = "investigation_progress"
    investigation_id: str
    status: str
    title: str
    current_stage: str
    completed_stages: list[str] = Field(default_factory=list)
    restated: bool = False
    reused: bool = False
    poll_after_ms: int = 3000
    actions: list[CardAction] = Field(default_factory=list)


class HistoryQueryInfo(BaseModel):
    """The search as the backend ran it, so the person can see how "last week" was read."""

    topic: str | None = None
    status: str | None = None
    verdict: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    date_label: str | None = None


class HistoryItemBlock(BaseModel):
    ordinal: int
    investigation_id: str
    title: str
    status: str
    verdict_label: str | None = None
    terminal_code: str | None = None
    input_type: str = "text"
    created_at: datetime
    report_available: bool = False
    actions: list[CardAction] = Field(default_factory=list)


class HistoryResultsBlock(BaseModel):
    type: Literal["history_results"] = "history_results"
    query: HistoryQueryInfo = Field(default_factory=HistoryQueryInfo)
    items: list[HistoryItemBlock] = Field(default_factory=list)
    ambiguous: bool = False
    truncated: bool = False
    prompt: str | None = None


class EvidenceLine(BaseModel):
    source_title: str | None = None
    source_url: str | None = None
    stance: str | None = None
    quote: str | None = None
    source_role: str | None = None
    independence: str | None = None
    decisive: bool = False


class TrailLine(BaseModel):
    from_source: str | None = None
    relation: str
    to_source: str | None = None
    basis: str = ""


class ReportSummaryBlock(BaseModel):
    type: Literal["report_summary"] = "report_summary"
    investigation_id: str
    focus: Literal["report", "verdict", "evidence", "source_trail"] = "report"
    claim: str | None = None
    verdict: VerdictInfo | None = None
    highlights: list[str] = Field(default_factory=list)
    evidence: list[EvidenceLine] = Field(default_factory=list)
    source_trail: list[TrailLine] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    claims_total: int = 1
    actions: list[CardAction] = Field(default_factory=list)


class CompareSide(BaseModel):
    investigation_id: str
    title: str
    status: str
    verdict_label: str | None = None
    created_at: datetime | None = None
    sources_examined: int = 0
    independent_support_origins: int = 0
    independent_contradiction_origins: int = 0
    security_status: str | None = None
    media_assessment: str | None = None
    limitations: list[str] = Field(default_factory=list)


class CompareDifference(BaseModel):
    field: str
    left: str | None = None
    right: str | None = None


class ComparisonCardBlock(BaseModel):
    type: Literal["comparison_card"] = "comparison_card"
    left: CompareSide
    right: CompareSide
    differences: list[CompareDifference] = Field(default_factory=list)
    same: list[str] = Field(default_factory=list)
    actions: list[CardAction] = Field(default_factory=list)


class SignalBrief(BaseModel):
    code: str
    strength: str
    category: str | None = None


class SecuritySummaryBlock(BaseModel):
    type: Literal["security_summary"] = "security_summary"
    investigation_id: str
    available: bool = True
    status: str | None = None
    risk_level: str | None = None
    headline: str = ""
    blocked: bool = False
    blocked_reason: str | None = None
    why: list[str] = Field(default_factory=list)
    recommended_action: str = ""
    signals: list[SignalBrief] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    destinations_opened: bool = False
    note: str = "Security checks look at how risky the content is to interact with. They are separate from the claim verdict."
    actions: list[CardAction] = Field(default_factory=list)


class MediaAuthenticitySummaryBlock(BaseModel):
    type: Literal["media_authenticity_summary"] = "media_authenticity_summary"
    investigation_id: str
    available: bool = True
    status: str | None = None
    assessment: str | None = None
    media_kind: str | None = None
    visual_status: str | None = None
    visual_confidence: float | None = None
    audio_status: str | None = None
    audio_confidence: float | None = None
    deepfake_status: str | None = None
    deepfake_confidence: float | None = None
    full_media_analyzed: bool = False
    summary: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    note: str = ("Media authenticity is about the picture, video or voice itself. It is separate from the claim "
                 "verdict: AI-made media can show a true claim and genuine media can show a false one.")
    actions: list[CardAction] = Field(default_factory=list)


class NavigationActionBlock(BaseModel):
    type: Literal["navigation_action"] = "navigation_action"
    action: ChatActionType
    investigation_id: str | None = None
    label: str


Block = Annotated[
    Union[
        InvestigationCardBlock, InvestigationProgressBlock, HistoryResultsBlock, ReportSummaryBlock,
        ComparisonCardBlock, SecuritySummaryBlock, MediaAuthenticitySummaryBlock, NavigationActionBlock,
    ],
    Field(discriminator="type"),
]

BLOCK_TYPES = (
    "investigation_card", "investigation_progress", "history_results", "report_summary", "comparison_card",
    "security_summary", "media_authenticity_summary", "navigation_action",
)


# --- response --------------------------------------------------------------------------------------------------


class ChatMessageView(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    text: str
    intent: ChatIntent | None = None
    investigation_id: str | None = None
    blocks: list[Block] = Field(default_factory=list)
    attachments: list[AttachmentRef] = Field(default_factory=list)
    created_at: datetime


class ChatResponse(BaseModel):
    conversation_id: str
    message: ChatMessageView
    intent: ChatIntent
    active_investigation_id: str | None = None
    # True when no language model was available, so the reply is a fixed message. The standard form still works.
    degraded: bool = False
    # True when this request was a retry of one already answered; nothing was run a second time.
    replayed: bool = False


class ConversationView(BaseModel):
    id: str
    title: str | None = None
    active_investigation_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ConversationList(BaseModel):
    conversations: list[ConversationView]


class ConversationDetail(BaseModel):
    conversation: ConversationView
    messages: list[ChatMessageView]
