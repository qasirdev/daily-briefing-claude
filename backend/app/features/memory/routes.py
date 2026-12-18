"""The memory page: what the briefing remembers about me (spec 015). Login required.

Lines are shown escaped with their markers stripped; marker ids never reach the page. The
text is read from the file per request and goes nowhere else (standing rule 2).
"""

import asyncio

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from backend.app.features.db.session import DB_CONNECTION_ERRORS
from backend.app.features.memory.store import MAX_BYTES, MemoryFile
from backend.app.features.web.app import templates
from backend.app.features.web.auth import require_user

router = APIRouter(dependencies=[Depends(require_user)])


def _line_text(line: str) -> str:
    text = line.strip()
    return text[2:].strip() if text.startswith("- ") else text


@router.get("/memory")
async def memory_page(request: Request) -> Response:
    memory: MemoryFile = request.app.state.memory
    executor = request.app.state.executor
    if executor is not None:
        try:  # settle any `remember` a crash left `pending`, so the page and audit agree
            await executor.reconcile_pending()
        except DB_CONNECTION_ERRORS:
            pass  # the page does not need the database
    result = await asyncio.to_thread(memory.read)
    context: dict[str, object] = {"unavailable": result.status == "unavailable", "limit": MAX_BYTES}
    if result.status != "unavailable":
        try:
            size = memory.path.stat().st_size
        except FileNotFoundError:
            size = 0
        except OSError:
            context["unavailable"] = True
            size = 0
        context["size"] = size
        context["lines"] = [_line_text(r) for r in result.text.split("\n") if r.strip()]
    return templates.TemplateResponse(request, "memory.html", context)
