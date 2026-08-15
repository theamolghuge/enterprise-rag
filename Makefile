.PHONY: setup db-up db-down db-reset migrate db-test test psql worker api api-dev web web-install smoke-ui

VENV    := .venv
PY      := $(VENV)/bin/python
TEST_DB := rag_test

setup:
	uv venv --python 3.12 $(VENV)
	uv pip install --python $(PY) -r requirements.txt

db-up:
	docker compose up -d
	@echo "waiting for postgres ..."
	@until docker compose exec -T db pg_isready -U postgres -d rag >/dev/null 2>&1; do sleep 1; done
	@echo "ready"

db-down:
	docker compose down

db-reset:
	docker compose down -v
	$(MAKE) db-up
	$(MAKE) migrate

migrate:
	$(PY) scripts/migrate.py

# The suite truncates tables, so it gets a database of its own. Idempotent: safe to run
# before every test invocation, and it keeps the schema in step with new migrations.
db-test:
	@docker compose exec -T db psql -U postgres -tAc \
	    "SELECT 1 FROM pg_database WHERE datname='$(TEST_DB)'" | grep -q 1 \
	    || docker compose exec -T db createdb -U postgres $(TEST_DB)
	@DATABASE_URL=postgresql://postgres:postgres@localhost:5433/$(TEST_DB) \
	    $(PY) scripts/migrate.py

test: db-test
	$(VENV)/bin/pytest

# Providers come from .env; EMBEDDING_PROVIDER=hashing there keeps runs offline.
worker:
	$(VENV)/bin/celery -A app.ingestion.celery_app:celery_app worker -l info --concurrency 2

api:
	$(VENV)/bin/uvicorn app.api.main:app --reload --port 8000

# The API the web UI expects: dev tokens so it can switch identity, and the UI's origin
# allowed through CORS. Providers are deliberately not set here — they come from .env, so
# adding a real OPENAI_API_KEY there takes effect without editing this target.
api-dev:
	ENABLE_DEV_TOKEN_ENDPOINT=true CORS_ORIGINS=http://localhost:3000 \
	$(VENV)/bin/uvicorn app.api.main:app --reload --port 8000

web-install:
	cd web && npm install

web:
	cd web && npm run dev

# Checks what only shows up on the wire: CORS preflight and CRLF-framed SSE. Needs api-dev
# and worker already running.
smoke-ui:
	$(PY) scripts/smoke_ui.py

psql:
	docker compose exec -it db psql -U postgres -d rag
