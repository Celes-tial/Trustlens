"""PostgreSQL ChatStore.

Tables come from Alembic (``20261121_0005``); nothing here issues CREATE TABLE. Every query carries the owner's id in
its WHERE clause, so another user's conversation is simply not found. ``append_exchange`` locks the conversation row,
numbers the two messages, writes them and the new state in one transaction.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sourceroot.chat.store import (
    UNSET,
    ConversationNotFound,
    ConversationRecord,
    DuplicateExchange,
    MessageRecord,
    NewMessage,
    make_title,
    new_id,
)
from sourceroot.persistence.tables import ChatConversationRow, ChatMessageRow


class PostgresChatStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._session_factory: sessionmaker[Session] | None = None

    # -- conversations ----------------------------------------------------------------------------------------

    def create_conversation(self, owner_id: str, *, title: str | None = None) -> ConversationRecord:
        if not owner_id:
            raise ValueError("a conversation needs an owner")
        now = datetime.now(timezone.utc)
        row = ChatConversationRow(
            id=new_id(), user_id=owner_id, active_investigation_id=None, last_results=[],
            title=make_title(title) if title else None, created_at=now, updated_at=now,
        )
        with self._session() as session:
            with session.begin():
                session.add(row)
            return _conversation(row)

    def get_conversation(self, conversation_id: str, owner_id: str) -> ConversationRecord | None:
        if not owner_id:
            return None
        with self._session() as session:
            row = session.scalars(
                select(ChatConversationRow).where(
                    ChatConversationRow.id == conversation_id, ChatConversationRow.user_id == owner_id,
                )
            ).first()
            return _conversation(row) if row is not None else None

    def list_conversations(self, owner_id: str, *, limit: int = 30) -> list[ConversationRecord]:
        if not owner_id:
            return []
        with self._session() as session:
            rows = session.scalars(
                select(ChatConversationRow)
                .where(ChatConversationRow.user_id == owner_id)
                .order_by(ChatConversationRow.updated_at.desc(), ChatConversationRow.id.desc())
                .limit(limit)
            ).all()
            return [_conversation(row) for row in rows]

    # -- messages ---------------------------------------------------------------------------------------------

    def list_messages(self, conversation_id: str, owner_id: str, *, limit: int = 200) -> list[MessageRecord]:
        if not owner_id:
            return []
        with self._session() as session:
            owned = session.scalars(
                select(ChatConversationRow.id).where(
                    ChatConversationRow.id == conversation_id, ChatConversationRow.user_id == owner_id,
                )
            ).first()
            if owned is None:
                return []
            rows = session.scalars(
                select(ChatMessageRow)
                .where(ChatMessageRow.conversation_id == conversation_id)
                .order_by(ChatMessageRow.position.desc())
                .limit(limit)
            ).all()
            return [_message(row) for row in reversed(rows)]

    def find_exchange(
        self, conversation_id: str, owner_id: str, digest: str,
    ) -> tuple[MessageRecord, MessageRecord] | None:
        if not owner_id:
            return None
        with self._session() as session:
            owned = session.scalars(
                select(ChatConversationRow.id).where(
                    ChatConversationRow.id == conversation_id, ChatConversationRow.user_id == owner_id,
                )
            ).first()
            if owned is None:
                return None
            first = session.scalars(
                select(ChatMessageRow).where(
                    ChatMessageRow.conversation_id == conversation_id, ChatMessageRow.idempotency_key == digest,
                )
            ).first()
            if first is None:
                return None
            second = session.scalars(
                select(ChatMessageRow).where(
                    ChatMessageRow.conversation_id == conversation_id, ChatMessageRow.position == first.position + 1,
                )
            ).first()
            if second is None:
                return None
            return _message(first), _message(second)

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
        if not owner_id:
            raise ConversationNotFound(conversation_id)
        now = datetime.now(timezone.utc)
        try:
            with self._session() as session:
                with session.begin():
                    conversation = session.scalars(
                        select(ChatConversationRow)
                        .where(ChatConversationRow.id == conversation_id, ChatConversationRow.user_id == owner_id)
                        .with_for_update()
                    ).first()
                    if conversation is None:
                        raise ConversationNotFound(conversation_id)
                    last = session.scalar(
                        select(func.coalesce(func.max(ChatMessageRow.position), 0)).where(
                            ChatMessageRow.conversation_id == conversation_id
                        )
                    ) or 0
                    first = _row(conversation_id, last + 1, user, idempotency_digest, now)
                    second = _row(conversation_id, last + 2, assistant, None, datetime.now(timezone.utc))
                    session.add_all([first, second])
                    if active_investigation_id is not UNSET:
                        conversation.active_investigation_id = active_investigation_id
                    if last_results is not UNSET:
                        conversation.last_results = list(last_results)
                    if conversation.title is None and user.role == "user" and user.text.strip():
                        conversation.title = make_title(user.text)
                    conversation.updated_at = second.created_at
                    session.flush()
                    return _message(first), _message(second)
        except IntegrityError:
            raise DuplicateExchange(idempotency_digest or "") from None

    def _session(self) -> Session:
        if self._session_factory is None:
            engine = create_engine(self._database_url, pool_pre_ping=True)
            self._session_factory = sessionmaker(engine, expire_on_commit=False)
        return self._session_factory()


def _conversation(row: ChatConversationRow) -> ConversationRecord:
    return ConversationRecord(
        id=row.id, owner_id=row.user_id, active_investigation_id=row.active_investigation_id,
        last_results=[str(item) for item in (row.last_results or [])], title=row.title,
        created_at=row.created_at, updated_at=row.updated_at,
    )


def _row(
    conversation_id: str, position: int, message: NewMessage, digest: str | None, created_at: datetime,
) -> ChatMessageRow:
    return ChatMessageRow(
        id=new_id(), conversation_id=conversation_id, position=position, role=message.role, text=message.text,
        intent=message.intent, investigation_id=message.investigation_id, blocks=list(message.blocks),
        attachments=list(message.attachments), idempotency_key=digest, created_at=created_at,
    )


def _message(row: ChatMessageRow) -> MessageRecord:
    return MessageRecord(
        id=row.id, conversation_id=row.conversation_id, position=row.position, role=row.role, text=row.text,
        intent=row.intent, investigation_id=row.investigation_id, blocks=list(row.blocks or []),
        attachments=list(row.attachments or []), idempotency_key=row.idempotency_key, created_at=row.created_at,
    )
