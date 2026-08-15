from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# The suite must be hermetic: tests assert on defaults, and a developer's local .env would
# quietly change what "default" means. Under pytest the environment comes from conftest only.
if "pytest" not in sys.modules:
    # A real environment variable always wins over the file, so `make` targets and CI can
    # override without editing anything, and an exported secret is never shadowed by a
    # stale checkout of .env.
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

EMBEDDING_DIM = 1536
"""Must match vector(1536) in db/migrations/0002. Changing the embedding model means a new
column and a backfill, not an edit here."""

DEV_JWT_SECRET = "dev-only-insecure-secret-replace-in-any-real-deployment"
"""At least 32 bytes so HMAC-SHA256 is used within spec. The API logs a warning when this
value is still in effect."""


@dataclass(frozen=True)
class Settings:
    app_database_url: str
    redis_url: str
    embedding_provider: str
    embedding_model: str
    embedding_batch_size: int
    openai_api_key: str | None
    chunk_target_chars: int
    chunk_max_chars: int
    chunk_overlap_chars: int
    jwt_secret: str
    jwt_algorithm: str
    jwt_issuer: str
    jwt_audience: str
    rate_limit_per_user: int
    rate_limit_per_tenant: int
    rate_limit_window_seconds: int
    upload_dir: str
    max_upload_bytes: int
    retrieval_candidates: int
    retrieval_rrf_k: int
    llm_provider: str
    llm_model: str
    llm_temperature: float
    llm_base_url: str | None
    openrouter_api_key: str | None
    agent_max_steps: int
    agent_retrieval_limit: int
    cors_origins: tuple[str, ...]
    enable_dev_token_endpoint: bool


@lru_cache
def get_settings() -> Settings:
    return Settings(
        app_database_url=os.environ.get(
            "APP_DATABASE_URL",
            "postgresql://rag_app:{}@localhost:5433/rag".format(
                os.environ.get("APP_DB_PASSWORD", "rag_app_dev")
            ),
        ),
        redis_url=os.environ.get("REDIS_URL", "redis://localhost:6380/0"),
        # "hashing" keeps development and tests offline and deterministic; see
        # app/embeddings.py.
        embedding_provider=os.environ.get("EMBEDDING_PROVIDER", "openai"),
        embedding_model=os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small"),
        embedding_batch_size=int(os.environ.get("EMBEDDING_BATCH_SIZE", "64")),
        openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
        chunk_target_chars=int(os.environ.get("CHUNK_TARGET_CHARS", "1200")),
        chunk_max_chars=int(os.environ.get("CHUNK_MAX_CHARS", "2000")),
        chunk_overlap_chars=int(os.environ.get("CHUNK_OVERLAP_CHARS", "150")),
        # HS256 with a shared secret is a development stand-in. Production should verify
        # RS256 against the identity provider's JWKS so this service never holds signing
        # material; see docs/decisions.md.
        # `or`, not a default argument: .env.example ships JWT_SECRET= empty, and an empty
        # signing key would break every token rather than fall back to the dev value.
        jwt_secret=os.environ.get("JWT_SECRET") or DEV_JWT_SECRET,
        jwt_algorithm=os.environ.get("JWT_ALGORITHM", "HS256"),
        jwt_issuer=os.environ.get("JWT_ISSUER", "enterprise-rag"),
        jwt_audience=os.environ.get("JWT_AUDIENCE", "enterprise-rag-api"),
        rate_limit_per_user=int(os.environ.get("RATE_LIMIT_PER_USER", "60")),
        rate_limit_per_tenant=int(os.environ.get("RATE_LIMIT_PER_TENANT", "600")),
        rate_limit_window_seconds=int(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60")),
        upload_dir=os.environ.get("UPLOAD_DIR", "var/uploads"),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024))),
        retrieval_candidates=int(os.environ.get("RETRIEVAL_CANDIDATES", "50")),
        retrieval_rrf_k=int(os.environ.get("RETRIEVAL_RRF_K", "60")),
        llm_provider=os.environ.get("LLM_PROVIDER", "openai"),
        llm_model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
        # Low but not zero: this is a factual retrieval task, not a creative one.
        llm_temperature=float(os.environ.get("LLM_TEMPERATURE", "0.2")),
        # Only for pointing at an OpenAI-compatible gateway or proxy. Each provider supplies
        # its own default, so leaving this unset is the normal case.
        llm_base_url=os.environ.get("LLM_BASE_URL") or None,
        openrouter_api_key=os.environ.get("OPENROUTER_API_KEY") or None,
        # Caps tool-calling rounds per question, which bounds cost and latency.
        agent_max_steps=int(os.environ.get("AGENT_MAX_STEPS", "3")),
        agent_retrieval_limit=int(os.environ.get("AGENT_RETRIEVAL_LIMIT", "6")),
        cors_origins=_csv(os.environ.get("CORS_ORIGINS", "http://localhost:3000")),
        # Mints tokens for any tenant at any clearance. Off unless explicitly enabled, and
        # the API logs a warning while it is on.
        enable_dev_token_endpoint=_flag(os.environ.get("ENABLE_DEV_TOKEN_ENDPOINT")),
    )


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}
