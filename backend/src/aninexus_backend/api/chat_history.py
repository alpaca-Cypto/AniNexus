from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from aninexus_backend.api.dependencies import current_user_id
from aninexus_backend.assistant.presentation import ReplySubject, reply_subjects, visible_answer
from aninexus_backend.db import get_session
from aninexus_backend.models import ChatMessage, ChatThread, ChatTurnIndex, User

router = APIRouter(prefix="/chat", tags=["assistant"])
Database = Annotated[Session, Depends(get_session)]


def bound_user(
    user_id: Annotated[int, Depends(current_user_id)],
    expected_id: Annotated[int | None, Header(alias="X-Chat-User-Id")] = None,
) -> int:
    if expected_id is not None and expected_id != user_id:
        raise HTTPException(409, "登录账号已变化，请重新加载会话")
    return user_id


ChatUser = Annotated[int, Depends(bound_user)]
EMPTY_TITLE = "新会话"


class ThreadTitle(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=100)


class HistorySearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)


HISTORY_TOOL = {
    "type": "function",
    "function": {
        "name": "search_my_chat_history",
        "description": "用户引用以前说过的偏好或限制时，检索本人助手会话。传入要查找的主题。",
        "parameters": HistorySearch.model_json_schema(),
    },
}


def restore_legacy_threads(session: Session) -> None:
    existing = select(ChatThread.id).where(
        ChatThread.user_id == ChatMessage.user_id, ChatThread.id == ChatMessage.thread_id
    )
    legacy = (
        select(ChatMessage.user_id, ChatMessage.thread_id, func.max(ChatMessage.created_at))
        .where(~existing.exists()).group_by(ChatMessage.user_id, ChatMessage.thread_id)
    )
    session.execute(insert(ChatThread).from_select(("user_id", "id", "updated_at"), legacy))


def message_query(user_id: int, thread_id: str):
    return select(ChatMessage).where(
        ChatMessage.user_id == user_id, ChatMessage.thread_id == thread_id
    )


def recent_messages(session: Session, user_id: int, thread_id: str, limit: int):
    return list(reversed(list(session.scalars(
        message_query(user_id, thread_id).order_by(ChatMessage.id.desc()).limit(limit)
    ))))


def owned_thread(session: Session, user_id: int, thread_id: str, *, lock=False):
    thread = session.get(ChatThread, (user_id, thread_id), with_for_update=lock)
    if thread is None:
        raise HTTPException(404, "会话不存在")
    return thread


def _thread_data(session: Session, thread: ChatThread) -> dict:
    title = thread.title
    if title is None:
        first = session.scalar(
            message_query(thread.user_id, thread.id)
            .with_only_columns(ChatMessage.content)
            .where(ChatMessage.role == "user").order_by(ChatMessage.id).limit(1)
        )
        title = first.strip()[:32] if first else EMPTY_TITLE
    return {"id": thread.id, "title": title, "updatedAt": thread.updated_at.isoformat() + "Z"}


@router.get("/threads")
def list_threads(session: Database, user_id: ChatUser):
    threads = session.scalars(select(ChatThread).where(ChatThread.user_id == user_id)
                              .order_by(ChatThread.updated_at.desc(), ChatThread.id))
    return {"threads": [_thread_data(session, thread) for thread in threads]}


@router.post("/threads", status_code=201)
def create_thread(session: Database, user_id: ChatUser):
    if not session.get(User, user_id, with_for_update=True):
        raise HTTPException(401, "请先登录")
    thread = ChatThread(user_id=user_id, id=str(uuid4()))
    session.add(thread)
    session.commit()
    return _thread_data(session, thread)


@router.patch("/threads/{thread_id}")
def rename_thread(thread_id: str, payload: ThreadTitle, session: Database, user_id: ChatUser):
    thread = owned_thread(session, user_id, thread_id, lock=True)
    thread.title = payload.title
    session.commit()
    return _thread_data(session, thread)


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, session: Database, user_id: ChatUser) -> None:
    thread = owned_thread(session, user_id, thread_id, lock=True)
    session.execute(delete(ChatTurnIndex).where(
        ChatTurnIndex.user_id == user_id, ChatTurnIndex.thread_id == thread_id
    ))
    session.execute(delete(ChatMessage).where(
        ChatMessage.user_id == user_id, ChatMessage.thread_id == thread_id
    ))
    session.delete(thread)
    session.commit()


@router.delete("/threads/{thread_id}/turns/{turn_id}", status_code=204)
def delete_turn(thread_id: str, turn_id: str, session: Database, user_id: ChatUser) -> None:
    thread = owned_thread(session, user_id, thread_id, lock=True)
    turn = session.scalar(select(ChatTurnIndex).where(
        ChatTurnIndex.id == turn_id, ChatTurnIndex.user_id == user_id,
        ChatTurnIndex.thread_id == thread_id,
    ))
    if turn is not None:
        session.execute(delete(ChatMessage).where(
            ChatMessage.user_id == user_id, ChatMessage.thread_id == thread_id,
            ChatMessage.id.in_((turn.user_message_id, turn.assistant_message_id)),
        ))
        session.delete(turn)
        thread.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()


