# Demo image (spec 019): the app with invented data only. Built by `make demo` through
# deploy/demo/compose.yaml; it holds no secret and reads no .env (see .dockerignore).
# Base images are pinned by multi-arch index digest, each a build at least 14 days old
# when pinned (standing rule 9); Dependabot (`docker`) proposes newer digests.

# uv 0.13.13 (released 2026-12-04)
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# Python 3.12.15 on Debian bookworm (pushed 2026-10-21)
FROM python:3.12-slim-bookworm@sha256:6a0e06f5ba0b373d051aabd3fffb9b873f27f9a2a3a14bcbe37dee6f0e3bbc70 AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim-bookworm@sha256:6a0e06f5ba0b373d051aabd3fffb9b873f27f9a2a3a14bcbe37dee6f0e3bbc70 AS runtime
RUN groupadd --system --gid 10001 briefing \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
       --home-dir /nonexistent --shell /usr/sbin/nologin briefing \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/briefing-demo/memory
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini pyproject.toml ./
COPY backend ./backend
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "backend.app.cli", "serve", "--host", "0.0.0.0", "--port", "8000"]
