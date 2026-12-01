import re
from collections.abc import Iterable
from typing import TypedDict


class ReplySubject(TypedDict):
    id: int
    title: str
    cover: str | None


TOOL_PROGRESS = {
    "get_my_collection_overview": "正在查询你的收藏",
    "list_my_collections": "正在查询你的收藏",
    "search_subjects": "正在搜索作品",
    "get_subject_detail": "正在读取作品详情",
    "find_similar_subjects": "正在查找相似作品",
    "get_my_taste_profile": "正在整理你的收藏偏好",
    "recommend_from_my_library": "正在查找适合你的作品",
    "search_my_chat_history": "正在查找相关对话",
}

_SUBJECT_TYPE_LABELS = {"1": "书籍", "2": "动画", "3": "音乐", "4": "游戏", "6": "真人影视"}
_SUBJECT_TYPE_ASSIGNMENT = (
    r"`?(?<![a-z0-9_])subject_type[ \t]*[=＝:：][ \t]*(?P<code>\d+)(?![a-z0-9_])`?"
)
_SUBJECT_TYPE_NOTE = re.compile(r"[(（][ \t]*" + _SUBJECT_TYPE_ASSIGNMENT + r"[ \t]*[)）]", re.IGNORECASE)
_SUBJECT_TYPE_INLINE = re.compile(_SUBJECT_TYPE_ASSIGNMENT, re.IGNORECASE)

_INTERNAL_TEXT = re.compile(
    r"\b(?:" + "|".join(TOOL_PROGRESS)
    + r"|\w+_ids?|subjectId|sourceId|threadId|userId|tool_calls?|seed_collection_status|match_score|already_collected"
    r"|data_notes|include_credits|exclude_collected|invalid_arguments|unknown_tool)\b"
    r"|(?:\bid\b|作品编号|条目编号)\s*[\"'`]?\s*[:：#=]?\s*\d+"
    r"|\bcall[_-][a-z0-9_-]+\b"
    r"|\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def visible_answer(content: str) -> str:
    content = _SUBJECT_TYPE_NOTE.sub("", content)
    content = _SUBJECT_TYPE_INLINE.sub(
        lambda match: _SUBJECT_TYPE_LABELS.get(match["code"], "指定的作品类型"), content,
    )
    if _INTERNAL_TEXT.search(content):
        return "这次没能整理出可展示的正文，请重试。"
    return content


def reply_subjects(results: Iterable[dict]) -> list[ReplySubject]:
    subjects: dict[int, ReplySubject] = {}
    for result in results:
        if not isinstance(result, dict) or "error" in result:
            continue
        items = result.get("items")
        candidates = items if isinstance(items, list) else [result]
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            subject = candidate.get("subject", candidate)
            if not isinstance(subject, dict):
                continue
            subject_id = subject.get("subject_id", subject.get("id"))
            title = subject.get("title") or subject.get("name_cn") or subject.get("name")
            if type(subject_id) is not int or subject_id < 1 or not isinstance(title, str):
                continue
            cover = subject.get("cover") or subject.get("image")
            cover = (cover.strip() or None) if isinstance(cover, str) else None
            if subject_id not in subjects:
                subjects[subject_id] = {"id": subject_id, "title": title, "cover": cover}
            elif cover and not subjects[subject_id]["cover"]:
                subjects[subject_id]["cover"] = cover
    return list(subjects.values())
