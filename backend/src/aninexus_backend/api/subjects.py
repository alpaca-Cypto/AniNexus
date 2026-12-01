import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from datetime import date
from time import perf_counter
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import String, case, cast, false, func, literal, or_, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from aninexus_backend.api.serializers import serialize_catalog_item, serialize_subject
from aninexus_backend.db import get_session
from aninexus_backend.models import Subject

router = APIRouter(prefix="/subjects", tags=["subjects"])
SERIES_ALIASES = dict.fromkeys(("火影", "火影忍者", "naruto", "ナルト"), "naruto-v1")
# Main series, Shippuden, official films and the Boruto continuation.
SERIES_TITLE_PREFIXES = {
    "naruto-v1": ("火影忍者", "火影忍者疾风传", "博人传", "Naruto:", "Naruto Movie ",
                  "The Last: Naruto", "Boruto:", "NARUTO -ナルト-", "劇場版 NARUTO",
                  "劇場版NARUTO", "-ナルト- 疾風伝", "BORUTO -NARUTO"),
}
CatalogCategory = Literal[
    "anime", "manga", "novel", "book", "music", "game", "real"
]

_SYNOPSIS_STOP_WORDS = {
    "about", "after", "again", "also", "and", "are", "back", "been", "before",
    "between", "both", "but", "can", "could", "day", "did", "does", "each",
    "even", "every", "few", "first", "for", "from", "had", "has", "have", "her",
    "here", "his", "how", "into", "its", "just", "life", "man", "may", "might",
    "more", "most", "much", "new", "not", "now", "once", "one", "only", "other",
    "our", "out", "over", "own", "same", "shall", "she", "should", "some", "still",
    "story", "such", "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "time", "too", "very", "was", "way", "well",
    "were", "what", "when", "where", "which", "who", "will", "with", "without", "world",
    "would", "year", "you", "your",
}


def _extract_synopsis_keywords(summary: str | None, limit: int = 8) -> list[str]:
    if not summary:
        return []
    words = (word.casefold() for word in re.findall(r"[a-zA-Z]{4,}", summary))
    counts = Counter(word for word in words if word not in _SYNOPSIS_STOP_WORDS)
    return [word for word, _count in counts.most_common(limit)]


def _metadata_values(subject: Subject, key: str) -> list[str]:
    value = (subject.metadata_json or {}).get(key, [])
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _json_value_match(column: ColumnElement, value: str) -> ColumnElement[bool]:
    return cast(column, String).like(f'%"{_escape_like(value)}"%', escape="\\")


def _similarity_criteria(
    subject: Subject,
    dimensions: set[str] | None = None,
) -> list[tuple[ColumnElement[bool], int, str]]:
    enabled = dimensions or {"tag", "story", "creator", "staff", "studio"}
    criteria: list[tuple[ColumnElement[bool], int, str]] = []
    if "tag" in enabled:
        for tag in (subject.tags or [])[:3]:
            criteria.append((_json_value_match(Subject.tags, tag), 2, f"共同标签：{tag}"))

    metadata_weights = {
        "authors": (4, "同作者", "creator"),
        "studios": (3, "同制作公司", "studio"),
        "producers": (2, "同制作方", "staff"),
        "themes": (2, "共同主题", "tag"),
        "demographics": (1, "受众相近", "tag"),
        "voice_actors": (3, "同声优", "voice_actor"),
    }
    for key, (weight, label, dimension) in metadata_weights.items():
        if dimension not in enabled:
            continue
        for value in _metadata_values(subject, key)[:4]:
            criteria.append(
                (_json_value_match(Subject.metadata_json, value), weight, f"{label}：{value}")
            )

    if "story" in enabled:
        for keyword in _extract_synopsis_keywords(subject.summary):
            criteria.append(
                (
                    func.lower(func.coalesce(Subject.summary, "")).like(
                        f"%{_escape_like(keyword)}%", escape="\\"
                    ),
                    1,
                    "故事内容相近",
                )
            )
    return criteria


