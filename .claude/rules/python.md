---
paths: ["**/*.py"]
---

# Python rules

- Python 3.12; lint and format with ruff, type-check with mypy strict.
- Put pytest tests beside the feature they cover.
- Never log personal data or environment values (standing rule #2).
- Every external call has a timeout and a bounded retry (standing rule #7).
- `plugins/fde-harness/scripts` is stdlib-only: no third-party imports.
