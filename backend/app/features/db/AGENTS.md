# db

## Purpose
SQLAlchemy models, async session helpers and Alembic migrations for the daily-briefing Postgres
database. Spec: `specs/003-db.md`.

## Owns
- `models.py`: `Base`, `Task`, `Run`, `RunStep`, `Briefing`, `BriefingItem`, `ActionProposal`, `ActionExecution`, `ItemFeedback`, `Delivery`, `include_app_object`.
- `session.py`: `make_engine`, `make_sessionmaker`, `libpq_url`, `CONNECT_TIMEOUT_S` (5), `with_connect_timeout`, `DB_CONNECTION_ERRORS`.
- `migrations/` (Alembic, config in `/alembic.ini`), `/docker-compose.yml`, `/scripts/dev_db.sh`.
- Tables: `tasks`, `runs`, `run_steps`, `briefings`, `briefing_items`, `action_proposals`, `action_executions` (spec 014), `item_feedback` (migration `0006`, spec 018), `deliveries` (migration `0007`, spec 017). No endpoints.

## Contracts
- `make_engine(url) -> AsyncEngine`; `make_sessionmaker(engine) -> async_sessionmaker`.
- `with_connect_timeout(url, seconds=CONNECT_TIMEOUT_S)` adds `connect_timeout` unless the URL has one. `DB_CONNECTION_ERRORS` is the driver-level tuple (`OperationalError`/`InterfaceError`); it can also match a non-connection failure such as a deadlock.
- `libpq_url(url) -> str` drops `+psycopg` for LangGraph's checkpointer.
- `backend/conftest.py` fixture `db_sessionmaker`: skips without `TEST_DATABASE_URL`, runs
  `alembic upgrade head` once, truncates the app's tables after each test.
- Alembic URL: `TEST_DATABASE_URL` if set, else `load_settings().database_url`.
- `include_app_object` (Alembic `include_object`, used by `env.py` and the drift test) compares
  only `Base.metadata` tables, so LangGraph's checkpoint tables are never dropped or diffed.

## Never
- Change the schema without a new Alembic revision.
- Truncate or drop tables not in `Base.metadata` (LangGraph checkpoint tables live alongside); the demo seed (spec 019; it checks `current_database()` is `briefing_demo` first) is the one exception.
- Run Alembic or db tests without `TEST_DATABASE_URL` set in agent sessions (it would resolve
  keychain references).
- Log or trace task text, titles or notes; log ids and counts only.

## Test command
`uv run pytest backend/app/features/db` (db tests also need `scripts/dev_db.sh up` and
`TEST_DATABASE_URL=postgresql+psycopg://briefing:briefing@localhost:54329/briefing`).

## Learnings
- `make_engine` sets `hide_parameters=True`, so SQL parameters never appear in exception text (standing rule 2).
