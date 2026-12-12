"""FastAPI app factory: login, session cookie, shared templates and static files."""

import hmac
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.app.features.config.settings import Settings
from backend.app.features.web.auth import (
    OWNER,
    USER_KEY,
    NotAuthenticated,
    require_user,
    same_origin,
)

WEB_DIR = Path(__file__).parent
REQUIRED_MSG = "APP_ACCESS_TOKEN and SESSION_SECRET are required"
MIN_TOKEN_LEN = 16
MIN_SECRET_LEN = 32
SESSION_MAX_AGE_S = 7 * 24 * 60 * 60

_loaders: list[FileSystemLoader] = [FileSystemLoader(WEB_DIR / "templates")]
templates = Jinja2Templates(env=Environment(loader=ChoiceLoader(_loaders), autoescape=True))


def add_template_dir(path: Path) -> None:
    """Append a feature's template directory to the shared search path."""
    if not any(path == Path(*loader.searchpath) for loader in _loaders):
        _loaders.append(FileSystemLoader(path))


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    maker: async_sessionmaker[AsyncSession] | None = request.app.state.sessionmaker
    if maker is None:
        raise RuntimeError("App was built without a database sessionmaker")
    async with maker() as session:
        yield session


def create_app(
    settings: Settings, sessionmaker: async_sessionmaker[AsyncSession] | None
) -> FastAPI:
    token = settings.app_access_token.get_secret_value() if settings.app_access_token else ""
    secret = settings.session_secret.get_secret_value() if settings.session_secret else ""
    if len(token) < MIN_TOKEN_LEN:
        raise RuntimeError(f"{REQUIRED_MSG}: APP_ACCESS_TOKEN needs {MIN_TOKEN_LEN}+ characters")
    if len(secret) < MIN_SECRET_LEN:
        raise RuntimeError(f"{REQUIRED_MSG}: SESSION_SECRET needs {MIN_SECRET_LEN}+ characters")
    access_token = token.encode()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sessionmaker = sessionmaker
    app.state.allowed_hosts = list(settings.allowed_hosts)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        same_site="strict",
        https_only=False,
        max_age=SESSION_MAX_AGE_S,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    from backend.app.features.tasks.routes import router as tasks_router  # circular otherwise

    add_template_dir(WEB_DIR.parent / "tasks" / "templates")
    # Not include_router: the route-walk test needs plain APIRoute entries on the app.
    app.router.routes.extend(tasks_router.routes)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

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

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_user)])
    async def home(request: Request) -> Response:
        return templates.TemplateResponse(request, "home.html", {})

    return app
