"""Tests for the Stop test-gate hook."""

from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from hook_test_gate import (
    INVALID_COMMAND,
    NO_COMMAND,
    InvalidTestCommand,
    load_test_command,
    main,
)
from hooklib import INVALID_CONFIG, InvalidConfig

TEST_CMD = ["make", "check"]
PROBE = ["make", "-n", "check"]


@pytest.fixture(autouse=True)
def gate_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FDE_HARNESS_TEST_GATE", raising=False)


class FakeRunner:
    def __init__(self, handler: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> None:
        self.handler = handler
        self.calls: list[tuple[list[str], Path, float]] = []

    def __call__(
        self, argv: Sequence[str], cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd, timeout))
        return self.handler(list(argv))


def cp(
    argv: list[str], rc: int = 0, out: str = "", err: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(argv, rc, out, err)


def make_runner(
    *,
    root: Path,
    inside: bool = True,
    status: str = " M x.py\n",
    test: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    make_target: int = 0,
) -> FakeRunner:
    def handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["git", "rev-parse"]:
            return cp(argv, 0 if inside else 128, f"{root}\n" if inside else "")
        if argv[:2] == ["git", "status"]:
            return cp(argv, 0, status)
        if argv == PROBE:
            return cp(argv, make_target)
        if test is not None:
            return test(argv)
        return cp(argv)

    return FakeRunner(handler)


def run(cwd: Path, runner: FakeRunner, **payload: Any) -> tuple[int, str]:
    stdin = io.StringIO(json.dumps({"cwd": str(cwd), **payload}))
    err = io.StringIO()
    return main(stdin, err, runner), err.getvalue()


def test_stop_hook_active_exits_zero(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path)
    assert run(tmp_path, runner, stop_hook_active=True)[0] == 0
    assert runner.calls == []


def test_truthy_string_stop_hook_active_does_not_short_circuit(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path, test=lambda a: cp(a, 1, "boom"))
    assert run(tmp_path, runner, stop_hook_active="true")[0] == 2


def test_not_git_repo_exits_zero(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path, inside=False)
    assert run(tmp_path, runner)[0] == 0
    assert all(c[0][0] == "git" for c in runner.calls)


def test_clean_tree_exits_zero(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path, status="")
    assert run(tmp_path, runner)[0] == 0
    assert not any(c[0] == TEST_CMD for c in runner.calls)


def test_passing_tests_exit_zero(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path)
    assert run(tmp_path, runner)[0] == 0
    assert runner.calls[-1] == (TEST_CMD, tmp_path, 840)


def test_failing_tests_exit_two_with_last_60_lines(tmp_path: Path) -> None:
    out = "\n".join(f"line{i}" for i in range(100))
    runner = make_runner(root=tmp_path, test=lambda a: cp(a, 1, out, "stderr-tail"))
    code, err = run(tmp_path, runner)
    assert code == 2
    assert err.startswith("Checks failed — fix before finishing:\n")
    assert "stderr-tail" in err
    assert "line99" in err
    assert "line40" not in err
    assert len(err.split("\n", 1)[1].splitlines()) == 60


def test_test_timeout_exits_one(tmp_path: Path) -> None:
    def boom(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 840)

    code, err = run(tmp_path, make_runner(root=tmp_path, test=boom))
    assert code == 1
    assert "test gate timed out; run make check manually" in err


def test_test_command_oserror_exits_one(tmp_path: Path) -> None:
    def boom(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("make")

    code, err = run(tmp_path, make_runner(root=tmp_path, test=boom))
    assert code == 1
    assert err.startswith("test gate could not run make check: ")


def test_git_failures_fail_open(tmp_path: Path) -> None:
    def timeout(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 10)

    def oserr(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise OSError("no git")

    assert run(tmp_path, FakeRunner(timeout))[0] == 0
    assert run(tmp_path, FakeRunner(oserr))[0] == 0
    bad_status = FakeRunner(
        lambda a: cp(a, 0, f"{tmp_path}\n") if a[1] == "rev-parse" else cp(a, 128, "x")
    )
    assert run(tmp_path, bad_status)[0] == 0


def write_config(cwd: Path, text: str) -> None:
    (cwd / ".claude").mkdir()
    (cwd / ".claude" / "fde-harness.json").write_text(text)


def test_config_overrides_command(tmp_path: Path) -> None:
    write_config(tmp_path, json.dumps({"test_command": "uv run pytest -q"}))
    assert load_test_command(tmp_path) == ["uv", "run", "pytest", "-q"]


@pytest.mark.parametrize("raw", [b"{not json", b"", b"[1]", b'"make check"', b"null", b"\xff\xfe"])
def test_malformed_config_file_is_reported_not_skipped(tmp_path: Path, raw: bytes) -> None:
    (tmp_path / ".claude").mkdir()  # not JSON, JSON that is not an object, or not UTF-8
    (tmp_path / ".claude" / "fde-harness.json").write_bytes(raw)
    with pytest.raises(InvalidConfig):
        load_test_command(tmp_path)
    runner = make_runner(root=tmp_path)
    code, err = run(tmp_path, runner)
    # Like an invalid test_command: exit 1, shown to the user; never read as an absent file.
    assert (code, err) == (1, INVALID_CONFIG + "\n")
    assert INVALID_CONFIG == "fde-harness: invalid .claude/fde-harness.json"
    assert all(c[0][0] == "git" for c in runner.calls)  # neither the probe nor make check


def test_missing_config_has_no_command(tmp_path: Path) -> None:
    assert load_test_command(tmp_path) is None


def test_config_without_the_key_has_no_command(tmp_path: Path) -> None:
    for text in ("{}", '{"features_dir": "src"}'):
        write_config(tmp_path, text)
        assert load_test_command(tmp_path) is None
        (tmp_path / ".claude" / "fde-harness.json").unlink()
        (tmp_path / ".claude").rmdir()


@pytest.mark.parametrize(
    "text",
    [
        '{"test_command": 5}',
        '{"test_command": null}',
        '{"test_command": "  "}',
        '{"test_command": "a \'b"}',
    ],
)
def test_invalid_test_command_is_reported_not_skipped(tmp_path: Path, text: str) -> None:
    write_config(tmp_path, text)
    with pytest.raises(InvalidTestCommand):
        load_test_command(tmp_path)
    runner = make_runner(root=tmp_path)
    code, err = run(tmp_path, runner)
    # Exit 1: shown to the user, does not block Claude; distinct from the skip (exit 0).
    assert (code, err) == (1, INVALID_COMMAND + "\n")
    assert INVALID_COMMAND == "fde-harness: invalid test_command in .claude/fde-harness.json"
    assert all(c[0][0] == "git" for c in runner.calls)  # neither the probe nor make check


def test_subdirectory_cwd_uses_repo_root(tmp_path: Path) -> None:
    sub = tmp_path / "pkg" / "deep"
    sub.mkdir(parents=True)
    write_config(tmp_path, json.dumps({"test_command": "uv run pytest -q"}))
    runner = make_runner(root=tmp_path)
    assert run(sub, runner)[0] == 0
    assert runner.calls[0][0] == ["git", "rev-parse", "--show-toplevel"]
    assert runner.calls[0][1:] == (sub, 10)
    status = next(c for c in runner.calls if c[0][:2] == ["git", "status"])
    assert status[1] == tmp_path
    assert runner.calls[-1] == (["uv", "run", "pytest", "-q"], tmp_path, 840)


def test_env_off_skips_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = make_runner(root=tmp_path)
    for value in ("off", "OFF", "Off"):
        monkeypatch.setenv("FDE_HARNESS_TEST_GATE", value)
        assert run(tmp_path, runner)[0] == 0
    assert runner.calls == []


def test_env_other_value_keeps_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FDE_HARNESS_TEST_GATE", "on")
    runner = make_runner(root=tmp_path)
    assert run(tmp_path, runner)[0] == 0
    assert runner.calls


def test_timeout_message_names_configured_command(tmp_path: Path) -> None:
    write_config(tmp_path, json.dumps({"test_command": "uv run pytest -q"}))

    def boom(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 840)

    code, err = run(tmp_path, make_runner(root=tmp_path, test=boom))
    assert code == 1
    assert "test gate timed out; run uv run pytest -q manually" in err


def test_no_config_probes_make_check_then_runs_it(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path)
    assert run(tmp_path, runner)[0] == 0
    commands = [c[0] for c in runner.calls]
    assert commands[-2:] == [PROBE, TEST_CMD]
    assert runner.calls[-2][1:] == (tmp_path, 10)


def test_no_config_and_no_check_target_skips(tmp_path: Path) -> None:
    runner = make_runner(root=tmp_path, make_target=2, test=lambda a: cp(a, 1, "boom"))
    code, err = run(tmp_path, runner)
    assert (code, err) == (0, NO_COMMAND + "\n")
    assert NO_COMMAND == "fde-harness: no test command configured"
    assert TEST_CMD not in [c[0] for c in runner.calls]


def test_probe_failures_skip(tmp_path: Path) -> None:
    def broken(exc: Exception) -> FakeRunner:
        def handler(argv: list[str]) -> subprocess.CompletedProcess[str]:
            if argv[0] == "git":
                return cp(argv, 0, f"{tmp_path}\n" if argv[1] == "rev-parse" else " M x\n")
            raise exc

        return FakeRunner(handler)

    for exc in (FileNotFoundError("make"), subprocess.TimeoutExpired(PROBE, 10)):
        runner = broken(exc)
        assert run(tmp_path, runner) == (0, NO_COMMAND + "\n")
        assert [c[0] for c in runner.calls][-1] == PROBE


def test_configured_command_skips_the_probe(tmp_path: Path) -> None:
    write_config(tmp_path, json.dumps({"test_command": "uv run pytest -q"}))
    runner = make_runner(root=tmp_path)
    assert run(tmp_path, runner)[0] == 0
    assert PROBE not in [c[0] for c in runner.calls]
