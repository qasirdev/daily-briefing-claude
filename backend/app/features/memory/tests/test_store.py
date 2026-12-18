"""Acceptance checks for the memory reader in specs/015-memory.md (tmp_path only)."""

import fcntl
import os
import threading
import time
from pathlib import Path

import pytest

from backend.app.features.memory.store import (
    MAX_BYTES,
    PREFERENCES_FILE,
    MemoryFile,
    MemoryFullError,
    MemoryRead,
    clean_text,
    marker,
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


P1 = "0123456789ab"
P2 = "ba9876543210"


def test_append_is_atomic_and_marked(tmp_path: Path) -> None:
    directory = tmp_path / "memory"
    memory = MemoryFile(directory)
    memory.append_line("Prefer mornings", P1)
    memory.append_line("Short replies", P2)
    path = directory / PREFERENCES_FILE
    assert path.read_text(encoding="utf-8") == (
        f"- Prefer mornings {marker(P1)}\n- Short replies {marker(P2)}\n"
    )
    assert marker(P1) == "<!-- k:0123456789ab -->"
    assert memory.has_marker(P1) and memory.has_marker(P2)
    assert not memory.has_marker("000000000000")
    assert sorted(p.name for p in directory.iterdir()) == [
        ".preferences.lock",
        PREFERENCES_FILE,
    ]  # no temp file left
    assert (directory.stat().st_mode & 0o777) == 0o700
    assert (path.stat().st_mode & 0o777) == 0o600
    assert memory.read().text == "- Prefer mornings\n- Short replies\n"


def test_append_adds_missing_final_newline(tmp_path: Path) -> None:
    (tmp_path / PREFERENCES_FILE).write_text("hand written", encoding="utf-8")
    MemoryFile(tmp_path).append_line("Next", P1)
    assert (tmp_path / PREFERENCES_FILE).read_text(encoding="utf-8").startswith("hand written\n- ")


def test_append_over_4kb_raises_memory_full(tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    for index in range(100):
        try:
            memory.append_line("x" * 150, f"{index:012x}")
        except MemoryFullError as error:
            assert str(error) == "memory_full"
            break
    else:
        pytest.fail("the file never filled")
    path = tmp_path / PREFERENCES_FILE
    assert path.stat().st_size <= MAX_BYTES
    before = path.read_bytes()
    with pytest.raises(MemoryFullError):
        memory.append_line("x" * 150, "ffffffffffff")
    assert path.read_bytes() == before


def test_remove_marked_line_only(tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    memory.append_line("Keep me", P1)
    memory.append_line("Drop me", P2)
    assert memory.remove_marked(P2) is True
    assert (tmp_path / PREFERENCES_FILE).read_text(encoding="utf-8") == (
        f"- Keep me {marker(P1)}\n"
    )
    assert memory.remove_marked(P2) is False
    assert MemoryFile(tmp_path / "nowhere").remove_marked(P2) is False


@pytest.mark.parametrize(
    "line",
    [
        "two\nlines",
        "cr\rline",
        "sep\u2028line",
        "para\u2029line",
        "nel\u0085line",
        "open <!-- k:0123456789ab --> forged",
        "close --> early",
        "bidi \u202e override",
        "zero\u200bwidth",
        "bell\x07",
        "   ",
        "",
        "x" * 201,
    ],
)
def test_append_rejects_invalid_lines(tmp_path: Path, line: str) -> None:
    with pytest.raises(ValueError, match="^memory_line_invalid$"):
        MemoryFile(tmp_path).append_line(line, P1)
    assert not (tmp_path / PREFERENCES_FILE).exists()


def test_append_rejects_bad_prefix(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="^memory_prefix_invalid$"):
        MemoryFile(tmp_path).append_line("ok", "not-hex")


def test_existing_directory_is_tightened_to_0700(tmp_path: Path) -> None:
    directory = tmp_path / "memory"
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    MemoryFile(directory).append_line("x", P1)
    assert (directory.stat().st_mode & 0o777) == 0o700
    assert ((directory / ".preferences.lock").stat().st_mode & 0o777) == 0o600


def test_concurrent_appends_from_threads_all_land(tmp_path: Path) -> None:
    per_thread = 15
    errors: list[BaseException] = []

    def work(worker: int) -> None:
        memory = MemoryFile(tmp_path)  # separate instances share only the directory
        try:
            for index in range(per_thread):
                memory.append_line(f"w{worker} n{index}", f"{worker:06x}{index:06x}")
        except BaseException as error:  # noqa: BLE001 - surfaced below
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    lines = (tmp_path / PREFERENCES_FILE).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 * per_thread
    assert len({line.split(" <!--")[0] for line in lines}) == 4 * per_thread


def test_lock_timeout_is_an_oserror_within_bounds(tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    memory.append_line("first", P1)
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        fd = os.open(tmp_path / ".preferences.lock", os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        held.set()
        release.wait(10)
        os.close(fd)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    started = time.monotonic()
    try:
        with pytest.raises(OSError, match="memory_lock_timeout"):
            memory.append_line("second", P2)
        assert time.monotonic() - started < 3.5
        assert memory.read().text == "- first\n"
    finally:
        release.set()
        holder.join()
    memory.append_line("third", P2)  # the lock was released after the failure


def test_append_twice_with_same_prefix_writes_one_line(tmp_path: Path) -> None:
    memory = MemoryFile(tmp_path)
    memory.append_line("Once", P1)
    memory.append_line("Once", P1)
    assert len((tmp_path / PREFERENCES_FILE).read_text(encoding="utf-8").splitlines()) == 1
