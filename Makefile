.PHONY: check lint typecheck test context pinned claude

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
	@if [ -f plugins/fde-harness/scripts/check_pinned_actions.py ]; then \
		python3 plugins/fde-harness/scripts/check_pinned_actions.py .github/workflows; \
	fi

claude:
	claude --plugin-dir plugins/fde-harness --permission-mode auto
