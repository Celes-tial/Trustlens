"""The chat orchestrator: one turn of conversation, from message to saved reply.

    message -> pre-gate -> intent classifier -> backend validation -> allowlisted tool -> stored result
            -> structured blocks (+ an explanation phrased from the stored facts) -> saved turn

The classifier chooses an intent from a closed set. Everything after that is decided here, by the backend:
which investigation is meant (resolved only among the caller's own), what text may be investigated, what a tool may
do. Nothing the model returns is trusted as an id, an owner, a URL or an answer. A message that is not about
TrustLens ends at a fixed template before any tool runs and before any generation.

The caller is always the authenticated user (``owner_id``), passed in by the route. The model never names one.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from pydantic import TypeAdapter, ValidationError

from sourceroot.chat import blocks as B
from sourceroot.chat import templates as T
from sourceroot.chat.dates import DateError, DateKind, person_tz, resolve_window
from sourceroot.chat.explain import Explanation, explain
from sourceroot.chat.facts import investigation_facts, security_of, media_of, social_of, title_of
from sourceroot.chat.intents import (
    ActiveSummary, ClassifierInvalid, ClassifierState, ClassifierUnavailable, IntentClassifier, IntentDecision,
    ListedItem, ReferenceKind,
)
from sourceroot.chat.metrics import METRICS
from sourceroot.chat.models import (
    ACTION_INTENT, CLIENT_ACTIONS, EXPLAIN_INTENTS, MESSAGE_MAX_CHARS, SINGLE_INVESTIGATION_INTENTS, Block,
    ChatActionType, ChatIntent, ChatMessageView, ChatRequest, ChatResponse, ConversationView, HistoryQueryInfo,
    AttachmentRef,
)
from sourceroot.chat.ratelimit import Pause, SlidingWindow
from sourceroot.chat.statement import build_statement, extract_urls, injection_reason, is_work_on_other_text
from sourceroot.chat.store import (
    UNSET, ChatStore, ConversationNotFound, ConversationRecord, DuplicateExchange, MessageRecord, NewMessage, key_digest,
)
from sourceroot.chat.tools import ChatTools, Created, ToolError
from sourceroot.config import Settings
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.persistence.history import SearchRecord, search_terms
from sourceroot.pipeline.timing import log_timing

import re

_BLOCKS = TypeAdapter(list[Block])
_ACTIVE = frozenset({InvestigationStatus.QUEUED, InvestigationStatus.RUNNING})
_REMEMBERED = 5


class ChatRequestError(Exception):
    """A request the API refuses outright. ``status`` and ``detail`` become the HTTP error body."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class Turn:
    text: str
    intent: ChatIntent
    blocks: list[Any] = field(default_factory=list)
    investigation_id: str | None = None
    active: Any = UNSET
    listed: Any = UNSET
    degraded: bool = False


@dataclass
class _Context:
    owner: str
    conversation: ConversationRecord | None
    tools: ChatTools
    now: datetime
    tz: Any
    active: InvestigationResult | None
    listed_ids: list[str]
    # The API-wide submission limit shared with POST /api/investigations; None when the caller is not an HTTP request.
    create_gate: Callable[[], bool] | None = None


class _Clarify(Exception):
    """The message needs an investigation the backend cannot pick on its own."""


class _Choices(Exception):
    def __init__(self, records: list[SearchRecord], query: HistoryQueryInfo):
        self.records = records
        self.query = query


class _NoMatch(Exception):
    def __init__(self, query: HistoryQueryInfo):
        self.query = query


