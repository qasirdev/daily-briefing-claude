"""Acceptance checks for the memory reader in specs/015-memory.md (tmp_path only)."""

import time
from pathlib import Path

from backend.app.features.memory.store import (
    MAX_BYTES,
    PREFERENCES_FILE,
    MemoryFile,
    MemoryRead,
    clean_text,
    strip_marker,
)


def _write(directory: Path, data: bytes | str) -> MemoryFile:
    path = directory / PREFERENCES_FILE
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return MemoryFile(directory)


def test_absent_file_is_absent_not_degraded(tmp_path: Path) -> None:
    assert MemoryFile(tmp_path).read() == MemoryRead("", "absent")
    assert MemoryFile(tmp_path / "missing-dir").read() == MemoryRead("", "absent")


def test_read_returns_text_ok(tmp_path: Path) -> None:
    assert _write(tmp_path, "Keep it short.\n- mornings first\n").read() == MemoryRead(
        "Keep it short.\n- mornings first\n", "ok"
    )


def test_read_strips_control_chars_and_markers(tmp_path: Path) -> None:
    first = "Line one \x00\x1b[31m<!-- k:0123456789ab -->\r\n"
    rest = "keep\ttab\nplain <!-- k:zzzzzzzzzzzz -->\n"
    raw = first + rest
    result = _write(tmp_path, raw).read()
    assert result.status == "ok"
    assert result.text == "Line one [31m\nkeep\ttab\nplain <!-- k:zzzzzzzzzzzz -->\n"
    assert not result.truncated


def test_blank_file_reads_as_empty_ok(tmp_path: Path) -> None:
    assert _write(tmp_path, " \n\n").read() == MemoryRead("", "ok")


def test_oversized_file_cut_at_line_within_4kb(tmp_path: Path) -> None:
    line = "x" * 99 + "\n"  # 100 bytes
    result = _write(tmp_path, line * 50).read()  # 5000 bytes
    assert result.status == "ok"
    assert result.truncated
    assert result.text == (line * 40).rstrip("\n")  # 41 lines would be 4100 bytes


def test_line_ending_exactly_at_cap_is_kept(tmp_path: Path) -> None:
    body = "a" * (MAX_BYTES - 1) + "\nnext line"
    result = _write(tmp_path, body).read()
    assert result.truncated
    assert result.text == "a" * (MAX_BYTES - 1)


def test_file_at_cap_is_not_truncated(tmp_path: Path) -> None:
    result = _write(tmp_path, "a" * MAX_BYTES).read()
    assert not result.truncated
    assert len(result.text) == MAX_BYTES


def test_oversized_without_newline_reads_empty(tmp_path: Path) -> None:
    result = _write(tmp_path, "é" * MAX_BYTES).read()  # multi-byte, no newline
    assert result == MemoryRead("", "ok", True)


def test_cut_never_splits_a_character(tmp_path: Path) -> None:
    result = _write(tmp_path, ("é" * 49 + "\n") * 60).read()
    assert result.truncated and result.status == "ok"
    assert len(result.text.encode()) <= MAX_BYTES


def test_unreadable_file_is_unavailable(tmp_path: Path) -> None:
    (tmp_path / PREFERENCES_FILE).mkdir()  # reading a directory raises OSError
    assert MemoryFile(tmp_path).read() == MemoryRead("", "unavailable")


def test_non_utf8_file_is_unavailable(tmp_path: Path) -> None:
    assert _write(tmp_path, b"ok line\n\xff\xfe broken\n").read() == MemoryRead("", "unavailable")


def test_marker_stripping_is_linear_time(tmp_path: Path) -> None:
    bodies = [
        " " * 100_000,
        "x" + " " * 100_000 + "y",
        " " * 100_000 + "<!-- k:0123456789ab -->",
        ("\t " * 50_000),
    ]
    for body in bodies:
        started = time.perf_counter()
        strip_marker(body)
        clean_text(body)
        _write(tmp_path, body).read()
        assert time.perf_counter() - started < 1.0, body[:10]


def test_cut_exactly_at_cap_with_more_after(tmp_path: Path) -> None:
    result = _write(tmp_path, "a" * MAX_BYTES + "\nmore").read()
    assert result == MemoryRead("a" * MAX_BYTES, "ok", True)


def test_trailing_blanks_after_marker_are_stripped(tmp_path: Path) -> None:
    assert _write(tmp_path, "text <!-- k:0123456789ab -->  ").read() == MemoryRead("text", "ok")
    assert strip_marker("x  <!-- k:0123456789ab -->") == "x"
    assert strip_marker("x <!-- k:0123456789AB -->") == "x <!-- k:0123456789AB -->"


def test_format_chars_stripped_like_control_chars(tmp_path: Path) -> None:
    result = _write(tmp_path, "pay\u202e evil\u200b ok\n").read()
    assert result == MemoryRead("pay evil ok\n", "ok")