def _similar_subjects(
    session: Session,
    subject: Subject,
    limit: int,
    dimensions: set[str] | None = None,
    *,
    candidate_filters: tuple[ColumnElement[bool], ...] = (),
) -> list[dict]:
    criteria = _similarity_criteria(subject, dimensions)
    if not criteria:
        return []

    relevance = sum(
        (case((condition, weight), else_=0) for condition, weight, _reason in criteria),
        start=literal(0),
    ).label("relevance")
    filters = [
        Subject.id != subject.id,
        Subject.subject_type == subject.subject_type,
        or_(*(condition for condition, _weight, _reason in criteria)),
    ]
    if subject.platform:
        filters.append(Subject.platform == subject.platform)

    statement = (
        select(Subject, relevance)
        .where(*filters, *candidate_filters)
        .order_by(
            relevance.desc(),
            Subject.score.desc(),
            Subject.popularity.asc(),
            Subject.id.asc(),
        )
        .limit(limit)
    )
    recommendations = []
    for candidate, score in session.execute(statement):
        reasons = []
        story_reason_added = False
        for _condition, _weight, reason in criteria:
            if reason == "故事内容相近":
                if story_reason_added:
                    continue
                candidate_summary = (candidate.summary or "").casefold()
                if any(
                    keyword in candidate_summary
                    for keyword in _extract_synopsis_keywords(subject.summary)
                ):
                    reasons.append(reason)
                    story_reason_added = True
                continue

            value = reason.partition("：")[2]
            if reason.startswith("共同标签"):
                matched = value.casefold() in {tag.casefold() for tag in (candidate.tags or [])}
            else:
                metadata_key = {
                    "同作者": "authors",
                    "同制作公司": "studios",
                    "同制作方": "producers",
                    "共同主题": "themes",
                    "受众相近": "demographics",
                    "同声优": "voice_actors",
                }.get(reason.partition("：")[0])
                matched = bool(
                    metadata_key
                    and value.casefold()
                    in {item.casefold() for item in _metadata_values(candidate, metadata_key)}
                )
            if matched and reason not in reasons:
                reasons.append(reason)

        recommendations.append(
            {
                "subject": serialize_subject(candidate),
                "relevance": int(score),
                "reasons": reasons[:3],
            }
        )
    return recommendations


def category_filters(category: CatalogCategory):
    filters = []
    category_type = {
        "anime": 2, "manga": 1, "novel": 1, "book": 1,
        "music": 3, "game": 4, "real": 6,
    }
    filters.append(Subject.subject_type == category_type[category])
    if category == "manga":
        filters.append(or_(Subject.source != "bangumi", Subject.platform == "1001"))
    elif category == "novel":
        filters.append(Subject.source == "bangumi")
        filters.append(Subject.platform == "1002")
    elif category == "book":
        filters.append(Subject.source == "bangumi")
        filters.append(or_(
            Subject.platform.is_(None), Subject.platform.not_in(("1001", "1002"))
        ))
    return filters