class ChatOrchestrator:
    def __init__(
        self,
        *,
        chat_store: ChatStore,
        store,
        queue,
        coordinator,
        settings: Settings,
        classifier: IntentClassifier,
        explainer_client=None,
        create_limiter: SlidingWindow | None = None,
        explain_pause: Pause | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.chat_store = chat_store
        self.store = store
        self.queue = queue
        self.coordinator = coordinator
        self.settings = settings
        self.classifier = classifier
        self.explainer_client = explainer_client
        self.create_limiter = create_limiter or SlidingWindow(settings.chat_create_limit_per_minute)
        self.explain_pause = explain_pause or Pause(2, settings.chat_explain_cooldown_s)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # -- entry point ------------------------------------------------------------------------------------------

    def handle(
        self,
        owner_id: str,
        request: ChatRequest,
        *,
        idempotency_key: str | None = None,
        create_gate: Callable[[], bool] | None = None,
    ) -> ChatResponse:
        started = time.perf_counter()
        METRICS.add("chat_messages")
        message, action = self._validate(request)
        conversation = None
        if request.conversation_id:
            conversation = self.chat_store.get_conversation(request.conversation_id, owner_id)
            if conversation is None:
                raise ChatRequestError(404, "conversation not found")
        digest = None
        if idempotency_key and conversation is not None:
            digest = key_digest(owner_id, conversation.id, idempotency_key)
            replay = self.chat_store.find_exchange(conversation.id, owner_id, digest)
            if replay is not None:
                METRICS.add("chat_replays")
                return self._response(conversation, replay[1], replayed=True)

        tools = ChatTools(
            store=self.store, queue=self.queue, coordinator=self.coordinator, settings=self.settings, owner_id=owner_id,
        )
        client = request.client
        tz = person_tz(client.timezone if client else None, client.utc_offset_minutes if client else None)
        context = _Context(
            owner=owner_id, conversation=conversation, tools=tools, now=self.clock(), tz=tz,
            active=self._load_active(conversation, tools),
            listed_ids=list(conversation.last_results) if conversation else [],
            create_gate=create_gate,
        )
        if action is not None:
            turn = self._run_action(context, request.action.type, request.action.investigation_id)  # type: ignore[union-attr]
            user_text = B.LABELS.get(request.action.type, request.action.type.value)  # type: ignore[union-attr]
        else:
            turn = self._run_message(context, message or "", idempotency_key)
            user_text = message or ""
        METRICS.intent(turn.intent.value)
        if turn.intent is ChatIntent.OUT_OF_SCOPE:
            METRICS.add("chat_out_of_scope")
        if (
            turn.active is UNSET and context.active is None
            and conversation is not None and conversation.active_investigation_id
        ):
            # The stored active id no longer resolves to one of the caller's own investigations (deleted, or state that
            # was tampered with). Forget it, so it is neither used again nor echoed back to the client.
            turn.active = None

        conversation = conversation or self._new_conversation(owner_id)
        blocks_json = [block.model_dump(mode="json") for block in turn.blocks]
        try:
            _user, assistant = self.chat_store.append_exchange(
                conversation.id, owner_id,
                user=NewMessage(
                    role="user", text=user_text, intent=turn.intent.value, investigation_id=turn.investigation_id,
                    attachments=[a.model_dump() for a in request.attachments],
                ),
                assistant=NewMessage(
                    role="assistant", text=turn.text, intent=turn.intent.value,
                    investigation_id=turn.investigation_id, blocks=blocks_json,
                ),
                idempotency_digest=digest or (
                    key_digest(owner_id, conversation.id, idempotency_key) if idempotency_key else None
                ),
                active_investigation_id=turn.active, last_results=turn.listed,
            )
        except DuplicateExchange:
            # A concurrent retry finished first. Return its answer; this run's investigation (if any) was the same one.
            replay = self.chat_store.find_exchange(
                conversation.id, owner_id, key_digest(owner_id, conversation.id, idempotency_key or ""),
            )
            if replay is None:
                raise ChatRequestError(409, "that message is already being processed") from None
            METRICS.add("chat_replays")
            return self._response(conversation, replay[1], replayed=True)
        except ConversationNotFound:
            raise ChatRequestError(404, "conversation not found") from None

        elapsed = (time.perf_counter() - started) * 1000.0
        METRICS.add("chat_total_ms", elapsed)
        log_timing("chat_turn", intent=turn.intent.value, ms=round(elapsed, 1), degraded=turn.degraded,
                   blocks=[b.type for b in turn.blocks])
        refreshed = self.chat_store.get_conversation(conversation.id, owner_id) or conversation
        return self._response(refreshed, assistant, degraded=turn.degraded)

    # -- views ------------------------------------------------------------------------------------------------

    def message_view(self, record: MessageRecord, owner_id: str, *, refresh: bool = True) -> ChatMessageView:
        """A stored message as the API returns it. Investigation cards are rebuilt from the current stored result so a
        progress card from an hour ago reads as finished, never stale."""
        blocks = self._load_blocks(record.blocks)
        if refresh:
            blocks = [self._refresh_block(block, owner_id) for block in blocks]
        attachments = []
        for item in record.attachments:
            try:
                attachments.append(AttachmentRef.model_validate(item))
            except ValidationError:
                continue
        try:
            intent = ChatIntent(record.intent) if record.intent else None
        except ValueError:
            intent = None
        return ChatMessageView(
            id=record.id, role=record.role, text=record.text, intent=intent,  # type: ignore[arg-type]
            investigation_id=record.investigation_id, blocks=blocks, attachments=attachments, created_at=record.created_at,
        )

    def card(self, owner_id: str, investigation_id: str) -> list[Block] | None:
        """The current block for one of the caller's investigations (the progress card, then the finished card)."""
        tools = ChatTools(
            store=self.store, queue=self.queue, coordinator=self.coordinator, settings=self.settings, owner_id=owner_id,
        )
        try:
            result = tools.call("get_investigation", investigation_id=investigation_id)
        except ToolError:
            return None
        return B.investigation_blocks(result)

    @staticmethod
    def conversation_view(record: ConversationRecord) -> ConversationView:
        return ConversationView(
            id=record.id, title=record.title, active_investigation_id=record.active_investigation_id,
            created_at=record.created_at, updated_at=record.updated_at,
        )

    def _response(self, conversation: ConversationRecord, assistant: MessageRecord, *, replayed: bool = False,
                  degraded: bool = False) -> ChatResponse:
        view = self.message_view(assistant, conversation.owner_id, refresh=replayed)
        try:
            intent = ChatIntent(assistant.intent or ChatIntent.OUT_OF_SCOPE.value)
        except ValueError:
            intent = ChatIntent.OUT_OF_SCOPE
        return ChatResponse(
            conversation_id=conversation.id, message=view, intent=intent,
            active_investigation_id=conversation.active_investigation_id, degraded=degraded, replayed=replayed,
        )

    def _load_blocks(self, raw: list[dict]) -> list[Any]:
        blocks: list[Any] = []
        for item in raw:
            try:
                blocks.extend(_BLOCKS.validate_python([item]))
            except ValidationError:
                continue
        return blocks

    def _refresh_block(self, block: Any, owner_id: str) -> Any:
        if block.type not in {"investigation_progress", "investigation_card"}:
            return block
        fresh = self.card(owner_id, block.investigation_id)
        if not fresh:
            return block
        new = fresh[0]
        if hasattr(new, "reused") and hasattr(block, "reused"):
            new.reused = block.reused
        if hasattr(new, "restated") and hasattr(block, "restated"):
            new.restated = block.restated
        return new

    # -- validation -------------------------------------------------------------------------------------------

    @staticmethod
    def _validate(request: ChatRequest) -> tuple[str | None, Any]:
        if request.attachments:
            raise ChatRequestError(422, "attachments are not supported yet")
        message = request.message.strip() if isinstance(request.message, str) else None
        if request.action is not None and message:
            raise ChatRequestError(422, "send either a message or an action")
        if request.action is not None:
            if request.action.type not in CLIENT_ACTIONS:
                raise ChatRequestError(422, "that action is not available")
            return None, request.action
        if not message:
            raise ChatRequestError(422, "message is required")
        if len(message) > MESSAGE_MAX_CHARS:
            raise ChatRequestError(422, "message is too long")
        return message, None

    def _new_conversation(self, owner_id: str) -> ConversationRecord:
        METRICS.add("chat_conversations")
        return self.chat_store.create_conversation(owner_id)

    def _load_active(self, conversation: ConversationRecord | None, tools: ChatTools) -> InvestigationResult | None:
        if conversation is None or not conversation.active_investigation_id:
            return None
        try:
            return tools.call("get_investigation", investigation_id=conversation.active_investigation_id)
        except ToolError:
            return None

    # -- actions (buttons: no free text, no classifier) -------------------------------------------------------

    def _run_action(self, ctx: _Context, kind: ChatActionType, investigation_id: str) -> Turn:
        intent = ACTION_INTENT[kind]
        try:
            result = ctx.tools.call("get_investigation", investigation_id=investigation_id)
        except ToolError:
            return Turn(T.NOT_FOUND, intent)
        turn = self._single(ctx, intent, result, question=None)
        if kind is ChatActionType.SET_ACTIVE:
            turn.text = T.SET_ACTIVE
        return turn

    # -- messages ---------------------------------------------------------------------------------------------

    def _run_message(self, ctx: _Context, message: str, idempotency_key: str | None) -> Turn:
        # 1. Direct attempts to re-purpose the assistant or reach other users' data stop here, before any model.
        if injection_reason(message):
            return Turn(T.OUT_OF_SCOPE, ChatIntent.OUT_OF_SCOPE)
        # 2. A message that is only a link needs no model: it is a request to investigate that link.
        urls = extract_urls(message)
        if len(urls) == 1 and message.strip().rstrip(".,;!?") == urls[0]:
            return self._create(ctx, IntentDecision(intent=ChatIntent.CREATE_INVESTIGATION), message, idempotency_key)
        # 3. Classify.
        try:
            decision = self.classifier.classify(message, self._classifier_state(ctx))
        except ClassifierUnavailable:
            METRICS.add("chat_classifier_failures")
            return Turn(T.DEGRADED, ChatIntent.OUT_OF_SCOPE, degraded=True)
        except ClassifierInvalid:
            METRICS.add("chat_classifier_failures")
            return Turn(T.UNINTERPRETABLE, ChatIntent.OUT_OF_SCOPE)
        decision = self._normalize(decision, message, ctx.active)
        if (decision.intent in EXPLAIN_INTENTS or decision.intent is ChatIntent.COMPARE_INVESTIGATIONS) and is_work_on_other_text(message):
            # "Summarize this paragraph for me: ..." / "..., so please write a haiku about it" is a job on other text. However the
            # model filed it, it is not a question about a stored investigation.
            return Turn(T.OUT_OF_SCOPE, ChatIntent.OUT_OF_SCOPE)
        return self._dispatch(ctx, decision, message, idempotency_key)

    @staticmethod
    def _normalize(decision: IntentDecision, message: str, active: InvestigationResult | None = None) -> IntentDecision:
        """Backend corrections to a model decision that cannot be right."""
        if decision.intent is ChatIntent.COMPARE_INVESTIGATIONS and _LAST_TWO.search(message):
            # "Compare my last two investigations": the two most recent, whether or not a list was shown.
            return decision.model_copy(update={"reference": ReferenceKind.LATEST, "compare_ordinals": []})
        subject = _named_subject(message) if not decision.topic else None
        if subject and decision.reference in (ReferenceKind.NONE, ReferenceKind.ACTIVE, ReferenceKind.LATEST) and (
            decision.intent in SINGLE_INVESTIGATION_INTENTS or decision.intent is ChatIntent.CLARIFY_INVESTIGATION
        ):
            # "Was the TikTok one safe?": the model often answers "latest" or "active" without the topic. The person named
            # which investigation they mean, so look for it in their own history (the current one is kept if it matches).
            if active is not None and _mentions(active, search_terms(subject)):
                update: dict[str, Any] = {"reference": ReferenceKind.ACTIVE}
            else:
                update = {"reference": ReferenceKind.SEARCH, "topic": subject}
            if decision.intent is ChatIntent.CLARIFY_INVESTIGATION:
                update["intent"] = ChatIntent.EXPLAIN_REPORT if _EXPLAIN_WORDS.search(message) else ChatIntent.GET_INVESTIGATION
            return decision.model_copy(update=update)
        has_url = bool(extract_urls(message))
        if has_url and decision.intent in EXPLAIN_INTENTS and decision.reference in (ReferenceKind.NONE,):
            # An explanation of a link the person has not investigated yet is a request to investigate it.
            return decision.model_copy(update={"intent": ChatIntent.CREATE_INVESTIGATION})
        if decision.intent in SINGLE_INVESTIGATION_INTENTS and decision.reference is ReferenceKind.NONE and (
            decision.topic or decision.date_kind is not DateKind.NONE
        ):
            return decision.model_copy(update={"reference": ReferenceKind.SEARCH})
        return decision

    def _classifier_state(self, ctx: _Context) -> ClassifierState:
        local = ctx.now.astimezone(ctx.tz)
        active = None
        if ctx.active is not None:
            active = ActiveSummary(
                title=title_of(ctx.active), status=ctx.active.status.value,
                has_security=security_of(ctx.active) is not None, has_media=media_of(ctx.active) is not None,
                has_social=social_of(ctx.active) is not None,
            )
        listed: list[ListedItem] = []
        for index, investigation_id in enumerate(ctx.listed_ids[:_REMEMBERED], start=1):
            try:
                result = ctx.tools.call("get_investigation", investigation_id=investigation_id)
            except ToolError:
                continue
            listed.append(ListedItem(
                ordinal=index, title=title_of(result)[:80], status=result.status.value,
                date=(result.completed_at or ctx.now).date().isoformat(),
            ))
        return ClassifierState(today=local.date().isoformat(), weekday=local.strftime("%A"), active=active, listed=listed)

    # -- dispatch ---------------------------------------------------------------------------------------------

    def _dispatch(self, ctx: _Context, decision: IntentDecision, message: str, idempotency_key: str | None) -> Turn:
        intent = decision.intent
        try:
            if intent is ChatIntent.OUT_OF_SCOPE:
                return Turn(T.OUT_OF_SCOPE, intent)
            if intent is ChatIntent.TRUSTLENS_HELP:
                return Turn(T.help_text(self.settings), intent)
            if intent is ChatIntent.CREATE_INVESTIGATION:
                return self._create(ctx, decision, message, idempotency_key)
            if intent in {ChatIntent.SEARCH_INVESTIGATIONS, ChatIntent.LIST_RECENT_INVESTIGATIONS}:
                return self._history(ctx, decision)
            if intent is ChatIntent.COMPARE_INVESTIGATIONS:
                return self._compare(ctx, decision)
            if intent is ChatIntent.CLARIFY_INVESTIGATION:
                raise _Clarify
            if intent in SINGLE_INVESTIGATION_INTENTS:
                result = self._resolve_one(ctx, decision)
                return self._single(ctx, intent, result, question=message)
        except _Clarify:
            return self._clarify(ctx)
        except _Choices as choices:
            return self._choices(choices, intent)
        except _NoMatch as none:
            return Turn(self._no_match_text(none.query), intent, blocks=[B.history_block([], query=none.query)])
        except DateError:
            return Turn(T.DATE_UNCLEAR, ChatIntent.CLARIFY_INVESTIGATION)
        except ToolError as error:
            return self._tool_failure(error, intent)
        return Turn(T.OUT_OF_SCOPE, ChatIntent.OUT_OF_SCOPE)

    # -- create -----------------------------------------------------------------------------------------------

    def _create(self, ctx: _Context, decision: IntentDecision, message: str, idempotency_key: str | None) -> Turn:
        urls = extract_urls(message)
        restated = False
        if urls:
            args: dict[str, Any] = {"url": urls[0]}
        else:
            statement = build_statement(message, decision.claim_statement)
            if statement.status == "TASK":
                return Turn(T.OUT_OF_SCOPE, ChatIntent.OUT_OF_SCOPE)
            if statement.status != "OK":
                METRICS.add("chat_clarifications")
                return Turn(T.NOT_CHECKABLE, ChatIntent.CLARIFY_INVESTIGATION)
            args = {"text": statement.text}
            restated = statement.restated
        if not self.create_limiter.allow(ctx.owner) or (ctx.create_gate is not None and not ctx.create_gate()):
            METRICS.add("chat_rate_limited")
            return Turn(T.CREATE_RATE_LIMITED, ChatIntent.CREATE_INVESTIGATION)
        if idempotency_key:
            args["idempotency_key"] = f"chat:{idempotency_key}"[:200]
        METRICS.add("chat_create_investigation")
        try:
            created: Created = ctx.tools.call("create_investigation", **args)
        except ToolError as error:
            return self._tool_failure(error, ChatIntent.CREATE_INVESTIGATION)
        result = created.result
        done = result.status not in _ACTIVE
        reused = (not created.created) and done
        if created.created:
            text = T.STARTED_RESTATED.format(claim=args["text"]) if restated else T.STARTED
        elif done:
            text = T.REUSED
        else:
            text = T.ALREADY_RUNNING
        return Turn(
            text, ChatIntent.CREATE_INVESTIGATION,
            blocks=B.investigation_blocks(result, reused=reused, restated=restated),
            investigation_id=result.investigation_id, active=result.investigation_id,
        )

    # -- history ----------------------------------------------------------------------------------------------

    def _query(self, ctx: _Context, decision: IntentDecision, *, limit: int | None = None) -> tuple[dict[str, Any], HistoryQueryInfo]:
        window = resolve_window(
            decision.date_kind, decision.date_relative, decision.date_n, decision.date_from, decision.date_to,
            now=ctx.now, tz=ctx.tz,
        )
        terms = search_terms(decision.topic)
        cap = max(1, min(decision.limit or self.settings.chat_history_max_results, 10))
        args: dict[str, Any] = {"terms": terms, "limit": limit or cap}
        if decision.status:
            args["statuses"] = (decision.status,)
        if decision.verdict:
            args["verdict"] = decision.verdict
        if window is not None:
            args["date_from"], args["date_to"] = window.start, window.end
        info = HistoryQueryInfo(
            topic=" ".join(terms) or None, status=decision.status, verdict=decision.verdict,
            date_from=window.start if window else None, date_to=window.end if window else None,
            date_label=window.label if window else None,
        )
        return args, info

    def _history(self, ctx: _Context, decision: IntentDecision) -> Turn:
        METRICS.add("chat_history_search")
        args, info = self._query(ctx, decision)
        filtered = bool(args["terms"] or "statuses" in args or "verdict" in args or "date_from" in args or "date_to" in args)
        if decision.intent is ChatIntent.LIST_RECENT_INVESTIGATIONS or not filtered:
            records = ctx.tools.call("list_recent_investigations", limit=args["limit"])
        else:
            records = ctx.tools.call("search_investigations", **args)
        if not records:
            return Turn(self._no_match_text(info), decision.intent, blocks=[B.history_block([], query=info)])
        block = B.history_block(records, query=info, truncated=len(records) >= args["limit"])
        return Turn(
            self._history_text(len(records), info), decision.intent, blocks=[block],
            listed=[record.id for record in records],
        )

    @staticmethod
    def _history_text(count: int, info: HistoryQueryInfo) -> str:
        noun = "investigation" if count == 1 else "investigations"
        parts = []
        if info.topic:
            parts.append(f"about \u201c{info.topic}\u201d")
        if info.status:
            parts.append(f"with status {info.status.lower()}")
        if info.verdict:
            parts.append(f"with verdict {info.verdict.lower().replace('_', ' ')}")
        if info.date_label:
            parts.append(f"from {info.date_label}")
        tail = " " + " ".join(parts) if parts else ""
        return f"Here {'is' if count == 1 else 'are'} {count} of your {noun}{tail}. Select one to open it or ask about it."

    @staticmethod
    def _no_match_text(info: HistoryQueryInfo) -> str:
        bits = []
        if info.topic:
            bits.append(f"about \u201c{info.topic}\u201d")
        if info.date_label:
            bits.append(f"from {info.date_label}")
        return T.NO_MATCH if not bits else f"I didn't find any of your investigations {' '.join(bits)}."

    # -- one investigation ------------------------------------------------------------------------------------

    def _resolve_one(self, ctx: _Context, decision: IntentDecision) -> InvestigationResult:
        kind = decision.reference
        if kind is ReferenceKind.ORDINAL:
            index = (decision.ordinal or 0) - 1
            if not 0 <= index < len(ctx.listed_ids):
                raise _Clarify
            return ctx.tools.call("get_investigation", investigation_id=ctx.listed_ids[index])
        if kind is ReferenceKind.LATEST:
            recent = ctx.tools.call("list_recent_investigations", limit=1)
            if not recent:
                raise _Clarify
            return ctx.tools.call("get_investigation", investigation_id=recent[0].id)
        if kind is ReferenceKind.SEARCH:
            args, info = self._query(ctx, decision, limit=6)
            if not (args["terms"] or "statuses" in args or "verdict" in args or "date_from" in args or "date_to" in args):
                raise _Clarify
            METRICS.add("chat_history_search")
            records = ctx.tools.call("search_investigations", **args)
            if not records:
                raise _NoMatch(info)
            if len(records) > 1:
                raise _Choices(records, info)
            return ctx.tools.call("get_investigation", investigation_id=records[0].id)
        if ctx.active is not None:
            return ctx.active
        raise _Clarify

    def _single(self, ctx: _Context, intent: ChatIntent, result: InvestigationResult, *, question: str | None) -> Turn:
        facts = investigation_facts(result)
        investigation_id = result.investigation_id
        base = dict(investigation_id=investigation_id, active=investigation_id)

        if intent is ChatIntent.NAVIGATE_REPORT:
            METRICS.add("chat_navigation_actions")
            return Turn(T.OPENING, intent, blocks=[B.open_report_action(investigation_id),
                                                    *B.investigation_blocks(result)], **base)
        if intent is ChatIntent.GET_INVESTIGATION:
            return Turn(self._status_text(facts), intent, blocks=B.investigation_blocks(result), **base)
        if intent is ChatIntent.GET_INVESTIGATION_STATUS:
            return Turn(self._status_text(facts), intent, blocks=B.investigation_blocks(result), **base)

        # explanations
        METRICS.add("chat_report_explanations")
        # While the explanation model keeps failing it is left alone, and the stored-facts text is shown at once.
        client = self.explainer_client if self.explain_pause.allowed() else None
        explanation: Explanation = explain(intent, facts, question, client)
        if explanation.model_failed:
            METRICS.add("chat_llm_failures")
            self.explain_pause.failed()
        elif question and client is not None and (facts.claims or facts.security or facts.media) and not facts.active:
            self.explain_pause.succeeded()
        if explanation.rejected:
            METRICS.add("chat_explanation_rejected")
        if not explanation.answerable:
            METRICS.add("chat_out_of_scope")
            return Turn(T.UNANSWERABLE, intent, blocks=B.investigation_blocks(result), **base)
        return Turn(explanation.text, intent, blocks=self._explain_blocks(intent, facts, result, explanation), **base)

    @staticmethod
    def _status_text(facts) -> str:
        if facts.terminal_code == "SECURITY_BLOCKED":
            return T.SECURITY_BLOCKED
        if facts.status in {"QUEUED", "RUNNING"}:
            return T.ALREADY_RUNNING
        if facts.status == "FAILED":
            return T.FAILED
        return T.FINISHED

    @staticmethod
    def _explain_blocks(intent: ChatIntent, facts, result: InvestigationResult, explanation: Explanation) -> list[Any]:
        if facts.active or not (facts.claims or facts.security or facts.media):
            return B.investigation_blocks(result)
        if facts.terminal_code == "SECURITY_BLOCKED" or intent is ChatIntent.EXPLAIN_SECURITY:
            return [B.security_block(facts)]
        if intent is ChatIntent.EXPLAIN_MEDIA_AUTHENTICITY:
            return [B.media_block(facts)]
        if not facts.claims:
            return B.investigation_blocks(result)
        focus = {
            ChatIntent.EXPLAIN_VERDICT: "verdict", ChatIntent.EXPLAIN_EVIDENCE: "evidence",
            ChatIntent.EXPLAIN_SOURCE_TRAIL: "source_trail", ChatIntent.EXPLAIN_REPORT: "report",
        }[intent]
        blocks: list[Any] = []
        if intent is ChatIntent.EXPLAIN_REPORT:
            blocks.extend(B.investigation_blocks(result))
        blocks.append(B.report_summary_block(facts, focus, explanation.highlights))
        return blocks

    # -- compare ----------------------------------------------------------------------------------------------

    def _compare(self, ctx: _Context, decision: IntentDecision) -> Turn:
        ids: list[str] = []
        ordinals = decision.compare_ordinals
        if len(ordinals) == 2:
            for ordinal in ordinals:
                if not 1 <= ordinal <= len(ctx.listed_ids):
                    raise _Clarify
                ids.append(ctx.listed_ids[ordinal - 1])
        else:
            args, info = self._query(ctx, decision, limit=6)
            filtered = bool(args["terms"] or "statuses" in args or "verdict" in args or "date_from" in args or "date_to" in args)
            if not filtered and decision.reference is ReferenceKind.LATEST:
                recent = ctx.tools.call("list_recent_investigations", limit=2)
                if len(recent) < 2:
                    return Turn(T.NEED_TWO, ChatIntent.COMPARE_INVESTIGATIONS)
                ids = [recent[0].id, recent[1].id]
            elif not filtered:
                # "compare them": only unambiguous when the last list shown had exactly two.
                if len(ctx.listed_ids) != 2:
                    return Turn(T.NEED_TWO, ChatIntent.COMPARE_INVESTIGATIONS)
                ids = list(ctx.listed_ids)
            else:
                METRICS.add("chat_history_search")
                records = ctx.tools.call("search_investigations", **args)
                active_id = ctx.active.investigation_id if ctx.active is not None else None
                found = [record.id for record in records]
                others = [item for item in found if item != active_id]
                if active_id and active_id in found and len(others) == 1:
                    ids = [active_id, others[0]]            # "compare this with my earlier Nepal flood one"
                elif active_id and active_id not in found and len(found) == 1:
                    ids = [active_id, found[0]]
                elif len(found) == 2 and active_id not in found:
                    ids = found                             # "compare my two Nepal flood investigations"
                elif len(found) >= 2:
                    return Turn(
                        T.COMPARE_CHOOSE, ChatIntent.COMPARE_INVESTIGATIONS,
                        blocks=[B.history_block(records, query=info, ambiguous=True, prompt=T.COMPARE_CHOOSE)],
                        listed=found,
                    )
                else:
                    return Turn(T.NEED_TWO, ChatIntent.COMPARE_INVESTIGATIONS)
        try:
            left, right = ctx.tools.call("compare_investigations", investigation_ids=ids)
        except ToolError as error:
            if error.code == "SAME_INVESTIGATION":
                return Turn(T.SELF_COMPARE, ChatIntent.COMPARE_INVESTIGATIONS)
            raise
        block = B.comparison_block(investigation_facts(left), investigation_facts(right))
        count = len(block.differences)
        text = (f"Here's how the two investigations compare: {count} difference(s) in the stored results."
                if count else "The two investigations match on every stored field I compare.")
        return Turn(text, ChatIntent.COMPARE_INVESTIGATIONS, blocks=[block])

    # -- clarification, choices, failures ---------------------------------------------------------------------

    def _clarify(self, ctx: _Context) -> Turn:
        METRICS.add("chat_clarifications")
        try:
            records = ctx.tools.call("list_recent_investigations", limit=min(5, self.settings.chat_history_max_results))
        except ToolError:
            records = []
        if not records:
            return Turn(T.CLARIFY_WHICH_EMPTY, ChatIntent.CLARIFY_INVESTIGATION)
        info = HistoryQueryInfo()
        return Turn(
            T.CLARIFY_WHICH, ChatIntent.CLARIFY_INVESTIGATION,
            blocks=[B.history_block(records, query=info, ambiguous=True, prompt=T.CLARIFY_WHICH)],
            listed=[record.id for record in records],
        )

    def _choices(self, choices: _Choices, intent: ChatIntent) -> Turn:
        block = B.history_block(choices.records, query=choices.query, ambiguous=True, prompt=T.AMBIGUOUS)
        return Turn(T.AMBIGUOUS, intent, blocks=[block], listed=[record.id for record in choices.records])

    @staticmethod
    def _tool_failure(error: ToolError, intent: ChatIntent) -> Turn:
        if error.code == "QUEUE_UNAVAILABLE":
            return Turn(T.QUEUE_DOWN, intent)
        if error.code in {"NOT_FOUND"}:
            return Turn(T.NOT_FOUND, intent)
        if error.code in {"INVALID_INPUT", "INVALID_ARGUMENTS"}:
            return Turn(T.NOT_CHECKABLE, ChatIntent.CLARIFY_INVESTIGATION)
        return Turn(T.UNINTERPRETABLE, ChatIntent.OUT_OF_SCOPE)


# --- naming an investigation in the person's own words ----------------------------------------------------------------
# Deterministic: the subject comes from the message itself (never from the model) and is only used as bound search terms
# against the person's own history.

_LAST_TWO = re.compile(r"\b(?:last|latest|(?:two\s+)?most\s+recent|recent|newest)\s+(?:two|2)\b|\b(?:two|2)\s+(?:most\s+recent|latest|newest)\b", re.I)
_EXPLAIN_WORDS = re.compile(r"\b(?:explain|why|tell me about|what about|summari[sz]e)\b", re.I)
_NOUNS = r"(?:one|investigation|report|check|fact[- ]check|claim|post|video|image|picture|photo|screenshot|link|article|result)"
_SUBJECT = re.compile(rf"\b(?:the|my|that)\s+((?:[\w.'-]+\s+){{0,2}}?[\w.'-]+)\s+{_NOUNS}\b", re.I)
# Words that point at a position or time, not at a subject: "the last one", "the other one", "that same one".
_NOT_SUBJECT = frozenset({
    "first", "second", "third", "fourth", "fifth", "last", "latest", "previous", "earlier", "recent", "newest", "older",
    "other", "same", "new", "next", "current", "active", "this", "that", "above", "below", "whole", "full", "final", "real",
    "most", "very", "one", "two",
    # report sections, not subjects: "the security check", "the media result", "the verdict report"
    "security", "safety", "media", "authenticity", "verdict", "evidence", "source", "sources", "trail", "status", "fact",
})


def _named_subject(message: str) -> str | None:
    """"the TikTok one" -> "TikTok"; "my Nepal flood investigation" -> "Nepal flood"; "the last one" -> None."""
    for match in _SUBJECT.finditer(message):
        words = [w for w in match.group(1).split() if w.lower().strip(".'-") not in _NOT_SUBJECT]
        phrase = " ".join(words)
        if phrase and search_terms(phrase):
            return phrase
    # "the screenshot image": the noun itself names the input
    if re.search(r"\bthe\s+screenshot\b", message, re.I):
        return "screenshot"
    return None


def _mentions(result: InvestigationResult, terms: tuple[str, ...]) -> bool:
    if not terms:
        return False
    summary = result.input_summary
    hay = " ".join(str(x or "") for x in (title_of(result), summary.title, summary.filename, summary.source_url, summary.text)).lower()
    return all(term in hay for term in terms)

