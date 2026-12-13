"""Task 15: the launchd templates render to valid plists with the intended schedule."""

import plistlib
from pathlib import Path
from typing import Any

LAUNCHD = Path(__file__).parents[3] / "deploy" / "launchd"
VALUES = {
    "__REPO__": "/Users/me/daily-briefing-claude",
    "__UV__": "/opt/homebrew/bin/uv",
    "__LOGDIR__": "/Users/me/Library/Logs/daily-briefing",
    "__HOUR__": "9",
    "__MINUTE__": "0",
}


def _render(name: str) -> dict[str, Any]:
    text = (LAUNCHD / name).read_text(encoding="utf-8")
    for key, value in VALUES.items():
        text = text.replace(key, value)
    assert "__" not in text
    data: dict[str, Any] = plistlib.loads(text.encode("utf-8"))
    return data


def test_run_job_weekdays_at_nine() -> None:
    job = _render("daily-briefing.run.plist.template")
    assert job["Label"] == "dev.daily-briefing.run"
    intervals = job["StartCalendarInterval"]
    assert {i["Weekday"] for i in intervals} == {1, 2, 3, 4, 5}
    assert len(intervals) == 5
    assert all(i["Hour"] == 9 and i["Minute"] == 0 for i in intervals)


def test_run_job_command() -> None:
    job = _render("daily-briefing.run.plist.template")
    assert job["ProgramArguments"] == [
        "/opt/homebrew/bin/uv",
        "run",
        "--directory",
        "/Users/me/daily-briefing-claude",
        "python",
        "-m",
        "backend.app.cli",
        "run",
    ]
    assert job["WorkingDirectory"] == "/Users/me/daily-briefing-claude"
    assert job["StandardOutPath"].startswith("/Users/me/Library/Logs/daily-briefing/")
    assert job["StandardErrorPath"].startswith("/Users/me/Library/Logs/daily-briefing/")


def test_serve_job_keepalive() -> None:
    job = _render("daily-briefing.serve.plist.template")
    assert job["Label"] == "dev.daily-briefing.serve"
    assert job["RunAtLoad"] is True
    assert job["KeepAlive"] is True
    assert job["ProgramArguments"][-1] == "serve"
    assert job["WorkingDirectory"] == "/Users/me/daily-briefing-claude"
