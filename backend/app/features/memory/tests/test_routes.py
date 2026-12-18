"""Acceptance checks for the memory page in specs/015-memory.md (tmp_path only)."""

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.features.memory.store import PREFERENCES_FILE, MemoryFile
from backend.app.features.web.app import create_app
from backend.app.features.web.testing import (
    EmptyBriefingStore,
    EmptyRunStore,
    login,
    make_settings,
)


def _client(directory: Path, *, logged_in: bool = True) -> TestClient:
    app = create_app(make_settings(), None)
    app.state.briefing_store = EmptyBriefingStore()
    app.state.run_store = EmptyRunStore()
    app.state.memory = MemoryFile(directory)
    client = TestClient(app, follow_redirects=False)
    if logged_in:
        login(client)
    return client


def test_memory_page_lists_lines_escaped(tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    memory.append_line("Prefer <b>mornings</b> & tea", "0123456789ab")
    memory.append_line("Short replies", "ba9876543210")
    response = _client(tmp_path).get("/memory")
    assert response.status_code == 200
    html = response.text
    assert "Prefer &lt;b&gt;mornings&lt;/b&gt; &amp; tea" in html
    assert "<b>mornings</b>" not in html
    assert "Short replies" in html
    assert "k:0123456789ab" not in html and "&lt;!--" not in html
    size = (tmp_path / PREFERENCES_FILE).stat().st_size
    assert f"{size} of 4096 bytes" in html


def test_memory_page_absent_file_says_no_preferences(tmp_path: Path) -> None:
    html = _client(tmp_path / "nowhere").get("/memory").text
    assert "No preferences yet." in html
    assert "0 of 4096 bytes" in html


def test_memory_page_requires_login(tmp_path: Path) -> None:
    response = _client(tmp_path, logged_in=False).get("/memory")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_memory_page_read_failure_message(tmp_path: Path) -> None:
    (tmp_path / PREFERENCES_FILE).mkdir()  # reading a directory raises OSError
    response = _client(tmp_path).get("/memory")
    assert response.status_code == 200
    assert "Preferences could not be read." in response.text
    assert "No preferences yet." not in response.text


class _CountingExecutor:
    def __init__(self) -> None:
        self.calls = 0

    async def reconcile_pending(self) -> int:
        self.calls += 1
        return 0


def test_memory_page_reconciles_pending_rows_first(tmp_path: Path) -> None:
    client = _client(tmp_path)
    executor = _CountingExecutor()
    client.app.state.executor = executor  # type: ignore[attr-defined]
    assert client.get("/memory").status_code == 200
    assert executor.calls == 1


def test_startup_reconciles_pending_rows(tmp_path: Path) -> None:
    app = create_app(make_settings(), None)
    executor = _CountingExecutor()
    app.state.executor = executor
    with TestClient(app):
        pass
    assert executor.calls == 1
