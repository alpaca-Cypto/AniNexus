from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.engine import make_url

from aninexus_backend import models as models  # noqa: F401
from aninexus_backend.api.assistant import router as assistant_router
from aninexus_backend.api.auth import router as auth_router
from aninexus_backend.api.bangumi import router as bangumi_router
from aninexus_backend.api.catalog_refresh import router as catalog_refresh_router
from aninexus_backend.api.chat_history import index_pending_turns, restore_legacy_threads
from aninexus_backend.api.chat_history import router as chat_history_router
from aninexus_backend.api.collections import router as collections_router
from aninexus_backend.api.dashboard import router as dashboard_router
from aninexus_backend.api.health import router as health_router
from aninexus_backend.api.profile import router as profile_router
from aninexus_backend.api.reminders import router as reminders_router
from aninexus_backend.api.schedules import router as schedules_router
from aninexus_backend.api.subjects import router as subjects_router
from aninexus_backend.config import Settings
from aninexus_backend.db import Base, build_engine, build_session_factory, ensure_mysql_database
from aninexus_backend.models import CatalogRefreshRun
from aninexus_backend.rate_limit import RateLimiter
from aninexus_backend.search_cache import SearchCache, SearchLoad


def create_app(
    database_url: str | None = None,
    auto_create_tables: bool | None = None,
    testing_auth_bypass: bool | None = None,
) -> FastAPI:
    settings = Settings.from_environment()
    resolved_url = database_url if database_url is not None else settings.database_url
    should_create = (
        auto_create_tables if auto_create_tables is not None else settings.auto_create_tables
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not resolved_url:
            raise RuntimeError("DATABASE_URL is required to start the AniNexus API")
        if should_create and make_url(resolved_url).get_backend_name() == "mysql":
            ensure_mysql_database(resolved_url)
        engine = build_engine(resolved_url)
        if should_create:
            Base.metadata.create_all(engine)
        app.state.engine = engine
        app.state.session_factory = build_session_factory(engine)
        if should_create:
            with app.state.session_factory.begin() as session:
                restore_legacy_threads(session)
        app.state.default_user_id = settings.default_user_id
        app.state.testing_auth_bypass = (
            testing_auth_bypass
            if testing_auth_bypass is not None
            else resolved_url == "sqlite+pysqlite:///:memory:"
        )
        app.state.catalog_source_mode = settings.catalog_source_mode
        app.state.settings = settings
        app.state.rate_limiter = RateLimiter()
        app.state.search_catalog_revision = None
        app.state.search_load = SearchLoad()
        app.state.search_totals = SearchCache(capacity=512)
        app.state.search_pages = SearchCache(capacity=128)
        stop_maintenance = asyncio.Event()

        def index_chat_history() -> None:
            with app.state.session_factory() as session:
                index_pending_turns(session)

        def update_search_revision() -> None:
            with app.state.session_factory() as session:
                run = CatalogRefreshRun
                revision = session.execute(
                    select(run.id, run.status, run.finished_at).order_by(run.id.desc()).limit(1)
                ).first()
                app.state.search_catalog_revision = tuple(revision) if revision else None

        async def run_maintenance() -> None:
            while not stop_maintenance.is_set():
                try:
                    await asyncio.wait_for(stop_maintenance.wait(), timeout=10)
                except TimeoutError:
                    for job in (index_chat_history, update_search_revision):
                        try:
                            await asyncio.to_thread(job)
                        except Exception:
                            logging.getLogger(__name__).exception("%s failed", job.__name__)

        maintenance_task = (
            asyncio.create_task(run_maintenance()) if engine.dialect.name == "mysql" else None
        )
        try:
            yield
        finally:
            if maintenance_task is not None:
                stop_maintenance.set()
                await maintenance_task
            engine.dispose()

    app = FastAPI(
        title="AniNexus API",
        version="0.1.0",
        description="Catalog, collection, schedule, and update reminder APIs.",
        lifespan=lifespan,
    )
    api_prefix = "/api/v1"
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(bangumi_router, prefix=api_prefix)
    app.include_router(catalog_refresh_router, prefix=api_prefix)
    app.include_router(subjects_router, prefix=api_prefix)
    app.include_router(collections_router, prefix=api_prefix)
    app.include_router(schedules_router, prefix=api_prefix)
    app.include_router(reminders_router, prefix=api_prefix)
    app.include_router(dashboard_router, prefix=api_prefix)
    app.include_router(chat_history_router, prefix=api_prefix)
    app.include_router(assistant_router, prefix=api_prefix)
    app.include_router(profile_router, prefix=api_prefix)
    app.include_router(auth_router, prefix=api_prefix)

    @app.middleware("http")
    async def private_assistant_responses(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(("/api/v1/chat", "/api/v1/assistant", "/api/v1/models")):
            response.headers.setdefault("Cache-Control", "private, no-store")
        return response

    @app.get("/")
    def root() -> dict[str, str]:
        return {"name": "AniNexus API", "docs": "/docs", "health": "/api/v1/health"}

    return app


app = create_app()


def run() -> None:
    uvicorn.run("aninexus_backend.main:app", host="0.0.0.0", port=8000, reload=False)
