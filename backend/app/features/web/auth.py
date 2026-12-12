"""Session auth and same-origin dependencies (standing rule 1)."""

from urllib.parse import urlsplit

from fastapi import HTTPException, Request

USER_KEY = "user"
OWNER = "owner"


class NotAuthenticated(Exception):
    """Raised for an unauthenticated HTML request; the app turns it into a redirect."""


def require_user(request: Request) -> str:
    user = request.session.get(USER_KEY)
    if user != OWNER:
        if request.url.path.startswith("/api/"):
            raise HTTPException(status_code=401, detail="Not authenticated")
        raise NotAuthenticated
    return str(user)


def same_origin(request: Request) -> None:
    """Origin (else Referer) must be http(s), an allowed host, and match the Host header."""
    source = request.headers.get("origin") or request.headers.get("referer")
    host = request.headers.get("host")
    if not source or not host:
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")
    try:
        parts = urlsplit(source)
    except ValueError:
        raise HTTPException(status_code=403, detail="Cross-origin request rejected") from None
    allowed = {h.lower() for h in request.app.state.allowed_hosts}
    if (
        parts.scheme.lower() not in ("http", "https")
        or (parts.hostname or "").lower() not in allowed
        or parts.netloc.lower() != host.lower()
    ):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")
