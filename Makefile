.PHONY: check lint typecheck test context pinned claude setup db-up db-down migrate run serve test-db eval demo demo-down

check: lint typecheck test context pinned

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy

test:
	uv run pytest

context:
	python3 plugins/fde-harness/scripts/check_context_budget.py .

pinned:
	python3 plugins/fde-harness/scripts/check_pinned_actions.py .github/workflows

claude:
	claude --plugin-dir plugins/fde-harness --permission-mode auto

setup:
	git config core.hooksPath plugins/fde-harness/githooks

db-up:
	scripts/dev_db.sh up

db-down:
	scripts/dev_db.sh down

migrate:
	uv run python -m backend.app.cli migrate

run:
	uv run python -m backend.app.cli run

serve:
	uv run python -m backend.app.cli serve

test-db:
	TEST_DATABASE_URL=postgresql+psycopg://briefing:briefing@localhost:54329/briefing uv run pytest -m db

eval:
	uv run python -m backend.app.cli eval --offline

# Offline demo with invented data: no accounts, no keys (spec 019). Needs Docker Compose v2.
demo:
	docker compose -f deploy/demo/compose.yaml up --build --wait

demo-down:
	docker compose -f deploy/demo/compose.yaml down -v
