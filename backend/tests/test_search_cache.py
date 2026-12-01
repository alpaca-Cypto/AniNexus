import json
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from aninexus_backend import search_cache
from aninexus_backend.main import create_app
from aninexus_backend.models import Subject


def test_catalog_cache_reuses_counts_but_keeps_visibility_and_pages_separate(monkeypatch) -> None:
    monkeypatch.setenv("CATALOG_SOURCE_MODE", "mixed")
    now = 0.0
    monkeypatch.setattr(search_cache, "monotonic", lambda: now)
    app = create_app("sqlite+pysqlite:///:memory:", auto_create_tables=True)
    with TestClient(app) as client:
        with app.state.session_factory.begin() as session:
            session.add_all(
                [
                    Subject(source="bangumi", source_id="1", subject_type=2, name="Anime A"),
                    Subject(source="bangumi", source_id="2", subject_type=2, name="Anime B"),
                    Subject(
                        source="bangumi", source_id="3", subject_type=2, name="Anime C",
                        metadata_json={"nsfw": True},
                    ),
                ]
            )

        queries = []

        @event.listens_for(app.state.engine, "before_cursor_execute")
        def record_query(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        def search(**params):
            response = client.get("/api/v1/subjects", params={"q": "Anime", "limit": 1, **params})
            assert response.status_code == 200
            return response.json()

        first = search()
        assert first["total"] == 2
        assert len(queries) == 2
        assert search(q=" Anime ") == first
        assert len(queries) == 2

        second = search(offset=1)
        assert second["total"] == 2
        assert second["items"] != first["items"]
        assert len(queries) == 3
        assert search(include_nsfw="true")["total"] == 3
        assert len(queries) == 5

        with app.state.session_factory.begin() as session:
            session.add(
                Subject(source="bangumi", source_id="4", subject_type=2, name="Anime D")
            )
        assert search() == first
        now = 31.0
        assert search()["total"] == 3


def test_concurrent_cache_misses_share_one_load(monkeypatch) -> None:
    load_started = Event()
    waiting = Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(search_cache, "Future", ObservedFuture)
    cache = search_cache.SearchCache(capacity=2)

    def load() -> int:
        load_started.set()
        assert waiting.wait(5)
        return 42

    def unexpected_load() -> int:
        pytest.fail("a concurrent cache miss started a second load")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(cache.get_or_load, "query", load)
        assert load_started.wait(5)
        second = executor.submit(cache.get_or_load, "query", unexpected_load)
        assert first.result(timeout=5) == second.result(timeout=5) == 42


def test_catalog_stream_sends_six_cards_per_batch_then_total() -> None:
    app = create_app("sqlite+pysqlite:///:memory:", auto_create_tables=True)
    with TestClient(app) as client:
        with app.state.session_factory.begin() as session:
            session.add_all(
                Subject(source="bangumi", source_id=str(i), subject_type=2, name=f"Anime {i:02}")
                for i in range(15)
            )

        params = {"q": "Anime", "sort": "title", "offset": 2}
        response = client.get("/api/v1/subjects", params={**params, "stream": "true"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = [json.loads(line.removeprefix("data: ")) for line in response.iter_lines() if line]
        assert [len(frame["items"]) for frame in frames[:-1]] == [6, 6, 1]
        assert frames[-1] == {"total": 15}
        ordinary = client.get("/api/v1/subjects", params=params).json()
        assert [item for frame in frames[:-1] for item in frame["items"]] == ordinary["items"]

        empty = client.get("/api/v1/subjects", params={"q": "NO MATCH", "stream": "true"})
        assert empty.text == 'data: {"total": 0}\n\n'


def test_series_aliases_share_the_page_and_do_not_wait_for_a_count():
    app = create_app("sqlite+pysqlite:///:memory:", auto_create_tables=True)
    with TestClient(app) as client:
        with app.state.session_factory.begin() as session:
            session.add_all([
                Subject(source="bangumi", source_id="first", subject_type=2, name="Naruto"),
                Subject(source="bangumi", source_id="second", subject_type=2,
                        name="火影忍者疾风传"),
                Subject(source="bangumi", source_id="manga", subject_type=1,
                        name="火影忍者", platform="1001"),
                Subject(source="bangumi", source_id="unrelated", subject_type=2, name="忍者物语"),
            ])
        statements = []

        @event.listens_for(app.state.engine, "before_cursor_execute")
        def record_query(_conn, _cursor, statement, *_args):
            statements.append(statement)

        params = {"part": "page", "category": "anime", "limit": 1, "submitted": True}
        first = client.get("/api/v1/subjects", params={**params, "q": "火影"}).json()
        for alias in (" 火影忍者 ", "ＮＡＲＵＴＯ"):
            assert client.get("/api/v1/subjects", params={**params, "q": alias}).json() == first
        assert first["has_more"] is True
        assert len(statements) == 1
        assert "count(" not in statements[0].lower()
        assert app.state.search_load.submissions == 3

        count = client.get("/api/v1/subjects", params={**params, "part": "count", "q": "Naruto"})
        assert count.json() == {"total": 2}
        assert "count;dur=" in count.headers["Server-Timing"]
        other = client.get("/api/v1/subjects", params={**params, "q": "忍者"}).json()
        assert other != first
        app.state.search_catalog_revision = (1, "completed")
        assert client.get("/api/v1/subjects", params={**params, "q": "Naruto"}).json() == first
        assert len(statements) == 4
