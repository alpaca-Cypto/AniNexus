from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager
from logging import getLogger
from threading import BoundedSemaphore, Lock
from time import monotonic

from fastapi import HTTPException


class SearchCache[K, V]:
    """Bounded, process-local TTL cache that shares concurrent misses for the same key."""

    def __init__(self, capacity: int, ttl_seconds: float = 30) -> None:
        self._capacity = capacity
        self._ttl_seconds = ttl_seconds
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._pending: dict[K, Future[V]] = {}
        self._lock = Lock()

    def get_or_load(self, key: K, load: Callable[[], V]) -> V:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                expires_at, value = entry
                if expires_at > monotonic():
                    self._entries.move_to_end(key)
                    return value
                del self._entries[key]

            future = self._pending.get(key)
            is_loader = future is None
            if future is None:
                future = self._pending[key] = Future()

        if not is_loader:
            return future.result()

        try:
            value = load()
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            with self._lock:
                self._entries[key] = (monotonic() + self._ttl_seconds, value)
                if len(self._entries) > self._capacity:
                    self._entries.popitem(last=False)
            future.set_result(value)
            return value
        finally:
            with self._lock:
                del self._pending[key]


class SearchLoad:
    def __init__(self, concurrency: int = 4, queue_limit: int = 16) -> None:
        self._slots = BoundedSemaphore(concurrency)
        self._admission = BoundedSemaphore(concurrency + queue_limit)
        self._lock = Lock()
        self.active = 0
        self.queued = 0
        self.submissions = 0

    def submit(self) -> None:
        with self._lock:
            self.submissions += 1
            getLogger("uvicorn.error").info("search_submit count=%d", self.submissions)

    @contextmanager
    def database(self, factory, operation: str):
        if not self._admission.acquire(blocking=False):
            raise HTTPException(503, "搜索暂时繁忙，请重试", headers={"Retry-After": "1"})
        try:
            started = monotonic()
            with self._lock:
                self.queued += 1
            acquired = self._slots.acquire(timeout=5)
            with self._lock:
                self.queued -= 1
                if acquired:
                    self.active += 1
                active, queued = self.active, self.queued
            if not acquired:
                raise HTTPException(503, "搜索排队超时，请重试", headers={"Retry-After": "1"})
            admitted = monotonic()
            connected = admitted
            try:
                with factory() as session:
                    session.connection()
                    connected = monotonic()
                    yield session
            finally:
                getLogger("uvicorn.error").info(
                    "search_%s active=%d queued=%d admission_ms=%.1f "
                    "checkout_ms=%.1f query_ms=%.1f",
                    operation, active, queued, (admitted - started) * 1000,
                    (connected - admitted) * 1000, (monotonic() - connected) * 1000,
                )
                with self._lock:
                    self.active -= 1
                self._slots.release()
        finally:
            self._admission.release()
