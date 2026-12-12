# web

## Purpose
Login-protected FastAPI app shell: session auth, same-origin checks, shared Jinja templates and
static files. Other features add routes and templates. Spec: `specs/004-web.md`.

## Owns
- `app.py`: `create_app`, `templates`, `add_template_dir`, `get_session`.
- `auth.py`: `require_user`, `same_origin`, `NotAuthenticated`.
- `templates/base.html`, `templates/login.html`, `static/app.css`.
- Routes: `GET/POST /login`, `POST /logout`, `GET /` (placeholder until briefing pages), `/static`.

## Contracts
- `create_app(settings, sessionmaker | None) -> FastAPI`; raises `RuntimeError` without
  `APP_ACCESS_TOKEN` and `SESSION_SECRET`. Sessionmaker is on `app.state.sessionmaker`.
- Secrets: token >= 16 chars, session secret >= 32; `ALLOWED_HOSTS` gates Host and Origin.
- `require_user`: `/api/*` gets 401, other paths a 303 to `/login`.
- `same_origin`: put it on every non-GET route; Origin, else Referer: http(s),
  hostname in `ALLOWED_HOSTS`, netloc equals `Host`; malformed or missing gives 403.
- `templates` (autoescape on); call `add_template_dir(path)` to register a feature's templates.
- `get_session` yields an `AsyncSession`; `RuntimeError` if the app has no sessionmaker.

## Never
- Add a route without `require_user` (only login and static are public).
- Enable `/docs`, `/redoc` or `/openapi.json`.
- Log tokens, form bodies or session contents.
- Bind uvicorn to anything but 127.0.0.1.

## Test command
`uv run pytest backend/app/features/web`

## Learnings
