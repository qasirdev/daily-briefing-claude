"""FastAPI app factory: login, session cookie, shared templates and static files."""

import hmac
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.app.features.approvals.executor import Executor
from backend.app.features.briefing.store import SqlBriefingStore
from backend.app.features.config.settings import Settings
from backend.app.features.db.session import DB_CONNECTION_ERRORS
from backend.app.features.delivery.channels import channels_from_settings, delivery_secrets
from backend.app.features.delivery.service import DeliveryService
from backend.app.features.demo.guard import (
    DEMO_DATABASE_NAME,
    OUTSIDE_DEMO_REFUSAL,
    check_current_database,
    check_demo_settings,
    uses_demo_token,
)
from backend.app.features.feedback.store import SqlFeedback
from backend.app.features.memory.store import MemoryFile
from backend.app.features.runs.repo import RunStore
from backend.app.features.runs.tracing import disable_third_party_tracing
from backend.app.features.web.auth import (
    OWNER,
    USER_KEY,
    NotAuthenticated,
    require_user,
    same_origin,
)

WEB_DIR = Path(__file__).parent
# Least privilege (rule 12): the web process resolves only these, plus the secrets of the
# enabled delivery channels, because Publish delivers.
SERVE_SECRETS = ("database_url", "app_access_token", "session_secret")
REQUIRED_MSG = "APP_ACCESS_TOKEN and SESSION_SECRET are required"
MIN_TOKEN_LEN = 16
MIN_SECRET_LEN = 32
SESSION_MAX_AGE_S = 7 * 24 * 60 * 60
SESSION_COOKIE = "daily_briefing_session"
SECURITY_HEADERS = {
    b"x-frame-options": b"DENY",
    b"content-security-policy": b"frame-ancestors 'none'",
}


class SecurityHeadersMiddleware:
    """Add anti-framing headers to every response, errors and redirects included."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v) for k, v in message["headers"] if k.lower() not in SECURITY_HEADERS
                ]
                message = {**message, "headers": [*headers, *SECURITY_HEADERS.items()]}
            await send(message)

        await self.app(scope, receive, send_with_headers)


_loaders: list[FileSystemLoader] = [FileSystemLoader(WEB_DIR / "templates")]
templates = Jinja2Templates(env=Environment(loader=ChoiceLoader(_loaders), autoescape=True))


def add_template_dir(path: Path) -> None:
    """Append a feature's template directory to the shared search path."""
    if not any(path == Path(*loader.searchpath) for loader in _loaders):
        _loaders.append(FileSystemLoader(path))


def serve_secrets(settings: Settings) -> list[str]:
    """The serve secret set: the base set plus `delivery_secrets` (unchanged when off)."""
    return [*SERVE_SECRETS, *delivery_secrets(settings)]


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    maker: async_sessionmaker[AsyncSession] | None = request.app.state.sessionmaker
    if maker is None:
        raise RuntimeError("App was built without a database sessionmaker")
    async with maker() as session:
        yield session


