# Tasks

## What
The owner keeps a list of tasks (title, notes, due date, priority, open or done) through a web
page and a JSON API. The briefing agent reads the open tasks every weekday, so this is one of its
two inputs.

## Constraints
- Standing rule 1: every route requires login; every non-GET route also checks `same_origin`.
- Standing rule 2: never log task titles or notes; log ids and counts only.
- `title` is stripped, 1-200 characters; `notes` at most 2000; `priority` 1-3 (1 highest, default 2).
- Listing order: open before done, then due date ascending (no date last), then priority, then creation time.
- Task text is rendered with autoescape on.
- `PATCH /api/tasks/{id}` replaces the editable fields and sets `status` when given; unknown ids give 404.

## Acceptance checks
1. `test_title_stripped_and_required`: titles are stripped; empty or blank titles are rejected.
2. `test_priority_bounds`: priority outside 1-3 is rejected.
3. `test_notes_length`: notes over 2000 characters are rejected.
4. `test_create_list_order`: `list_tasks` orders by status, due date (nulls last), priority.
5. `test_set_status_done_hides_from_open`: a done task leaves `list_open_tasks`.
6. `test_update_unknown_returns_none`: updating an unknown id returns `None`.
7. `test_api_crud_roundtrip`: create, list, patch and delete through `/api/tasks`; unknown id gives 404.
8. `test_form_add_redirects_and_lists`: `POST /tasks` returns 303 to `/tasks` and the row shows `id="task-<uuid>"`.
9. `test_task_text_is_escaped`: a title `<script>x</script>` renders as `&lt;script&gt;`.
10. `test_api_requires_login`: `/api/tasks` returns 401 without a session.
11. `test_form_missing_title_shows_error`: `POST /tasks` with a missing or blank title re-renders the page with 422 and a generic message.

## Out of scope
- Recurring tasks, tags, search, pagination.

## Assumptions
- A single owner, so tasks have no user column.
