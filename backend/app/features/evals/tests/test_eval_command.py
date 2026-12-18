"""Acceptance check 16 in specs/012-evals.md: the `eval` command."""

import json
from pathlib import Path

import pytest

from backend.app import cli
from backend.app.features.config.settings import Settings


def test_eval_command_offline_writes_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGSMITH_TRACING_V2", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    evals = tmp_path / "evals"
    (evals / "recordings").mkdir(parents=True)
    (evals / "golden").mkdir()
    source = Path(cli.__file__).parent / "features" / "evals" / "golden"
    (evals / "golden" / "only-tasks.yaml").write_text(
        (source / "only-tasks.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    reply = {
        "date": "2026-12-14",
        "items": [
            {
                "text": "Draft the project outline",
                "label": "observed",
                "sources": [{"kind": "task", "id": "t-2"}],
                "priority": 1,
            }
        ],
    }
    (evals / "recordings" / "only-tasks.json").write_text(json.dumps([json.dumps(reply)]))
    monkeypatch.setattr(cli, "EVALS_DIR", evals)
    report = tmp_path / "report.json"

    assert cli.main(["eval", "--offline", "--report", str(report)]) == 0

    data = json.loads(report.read_text())
    assert data["mode"] == "offline"
    assert data["gate_active"] is False
    assert data["passed"] is False
    assert data["cases"][0]["status"] == "scored"
    assert "Draft the project" not in report.read_text()
    assert "mode: offline" in capsys.readouterr().out


def test_record_without_live_is_refused() -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["eval", "--record"])
    assert info.value.code == 2


def test_live_with_judge_in_chain_exits_before_any_llm_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        llm_openrouter_models=["openai/gpt-oss-120b:free"],
        llm_judge_model="openai/gpt-oss-120b",
    )
    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)

    def no_client(*args: object, **kwargs: object) -> None:
        raise AssertionError("an LLM client was built")

    monkeypatch.setattr("backend.app.features.llm.client.client_from_settings", no_client)
    monkeypatch.setattr("backend.app.features.evals.judge.client_from_settings", no_client)
    report = tmp_path / "report.json"
    assert cli.main(["eval", "--live", "--report", str(report)]) != 0
    assert not report.exists()


def test_live_without_api_key_is_refused_with_fixed_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(_env_file=None, openrouter_api_key=None)  # type: ignore[call-arg]
    monkeypatch.setattr(cli, "load_settings", lambda **_: settings)
    assert cli.main(["eval", "--live", "--report", str(tmp_path / "r.json")]) == 1
    assert "eval refused: OPENROUTER_API_KEY is not set" in capsys.readouterr().err


def test_unexpected_value_error_propagates_and_cli_prints_nothing_of_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(_directory: Path) -> list[object]:
        raise ValueError("secret task text")

    monkeypatch.setattr("backend.app.features.evals.cases.load_cases", boom)
    with pytest.raises(ValueError):
        cli.main(["eval", "--offline", "--report", str(tmp_path / "r.json")])
    captured = capsys.readouterr()
    assert "secret task text" not in captured.err
    assert "secret task text" not in captured.out
