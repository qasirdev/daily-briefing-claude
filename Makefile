.PHONY: check lint typecheck test context pinned claude setup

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
