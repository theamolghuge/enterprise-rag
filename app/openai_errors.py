"""Telling retryable OpenAI failures apart from hopeless ones.

A 429 from OpenAI means one of two unrelated things. Genuine rate limiting clears if you
wait, so backing off and retrying is exactly right. An exhausted credit balance does not
clear on its own, and retrying it only adds latency to a certain failure — four completion
attempts turn an instant, actionable error into a thirty-second wait, and five embedding
attempts with backoff turn it into a multi-minute ingestion job that fails anyway, then gets
redelivered by Celery to do it again.

Both cases arrive as `RateLimitError`, so the status code cannot distinguish them; the error
body has to be read.
"""

from __future__ import annotations

QUOTA_MARKERS = frozenset(
    {
        "insufficient_quota",
        "credit_balance_exhausted",
        "billing_hard_limit_reached",
        "billing_not_active",
    }
)


def is_quota_exhausted(exc: Exception) -> bool:
    """True when the account is out of credits or otherwise billing-blocked."""
    markers: set[object] = {getattr(exc, "code", None), getattr(exc, "type", None)}

    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            markers |= {error.get("code"), error.get("type")}

    if markers & QUOTA_MARKERS:
        return True

    # Fallback for SDK paths that surface only a rendered message.
    text = str(exc).lower()
    return any(marker in text for marker in QUOTA_MARKERS)