@router.get("/history")
def history(
    session: Database, user_id: ChatUser,
    thread_id: Annotated[str, Query(min_length=1, max_length=64)],
    details: bool = False,
):
    messages = recent_messages(session, user_id, thread_id, 200)
    if not details:
        return {"messages": [
            {"role": msg.role, "content": visible_answer(msg.content) if msg.role == "assistant" else msg.content}
            for msg in messages
        ]}
    owned_thread(session, user_id, thread_id)
    turns = session.scalars(select(ChatTurnIndex).where(
        ChatTurnIndex.user_id == user_id, ChatTurnIndex.thread_id == thread_id,
    ))
    by_message = {}
    for turn in turns:
        turn_details = turn.details or {}
        by_message[turn.user_message_id] = (turn.id, turn_details.get("user", {}))
        assistant_details = turn_details.get("assistant", {})
        subjects = assistant_details.get("subjects")
        if subjects is None:
            subjects = reply_subjects(
                tool.get("output") for tool in assistant_details.get("toolCalls", [])
                if tool.get("name") != "search_my_chat_history"
            )
        by_message[turn.assistant_message_id] = (turn.id, {"subjects": subjects})
    return {"messages": [
        {"id": str(msg.id), "role": msg.role,
         "content": visible_answer(msg.content) if msg.role == "assistant" else msg.content,
         "createdAt": msg.created_at.isoformat() + "Z",
         "turnId": by_message.get(msg.id, (None, {}))[0],
         **by_message.get(msg.id, (None, {}))[1]}
        for msg in messages
    ]}


def _vector(value: str) -> dict[str, float]:
    # Local multilingual character n-grams. Keep weights versioned independently of raw text.
    value = unicodedata.normalize("NFKC", value).casefold()
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff\u3040-\u30ff]+", value)
    counts = Counter()
    for word in words:
        if word.isascii():
            counts[word] += 1
        else:
            counts.update(word[i:i + 2] for i in range(len(word) - 1))
            counts.update(word)
    norm = math.sqrt(sum(count * count for count in counts.values()))
    return {key: count / norm for key, count in counts.items()} if norm else {}


def save_turn(
    session: Session, thread: ChatThread, question: str, answer: str, subjects: list[ReplySubject],
    *, references: list, display_question: str,
):
    messages = [
        ChatMessage(user_id=thread.user_id, thread_id=thread.id, role=role, content=content)
        for role, content in (("user", question), ("assistant", answer))
    ]
    session.add_all(messages)
    session.flush()
    turn_id = str(uuid4())
    session.add(ChatTurnIndex(
        id=turn_id, user_id=thread.user_id, thread_id=thread.id,
        user_message_id=messages[0].id, assistant_message_id=messages[1].id,
        details={
            "user": {"content": display_question, "extra": {"contextItems": references}},
            "assistant": {"subjects": subjects},
        },
    ))
    thread.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()
    return turn_id


def index_pending_turns(session: Session, *, user_id: int | None = None) -> None:
    pending = select(ChatTurnIndex).where(ChatTurnIndex.vector.is_(None))
    if user_id is not None:
        pending = pending.where(ChatTurnIndex.user_id == user_id)
    records = list(session.execute(
        pending.with_only_columns(ChatTurnIndex.user_id, ChatTurnIndex.thread_id, ChatTurnIndex.id)
        .order_by(ChatTurnIndex.user_message_id).limit(32)
    ))
    session.rollback()
    for owner_id, thread_id, turn_id in records:
        with session.begin():
            if session.get(ChatThread, (owner_id, thread_id), with_for_update=True) is None:
                continue
            turn = session.get(ChatTurnIndex, turn_id, with_for_update=True)
            if turn is None or turn.vector is not None:
                continue
            original = session.scalar(message_query(owner_id, thread_id).where(
                ChatMessage.id == turn.user_message_id
            ))
            if original is not None:
                turn.vector = {"version": 1, "weights": _vector(original.content)}


def search_history(
    session: Session, user_id: int, thread_id: str, query: str, original: str,
) -> dict:
    index_pending_turns(session, user_id=user_id)
    across_threads = any(word in original.lower() for word in (
        "上次", "以前", "之前", "过去", "上回", "前几次", "其他会话", "last time", "previous",
    ))
    filters = [ChatTurnIndex.user_id == user_id]
    if not across_threads:
        filters.append(ChatTurnIndex.thread_id == thread_id)
    vectors = (_vector(query), _vector(original))
    candidates = []
    for turn in session.scalars(select(ChatTurnIndex).where(*filters).execution_options(
        yield_per=100
    )):
        encoded = turn.vector or {}
        weights = encoded.get("weights", {}) if encoded.get("version") == 1 else {}
        score = max(sum(weight * weights.get(key, 0) for key, weight in vector.items())
                    for vector in vectors)
        if score >= 0.16:
            candidates.append(
                (score, turn.thread_id, turn.user_message_id, turn.assistant_message_id)
            )
    seen = set()
    items = []
    for _, source, question_id, answer_id in sorted(candidates, reverse=True):
        rows = list(session.scalars(message_query(user_id, source).where(
            ChatMessage.id.in_((question_id, answer_id))
        ).order_by(ChatMessage.id)))
        if len(rows) != 2 or rows[0].content in seen:
            continue
        seen.add(rows[0].content)
        items.append({"created_at": rows[0].created_at.isoformat(),
                      "user": rows[0].content[:1200], "assistant": visible_answer(rows[1].content)[:600]})
        if len(items) == 4:
            break
    return {"items": items, "message": None if items else "没有找到相关的历史依据"}
