# tasks

## Purpose
The owner's task list: store, JSON API and HTML page. The briefing agent reads open tasks.
Spec: `specs/005-tasks.md`.

## Owns
- `schemas.py`: `TaskIn`, `TaskOut`, `TaskUpdate`.
- `repo.py`: `list_tasks`, `list_open_tasks`, `create_task`, `update_task`, `set_status`, `delete_task`.
- `routes.py`, `templates/tasks.html`.
- Routes: `GET/POST /api/tasks`, `PATCH/DELETE /api/tasks/{id}`, `GET/POST /tasks`,
  `POST /tasks/{id}/done`, `POST /tasks/{id}/delete`.

## Contracts
- `TaskIn(title 1-200 stripped, notes <= 2000 | None, due_date | None, priority 1-3 = 2)`;
  `TaskOut` adds `id` and `status` (`open` | `done`).
- Order: open first, due date ascending nulls last, priority, created_at.
- Repo functions commit; `update_task`, `set_status` return `None` for unknown ids.
- `PATCH` is a full replacement of editable fields; `status` optional.
- Every route has `require_user`; non-GET also `same_origin`.

## Never
- Log titles or notes (standing rule 2).
- Render task text with `|safe`.
- Import from other features' internals other than `web` (app, auth) and `db.models`.

## Test command
`uv run pytest backend/app/features/tasks` (db tests need `TEST_DATABASE_URL`)

## Learnings
- `create_app` imports the router inside the function to avoid a circular import with `web.app`.