@router.get("", response_model=None)
def list_subjects(
    request: Request,
    response: Response,
    q: Annotated[str | None, Query(max_length=200)] = None,
    type: Annotated[int | None, Query(ge=1)] = None,
    category: CatalogCategory | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    year_from: Annotated[int | None, Query(ge=1900, le=2200)] = None,
    score_from: Annotated[float | None, Query(ge=0, le=10)] = None,
    include_nsfw: bool = False,
    sort: Literal["score", "date", "title"] = "score",
    stream: bool = False,
    part: Literal["page", "count", "both"] = "both",
    submitted: bool = False,
) -> dict | StreamingResponse:
    catalog_source = request.app.state.catalog_source_mode
    keyword = (q or "").strip()
    series = SERIES_ALIASES.get(unicodedata.normalize("NFKC", keyword).casefold())
    filter_key = (
        catalog_source, request.app.state.search_catalog_revision,
        ("series", series) if series else ("keyword", keyword),
        type, category, year_from, score_from, include_nsfw,
    )
    search_load = request.app.state.search_load
    if submitted and keyword and part != "count":
        search_load.submit()
    filters = []
    if catalog_source == "bangumi":
        filters.append(Subject.source == "bangumi")
    if not include_nsfw:
        filters.append(Subject.is_nsfw == false())
    if type is not None:
        filters.append(Subject.subject_type == type)
    if category is not None:
        filters.extend(category_filters(category))
    if series:
        titles = (Subject.name, Subject.name_cn, Subject.title_english, Subject.title_japanese)
        filters.append(or_(
            *(title.in_(("Naruto", "NARUTO", "ナルト", "NARUTO -ナルト-")) for title in titles),
            *(title.like(f"{_escape_like(prefix)}%", escape="\\")
              for title in titles for prefix in SERIES_TITLE_PREFIXES[series]),
        ))
    elif keyword:
        pattern = f"%{_escape_like(keyword)}%"
        if (
            request.app.state.engine.dialect.name == "mysql"
            and len(keyword) >= 3
            and keyword.isalnum()
        ):
            filters.append(
                text(
                    "MATCH(name, name_cn, title_english, title_japanese) "
                    "AGAINST (:ngram_keyword IN BOOLEAN MODE)"
                ).bindparams(ngram_keyword=keyword)
            )
        filters.append(
            or_(
                Subject.name.like(pattern, escape="\\"),
                Subject.name_cn.like(pattern, escape="\\"),
                Subject.title_english.like(pattern, escape="\\"),
                Subject.title_japanese.like(pattern, escape="\\"),
            )
        )
    if year_from is not None:
        filters.append(Subject.date >= date(year_from, 1, 1))
    if score_from is not None:
        filters.append(Subject.score >= score_from)

    session_factory = request.app.state.session_factory

    def load_total() -> int:
        with search_load.database(session_factory, "count") as session:
            return session.scalar(select(func.count()).select_from(Subject).where(*filters)) or 0

    ordering = {
        "score": (Subject.score.desc(), Subject.popularity.asc()),
        "date": (Subject.date.desc(), Subject.score.desc()),
        "title": (func.coalesce(Subject.name_cn, Subject.name).asc(), Subject.id.asc()),
    }[sort]
    statement = select(Subject).where(*filters).order_by(*ordering, Subject.id.asc())

    def get_items(page_offset: int, page_limit: int) -> list[dict]:
        def load_items() -> list[dict]:
            with search_load.database(session_factory, "page") as session:
                page = statement.offset(page_offset).limit(page_limit)
                return [serialize_catalog_item(item) for item in session.scalars(page)]

        key = (*filter_key, sort, page_limit, page_offset)
        return request.app.state.search_pages.get_or_load(key, load_items)

    def get_total() -> int:
        return request.app.state.search_totals.get_or_load(filter_key, load_total)

    def get_page() -> dict:
        items = get_items(offset, limit + 1)
        return {"items": items[:limit], "has_more": len(items) > limit}

    if stream:
        items = get_page()["items"]

        def events() -> Iterator[str]:
            for start in range(0, len(items), 6):
                yield f"data: {json.dumps({'items': items[start:start + 6]})}\n\n"
            try:
                yield f"data: {json.dumps({'total': get_total()})}\n\n"
            except HTTPException:
                yield f"data: {json.dumps({'error': '搜索暂时繁忙，请重试'})}\n\n"

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    timings = []
    result = {}
    if part != "count":
        started = perf_counter()
        result.update(get_page())
        timings.append(f"page;dur={(perf_counter() - started) * 1000:.2f}")
    if part != "page":
        started = perf_counter()
        result["total"] = get_total()
        timings.append(f"count;dur={(perf_counter() - started) * 1000:.2f}")
    response.headers["Server-Timing"] = ", ".join(timings)
    if part == "both":
        result.pop("has_more")
    return result


@router.get("/{subject_id}")
def get_subject(
    subject_id: int,
    session: Annotated[Session, Depends(get_session)],
) -> dict:
    subject = session.get(Subject, subject_id)
    if subject is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="作品不存在")
    return {"subject": serialize_subject(subject), "collection": None}


@router.get("/{subject_id}/similar")
def get_similar_subjects(
    subject_id: int,
    session: Annotated[Session, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> dict:
    subject = session.get(Subject, subject_id)
    if subject is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="作品不存在")
    return {"items": _similar_subjects(session, subject, limit)}
