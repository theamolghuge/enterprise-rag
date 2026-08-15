"""Celery application and the async bridge for workers.

Celery tasks are synchronous but the whole data layer is asyncpg. Rather than add a second
database driver, each worker process keeps one event loop and one connection pool alive for
its lifetime and runs coroutines on it. Creating a pool per task would spend more time on
connection handshakes than on work.
"""

from __future__ import annotations

import asyncio
from typing import Any, Coroutine, TypeVar

import asyncpg
from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown

from app.config import get_settings
from app.db import create_pool

T = TypeVar("T")

settings = get_settings()

celery_app = Celery(
    "enterprise_rag",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.ingestion.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    # Acknowledge only after the task finishes, so a worker killed mid-ingestion returns
    # the job to the queue. Combined with the content hash in migration 0005, a redelivery
    # is idempotent rather than duplicating the document.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_time_limit=1800,
    task_soft_time_limit=1740,
    result_expires=86400,
)

_loop: asyncio.AbstractEventLoop | None = None
_pool: asyncpg.Pool | None = None


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop
    if _loop is None or _loop.is_closed():
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
    return _loop


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Entry point from synchronous Celery code into the worker's loop. Call it only from
    the task body: calling it from inside a coroutine would re-enter a running loop."""
    return _get_loop().run_until_complete(coro)


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await create_pool(min_size=1, max_size=4)
    return _pool


@worker_process_init.connect
def _init_worker(**_: Any) -> None:
    _get_loop()


@worker_process_shutdown.connect
def _shutdown_worker(**_: Any) -> None:
    global _pool, _loop
    if _pool is not None:
        run_async(_pool.close())
        _pool = None
    if _loop is not None and not _loop.is_closed():
        _loop.close()
        _loop = None
