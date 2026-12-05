"""Chat persistence: conversations and messages, always scoped to one owner.

PostgreSQL is the source of truth (``sourceroot.persistence.chat_postgres``); ``InMemoryChatStore`` is the same
contract for tests. Every method takes the caller's ``owner_id`` and uses it in the lookup itself, so a conversation
that belongs to someone else is indistinguishable from one that does not exist.

A turn is saved in one step (``append_exchange``): the user's message, the assistant's reply and the new conversation
state commit together or not at all. A request that dies half-way therefore leaves nothing behind, and a retry can
safely run the whole turn again (investigation creation is idempotent, see ``accept_submission``).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any, Protocol
from uuid import uuid4

TITLE_MAX = 80


class _Unset:
    def __repr__(self) -> str:  # pragma: no cover
        return "UNSET"


UNSET: Any = _Unset()


class ConversationNotFound(Exception):
    """Unknown, or owned by someone else. Callers must not distinguish the two."""


class DuplicateExchange(Exception):
    """A turn with the same idempotency key was already saved in this conversation."""


@dataclass(frozen=True)
class ConversationRecord:
    id: str
    owner_id: str
    active_investigation_id: str | None
    last_results: list[str]
    title: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MessageRecord:
    id: str
    conversation_id: str
    position: int
    role: str
    text: str
    intent: str | None
    investigation_id: str | None
    blocks: list[dict]
    attachments: list[dict]
    idempotency_key: str | None
    created_at: datetime


@dataclass(frozen=True)
class NewMessage:
    role: str
    text: str
    intent: str | None = None
    investigation_id: str | None = None
    blocks: list[dict] = field(default_factory=list)
    attachments: list[dict] = field(default_factory=list)


def key_digest(owner_id: str, conversation_id: str, key: str) -> str:
    """Idempotency keys are stored hashed, scoped to the owner and the conversation."""
    return hashlib.sha256(f"{owner_id}\x1f{conversation_id}\x1f{key}".encode("utf-8")).hexdigest()


def new_id() -> str:
    return uuid4().hex


def make_title(text: str) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= TITLE_MAX else clean[: TITLE_MAX - 1].rstrip() + "\u2026"


class ChatStore(Protocol):
    def create_conversation(self, owner_id: str, *, title: str | None = None) -> ConversationRecord: ...

    def get_conversation(self, conversation_id: str, owner_id: str) -> ConversationRecord | None: ...

    def list_conversations(self, owner_id: str, *, limit: int = 30) -> list[ConversationRecord]: ...

    def list_messages(self, conversation_id: str, owner_id: str, *, limit: int = 200) -> list[MessageRecord]: ...

    def find_exchange(
        self, conversation_id: str, owner_id: str, digest: str,
    ) -> tuple[MessageRecord, MessageRecord] | None: ...

    def append_exchange(
        self,
        conversation_id: str,
        owner_id: str,
        *,
        user: NewMessage,
        assistant: NewMessage,
        idempotency_digest: str | None = None,
        active_investigation_id: Any = UNSET,
        last_results: Any = UNSET,
    ) -> tuple[MessageRecord, MessageRecord]: ...


class InMemoryChatStore:
    """Process-local. Same ownership and atomicity contract as the PostgreSQL store."""

    def __init__(self) -> None:
        self._conversations: dict[str, ConversationRecord] = {}
        self._messages: dict[str, list[MessageRecord]] = {}
        self._lock = Lock()
        self._tick = 0

    def _now(self) -> datetime:
        # Strictly increasing so ordering never depends on clock resolution.
        self._tick += 1
        return datetime.now(timezone.utc) + timedelta(microseconds=self._tick % 1000)

    def create_conversation(self, owner_id: str, *, title: str | None = None) -> ConversationRecord:
        if not owner_id:
            raise ValueError("a conversation needs an owner")
        with self._lock:
            now = self._now()
            record = ConversationRecord(
                id=new_id(), owner_id=owner_id, active_investigation_id=None, last_results=[],
                title=make_title(title) if title else None, created_at=now, updated_at=now,
            )
            self._conversations[record.id] = record
            self._messages[record.id] = []
            return record

    def get_conversation(self, conversation_id: str, owner_id: str) -> ConversationRecord | None:
        if not owner_id:
            return None
        with self._lock:
            record = self._conversations.get(conversation_id)
            return record if record is not None and record.owner_id == owner_id else None

    def list_conversations(self, owner_id: str, *, limit: int = 30) -> list[ConversationRecord]:
        if not owner_id:
            return []
        with self._lock:
            mine = [c for c in self._conversations.values() if c.owner_id == owner_id]
        mine.sort(key=lambda c: (c.updated_at, c.id), reverse=True)
        return mine[:limit]

    def list_messages(self, conversation_id: str, owner_id: str, *, limit: int = 200) -> list[MessageRecord]:
        with self._lock:
            record = self._conversations.get(conversation_id)
            if not owner_id or record is None or record.owner_id != owner_id:
                return []
            return list(self._messages[conversation_id][-limit:])

    def find_exchange(
        self, conversation_id: str, owner_id: str, digest: str,
    ) -> tuple[MessageRecord, MessageRecord] | None:
        with self._lock:
            record = self._conversations.get(conversation_id)
            if not owner_id or record is None or record.owner_id != owner_id:
                return None
            messages = self._messages[conversation_id]
            for index, message in enumerate(messages):
                if message.idempotency_key == digest and index + 1 < len(messages):
                    return message, messages[index + 1]
            return None

    def append_exchange(
        self,
        conversation_id: str,
        owner_id: str,
        *,
        user: NewMessage,
        assistant: NewMessage,
        idempotency_digest: str | None = None,
        active_investigation_id: Any = UNSET,
        last_results: Any = UNSET,
    ) -> tuple[MessageRecord, MessageRecord]:
        with self._lock:
            record = self._conversations.get(conversation_id)
            if not owner_id or record is None or record.owner_id != owner_id:
                raise ConversationNotFound(conversation_id)
            messages = self._messages[conversation_id]
            if idempotency_digest and any(m.idempotency_key == idempotency_digest for m in messages):
                raise DuplicateExchange(idempotency_digest)
            now = self._now()
            first = _record(conversation_id, len(messages) + 1, user, idempotency_digest, now)
            second = _record(conversation_id, len(messages) + 2, assistant, None, self._now())
            messages.extend([first, second])
            changes: dict[str, Any] = {"updated_at": second.created_at}
            if active_investigation_id is not UNSET:
                changes["active_investigation_id"] = active_investigation_id
            if last_results is not UNSET:
                changes["last_results"] = list(last_results)
            if record.title is None and user.role == "user" and user.text.strip():
                changes["title"] = make_title(user.text)
            self._conversations[conversation_id] = replace(record, **changes)
            return first, second


def _record(
    conversation_id: str, position: int, message: NewMessage, digest: str | None, created_at: datetime,
) -> MessageRecord:
    return MessageRecord(
        id=new_id(), conversation_id=conversation_id, position=position, role=message.role, text=message.text,
        intent=message.intent, investigation_id=message.investigation_id, blocks=list(message.blocks),
        attachments=list(message.attachments), idempotency_key=digest, created_at=created_at,
    )
