from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

HOOK = Path(__file__).resolve().parent.parent / "githooks" / "pre-commit"


def load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("pre_commit_hook", str(HOOK))
    spec = importlib.util.spec_from_loader("pre_commit_hook", loader)
    assert spec
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


hook = load()


def cp(rc: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], rc, out, err)


class Fake:
    def __init__(self, scan: subprocess.CompletedProcess[str] | Exception) -> None:
        self.scan = scan
        self.calls: list[tuple[list[str], Path, float]] = []

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd, timeout))
        if argv[0] == "git":
            return cp(0, out="/repo\n")
        if isinstance(self.scan, Exception):
            raise self.scan
        return self.scan


def which_ok(name: str) -> str:
    return "/bin/gitleaks"


def test_is_executable() -> None:
    assert os.access(HOOK, os.X_OK)


def test_clean_scan_passes() -> None:
    fake = Fake(cp(0))
    assert hook.run_precommit(fake, which_ok, io.StringIO()) == 0
    argv, cwd, timeout = fake.calls[-1]
    assert argv == ["/bin/gitleaks", "git", "--pre-commit", "--staged", "--redact", "--no-banner"]
    assert cwd == Path("/repo")
    assert timeout == 120


def test_leak_blocks() -> None:
    err = io.StringIO()
    assert hook.run_precommit(Fake(cp(1, out="Finding: x")), which_ok, err) == 1
    assert "Finding" in err.getvalue()


def test_missing_gitleaks() -> None:
    err = io.StringIO()
    assert hook.run_precommit(Fake(cp(0)), lambda n: None, err) == 1
    assert "brew install gitleaks" in err.getvalue()


def test_timeout_blocks() -> None:
    err = io.StringIO()
    assert hook.run_precommit(Fake(subprocess.TimeoutExpired("g", 120)), which_ok, err) == 1
    assert "timed out" in err.getvalue()


def test_oserror_blocks() -> None:
    assert hook.run_precommit(Fake(OSError("x")), which_ok, io.StringIO()) == 1


def test_unknown_toplevel_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def runner(argv: Sequence[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
        return cp(128)

    assert hook.run_precommit(runner, which_ok, io.StringIO()) == 1
