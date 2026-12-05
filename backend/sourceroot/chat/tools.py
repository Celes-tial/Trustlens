"""The tool router: the only things the assistant can DO, each one scoped to the authenticated caller.

* The set of tools is a closed enum (``ChatToolName``): create_investigation, get_investigation,
  get_investigation_status, get_report, search_investigations, list_recent_investigations, compare_investigations.
  There is no SQL, no web search, no shell, no filesystem, no arbitrary HTTP, no free-form answering. A name outside
  the enum is refused.
* ``owner_id`` is set once, when the router is built from the authenticated user. It is not an argument of any tool:
  arguments are validated against a model that forbids extra fields, so a ``owner_id`` (or any other unknown argument)
  supplied by a model is rejected, never used and never overridden.
* Every read goes through the same owner-checked store methods the HTTP API uses, so another user's investigation,
  an unknown id and a pre-authentication row are all just "not found".
* Creating an investigation calls ``accept_submission``, the function behind ``POST /api/investigations``: same
  idempotency, same result reuse and active-duplicate lock, same queue. There is no second pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sourceroot.api.accept import QueueSubmitError, accept_submission
from sourceroot.chat.metrics import METRICS
from sourceroot.chat.models import ChatToolName
from sourceroot.config import Settings
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import InvestigationResult
from sourceroot.persistence.history import SearchFilter, SearchRecord
from sourceroot.worker.recovery import recover_if_stale

MAX_SEARCH_LIMIT = 10


class ToolError(Exception):
    """A tool refused or failed. ``code`` is a stable internal reason; it is never shown as model text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateArgs(_Args):
    text: str | None = Field(default=None, max_length=2000)
    url: str | None = Field(default=None, max_length=2000)
    idempotency_key: str | None = Field(default=None, max_length=200)


class IdArgs(_Args):
    investigation_id: str = Field(min_length=1, max_length=80)


class SearchArgs(_Args):
    terms: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    verdict: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    limit: int = Field(default=MAX_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT)


class ListArgs(_Args):
    limit: int = Field(default=5, ge=1, le=MAX_SEARCH_LIMIT)


class CompareArgs(_Args):
    investigation_ids: list[str] = Field(min_length=2, max_length=2)


@dataclass(frozen=True)
class Created:
    result: InvestigationResult
    created: bool
    reused: bool


class ChatTools:
    """Built per request from the authenticated user. ``call`` is the single choke point."""

    def __init__(self, *, store, queue, coordinator, settings: Settings, owner_id: str) -> None:
        if not owner_id:
            raise ValueError("tools need an authenticated owner")
        self._store = store
        self._queue = queue
        self._coordinator = coordinator
        self._settings = settings
        self._owner = owner_id
        self._handlers: dict[ChatToolName, tuple[type[_Args], Callable[[Any], Any]]] = {
            ChatToolName.CREATE_INVESTIGATION: (CreateArgs, self._create),
            ChatToolName.GET_INVESTIGATION: (IdArgs, self._get),
            ChatToolName.GET_INVESTIGATION_STATUS: (IdArgs, self._get),
            ChatToolName.GET_REPORT: (IdArgs, self._get),
            ChatToolName.SEARCH_INVESTIGATIONS: (SearchArgs, self._search),
            ChatToolName.LIST_RECENT_INVESTIGATIONS: (ListArgs, self._recent),
            ChatToolName.COMPARE_INVESTIGATIONS: (CompareArgs, self._compare),
        }

    @property
    def allowed(self) -> tuple[str, ...]:
        return tuple(name.value for name in self._handlers)

    def call(self, name: str | ChatToolName, **arguments: Any) -> Any:
        try:
            tool = name if isinstance(name, ChatToolName) else ChatToolName(str(name))
        except ValueError:
            METRICS.add("chat_tool_failures")
            raise ToolError("TOOL_NOT_ALLOWED") from None
        schema, handler = self._handlers[tool]
        try:
            args = schema.model_validate(arguments)
        except ValidationError:
            METRICS.add("chat_tool_failures")
            raise ToolError("INVALID_ARGUMENTS") from None
        METRICS.add("chat_tool_calls")
        try:
            return handler(args)
        except ToolError:
            METRICS.add("chat_tool_failures")
            raise
        except Exception:
            METRICS.add("chat_tool_failures")
            raise

    # -- handlers ---------------------------------------------------------------------------------------------

    def _create(self, args: CreateArgs) -> Created:
        if bool(args.text) == bool(args.url):
            raise ToolError("INVALID_ARGUMENTS")
        if args.url and not args.url.lower().startswith(("http://", "https://")):
            # The pipeline's own preflight would refuse it later; the assistant never even submits another scheme.
            raise ToolError("INVALID_INPUT")
        if args.url:
            from sourceroot.services.contentsafety import adult_link_reason

            if adult_link_reason(args.url):
                # Refused before anything is queued or fetched, as POST /api/investigations does.
                raise ToolError("INVALID_INPUT")
        try:
            if args.url:
                artifact = InputArtifact(input_type=InputType.URL, source_url=args.url)
            else:
                artifact = InputArtifact(input_type=InputType.TEXT, original_text=args.text)
        except ValidationError:
            raise ToolError("INVALID_INPUT") from None
        try:
            result, created = accept_submission(
                artifact,
                store=self._store, queue=self._queue, coordinator=self._coordinator, settings=self._settings,
                idempotency_key=args.idempotency_key, force_refresh=False, owner_id=self._owner,
            )
        except QueueSubmitError:
            raise ToolError("QUEUE_UNAVAILABLE") from None
        return Created(result=result, created=created, reused=not created)

    def _get(self, args: IdArgs) -> InvestigationResult:
        found = self._store.get_owned(args.investigation_id, self._owner)
        if found is None:
            raise ToolError("NOT_FOUND")
        return recover_if_stale(self._store, self._coordinator, found, self._settings)

    def _search(self, args: SearchArgs) -> list[SearchRecord]:
        return self._store.search_for_user(self._owner, SearchFilter(
            terms=args.terms, statuses=args.statuses, verdict=args.verdict,
            date_from=args.date_from, date_to=args.date_to, limit=args.limit,
        ))

    def _recent(self, args: ListArgs) -> list[SearchRecord]:
        return self._store.search_for_user(self._owner, SearchFilter(limit=args.limit))

    def _compare(self, args: CompareArgs) -> tuple[InvestigationResult, InvestigationResult]:
        first, second = args.investigation_ids
        if first == second:
            raise ToolError("SAME_INVESTIGATION")
        left = self._get(IdArgs(investigation_id=first))
        right = self._get(IdArgs(investigation_id=second))
        return left, right
