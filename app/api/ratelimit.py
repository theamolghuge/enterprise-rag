"""Fixed-window rate limiting in Redis.

Two limits apply to every request: one per user, and a larger one per tenant so a single
customer cannot exhaust embedding or LLM quota for everyone else.

The window is fixed rather than sliding, which permits a burst of up to twice the limit
across a window boundary. That is an accepted trade for two Redis commands per check; a
sliding window would need a sorted set per key and far more memory.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.db import Principal

logger = logging.getLogger(__name__)


class RateLimitExceeded(Exception):
    def __init__(self, scope: str, limit: int, retry_after: int) -> None:
        super().__init__(f"{scope} rate limit of {limit} requests exceeded")
        self.scope = scope
        self.limit = limit
        self.retry_after = retry_after


@dataclass
class RateLimiter:
    redis: Redis
    per_user: int
    per_tenant: int
    window_seconds: int
    key_prefix: str = "rl"

    async def check(self, principal: Principal) -> None:
        window = await self._window_index()
        await self._bump(
            f"{self.key_prefix}:u:{principal.user_id}:{window}", self.per_user, "user"
        )
        await self._bump(
            f"{self.key_prefix}:t:{principal.tenant_id}:{window}",
            self.per_tenant,
            "tenant",
        )

    async def _window_index(self) -> int:
        try:
            seconds, _ = await self.redis.time()
        except RedisError:
            # Falls through to _bump, which will fail open with a logged warning.
            return 0
        return int(seconds) // self.window_seconds

    async def _bump(self, key: str, limit: int, scope: str) -> None:
        try:
            pipe = self.redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, self.window_seconds * 2)
            count, _ = await pipe.execute()
        except RedisError as exc:
            # Fail open. A Redis blip should not take the whole API down; rate limiting
            # protects capacity, it is not an access control (that is RLS's job).
            logger.warning("rate limiter unavailable, allowing request: %s", exc)
            return

        if count > limit:
            raise RateLimitExceeded(scope, limit, retry_after=self.window_seconds)
