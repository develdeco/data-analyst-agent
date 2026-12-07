# Targets run on the host with uv (Python 3.12) against the compose databases.
# Windows without make: run the commands after each target by hand (see README).
.PHONY: help up down dev seed test test-unit eval lint typecheck web check

help:
	@echo "up | down | dev | seed | test | test-unit | eval | lint | typecheck | web | check"

up:            ## build and start everything (databases, seed, api + web on :8000)
	docker compose up -d --build

down:
	docker compose down

dev:           ## databases in docker; api (reload) and vite dev server on the host
	docker compose up -d warehouse appdb
	uv run python -m analyst.seed --if-empty
	cd web && npm install --no-audit --no-fund
	RELOAD=1 uv run python -m analyst.api & cd web && npm run dev

seed:          ## rebuild the warehouse with the full deterministic dataset
	docker compose up -d warehouse appdb
	uv run python -m analyst.seed --scale full

test:          ## unit + integration tests (Testcontainers; no network, fake chat model)
	uv run pytest

test-unit:
	uv run pytest -m "not integration"

eval:          ## full eval suite against the seeded compose warehouse (needs ANTHROPIC_API_KEY)
	uv run python -m analyst.evals run

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run pyright

web:
	cd web && npm ci --no-audit --no-fund && npm run build

check: lint typecheck test