def create_app(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession] | None,
    *,
    expected_db: str = DEMO_DATABASE_NAME,
) -> FastAPI:
    disable_third_party_tracing()
    if settings.demo_mode:
        check_demo_settings(settings)  # raises DemoRefused before anything is built
    elif uses_demo_token(settings):
        raise RuntimeError(OUTSIDE_DEMO_REFUSAL)  # the public token opens only the demo
    token = settings.app_access_token.get_secret_value() if settings.app_access_token else ""
    secret = settings.session_secret.get_secret_value() if settings.session_secret else ""
    if settings.demo_mode:
        secret = secrets.token_urlsafe(32)  # per start; the guard refused a configured one
    if len(token) < MIN_TOKEN_LEN:
        raise RuntimeError(f"{REQUIRED_MSG}: APP_ACCESS_TOKEN needs {MIN_TOKEN_LEN}+ characters")
    if len(secret) < MIN_SECRET_LEN:
        raise RuntimeError(f"{REQUIRED_MSG}: SESSION_SECRET needs {MIN_SECRET_LEN}+ characters")
    access_token = token.encode()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        if settings.demo_mode and sessionmaker is not None:
            # The server confirms `briefing_demo` before the app serves or writes anything;
            # a mismatch raises `DemoRefused` and the app refuses to start (spec 019).
            async with sessionmaker() as session:
                await check_current_database(session, expected_db)
        executor = application.state.executor
        if executor is not None:
            try:  # best effort: close any `remember` row a crash left `pending`
                await executor.reconcile_pending()
            except DB_CONNECTION_ERRORS:
                logging.getLogger(__name__).warning("reconcile_pending_failed")
        deliveries = application.state.deliveries
        if deliveries is not None:
            try:  # best effort: a crashed sender's `pending` delivery becomes `unknown`
                await deliveries.reconcile_orphans()
            except DB_CONNECTION_ERRORS:
                logging.getLogger(__name__).warning("reconcile_deliveries_failed")
        yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.sessionmaker = sessionmaker
    app.state.briefing_store = (
        SqlBriefingStore(sessionmaker, tz=settings.briefing_tz) if sessionmaker else None
    )
    app.state.run_store = RunStore(sessionmaker) if sessionmaker else None
    app.state.feedback = SqlFeedback(sessionmaker) if sessionmaker else None
    app.state.memory = MemoryFile(settings.memory_path())
    app.state.executor = Executor(sessionmaker, memory=app.state.memory) if sessionmaker else None
    channels = channels_from_settings(settings)  # [] when delivery is off
    app.state.deliveries = DeliveryService(sessionmaker, channels) if sessionmaker else None
    app.state.allowed_hosts = list(settings.allowed_hosts)
    app.state.briefing_tz = settings.briefing_tz
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie=SESSION_COOKIE,
        same_site="strict",
        https_only=False,
        max_age=SESSION_MAX_AGE_S,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(SecurityHeadersMiddleware)  # outermost: covers every response
    from backend.app.features.approvals.routes import router as approvals_router  # circular
    from backend.app.features.delivery.routes import router as delivery_router  # circular
    from backend.app.features.feedback.routes import router as feedback_router  # circular
    from backend.app.features.memory.routes import router as memory_router  # circular
    from backend.app.features.tasks.routes import router as tasks_router  # circular otherwise
    from backend.app.features.web.pages import router as pages_router  # circular otherwise

    add_template_dir(WEB_DIR.parent / "tasks" / "templates")
    add_template_dir(WEB_DIR.parent / "approvals" / "templates")
    add_template_dir(WEB_DIR.parent / "memory" / "templates")
    # Not include_router: the route-walk test needs plain APIRoute entries on the app.
    app.router.routes.extend(tasks_router.routes)
    app.router.routes.extend(approvals_router.routes)
    app.router.routes.extend(feedback_router.routes)
    app.router.routes.extend(delivery_router.routes)
    app.router.routes.extend(memory_router.routes)
    app.router.routes.extend(pages_router.routes)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

    @app.exception_handler(Exception)
    async def _server_error(request: Request, exc: Exception) -> Response:
        # Runs inside ServerErrorMiddleware, outside our header middleware, so add them here.
        # No detail: exception text can carry task or event text (rule 2).
        return PlainTextResponse(
            "Internal Server Error",
            status_code=500,
            headers={k.decode(): v.decode() for k, v in SECURITY_HEADERS.items()},
        )

    async def _database_unavailable(request: Request, exc: Exception) -> Response:
        # Fixed copy, no exception text: it names the host and user (rules 2 and 12).
        return templates.TemplateResponse(
            request,
            "unavailable.html",
            {},
            status_code=503,
            headers={"Retry-After": "30"},
        )

    for error_type in DB_CONNECTION_ERRORS:
        app.add_exception_handler(error_type, _database_unavailable)

    @app.exception_handler(NotAuthenticated)
    async def _redirect_to_login(request: Request, exc: NotAuthenticated) -> Response:
        return RedirectResponse("/login", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request) -> Response:
        return templates.TemplateResponse(request, "login.html", {"error": None})

    @app.post("/login", dependencies=[Depends(same_origin)])
    async def login(request: Request, token: Annotated[str, Form()]) -> Response:
        if not hmac.compare_digest(token.encode(), access_token):
            return templates.TemplateResponse(
                request, "login.html", {"error": "Wrong token"}, status_code=401
            )
        request.session[USER_KEY] = OWNER
        return RedirectResponse("/", status_code=303)

    @app.post("/logout", dependencies=[Depends(same_origin), Depends(require_user)])
    async def logout(request: Request) -> Response:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    return app
