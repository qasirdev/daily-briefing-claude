# web

## Purpose
Login-protected FastAPI app shell: session auth, same-origin checks, shared Jinja templates and
static files. Other features add routes and templates. Spec: `specs/004-web.md`.

## Owns
- `app.py`: `create_app`, `templates`, `add_template_dir`, `get_session`.
- `auth.py`: `require_user`, `same_origin`, `NotAuthenticated`.
- `templates/base.html` (skip link, header nav, `main#main`), `templates/login.html`, `static/app.css` (colour tokens, light and dark; `test_contrast.py` checks WCAG AA).
- `pages.py`: `GET /` (briefing, held-for-review form), `POST /briefings/{id}/review`, `GET /runs` (history, keyset cursor `?before=<iso>&before_id=<uuid>`, 20 per page, Older link only when another page exists), `GET /runs/{id}` (run page); `testing.py`: shared test helpers.
- `create_app` also sets `app.state.executor` (approvals) and mounts `approvals.routes`; cards render on `/` for today's published briefing, the run page lists the proposal audit.
- `create_app` also sets `app.state.feedback` (`feedback.store.SqlFeedback`) and mounts `feedback.routes`; `/` shows vote buttons for today's published briefing, `/runs` and `/runs/{id}` show counts.
- `create_app` also sets `app.state.deliveries` (`delivery.service.DeliveryService`, channels from settings, empty when off) and mounts `delivery.routes`; Publish schedules the briefing delivery as a background task; the run page lists deliveries with Retry, `/runs` a Delivery column. `serve_secrets(settings)` is `SERVE_SECRETS` plus the enabled channels' secrets.
- Routes: `GET/POST /login`, `POST /logout`, `/`, `POST /briefings/{id}/review`, `POST /runs/{id}/items/{position}/feedback`, `POST /deliveries/{id}/retry`, `/runs`, `/runs/{id}`, `/static`. Spec: `specs/011-cli-and-pages.md`.

## Contracts
- `create_app(settings, sessionmaker | None) -> FastAPI`; raises `RuntimeError` without
  `APP_ACCESS_TOKEN` and `SESSION_SECRET`. Sessionmaker is on `app.state.sessionmaker`.
- Secrets: token >= 16 chars, session secret >= 32; `ALLOWED_HOSTS` gates Host and Origin.
- `demo_mode`: `create_app` runs `demo.guard.check_demo_settings` first (`DemoRefused`) and generates the session secret per start (`secrets.token_urlsafe(32)`); its lifespan first runs `check_current_database(session, expected_db)` (keyword, default `briefing_demo`), so the app refuses to start on another database; `app.state.memory` uses `DEMO_MEMORY_DIR`. Outside demo mode the public demo token is refused (`RuntimeError`).
- `require_user`: `/api/*` gets 401, other paths a 303 to `/login`.
- `same_origin`: put it on every non-GET route; Origin, else Referer: http(s),
  hostname in `ALLOWED_HOSTS`, netloc equals `Host`; malformed or missing gives 403.
- `templates` (autoescape on); call `add_template_dir(path)` to register a feature's templates.
- `get_session` yields an `AsyncSession`; `RuntimeError` if the app has no sessionmaker.
- Cookie `daily_briefing_session`; every response gets `X-Frame-Options: DENY` and CSP `frame-ancestors 'none'`.
- A driver-level database error (`DB_CONNECTION_ERRORS`) returns the 503 `unavailable.html` page with `Retry-After: 30`, the security headers and fixed copy only (no exception text: it names host and user). `/login` and `/static` keep working.
- A degraded briefing (`BriefingView.degraded`, joined from `runs.degraded`) shows a generic banner linking to the run. The run page shows step detail as sorted `key=value` codes and `Stopped at` only when a failed run's final step is not `ok`.

## Never
- Add a route without `require_user` (only login and static are public).
- Enable `/docs`, `/redoc` or `/openapi.json`.
- Log tokens, form bodies or session contents.
- Bind uvicorn to anything but 127.0.0.1, except in demo mode (`serve --host 0.0.0.0`, meant for its container, spec 019).

## Test command
`uv run pytest backend/app/features/web`

## Learnings
- Logout clears the cookie, but a stolen signed cookie stays valid until it expires (residual risk).
- Tests swap stores via `app.state.briefing_store` / `app.state.run_store` (router-level dependency overrides do not reach shared routers).
