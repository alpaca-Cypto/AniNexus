from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from aninexus_backend.db import Base

SqlId = BigInteger().with_variant(Integer, "sqlite")


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("ix_chat_message_user_thread", "user_id", "thread_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(SqlId, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class ChatThread(Base):
    __tablename__ = "chat_threads"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str | None] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class ChatTurnIndex(Base):
    __tablename__ = "chat_turn_index"
    __table_args__ = (Index("ix_chat_turn_owner_thread", "user_id", "thread_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_message_id: Mapped[int] = mapped_column(SqlId, nullable=False, unique=True)
    assistant_message_id: Mapped[int] = mapped_column(SqlId, nullable=False, unique=True)
    vector: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    details: Mapped[dict | None] = mapped_column(JSON)
