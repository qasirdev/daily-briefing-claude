"""The user's preferences file (spec 015): reads for the briefing, appends and removes for
approved `remember` proposals. Nothing here logs, or raises text from, a line (rule 2)."""

import contextlib
import fcntl
import os
import re
import tempfile
import threading
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_BYTES = 4096
LINE_MAX = 200  # the schema limit for a `remember` line
PREFERENCES_FILE = "preferences.md"
LOCK_FILE = ".preferences.lock"
LOCK_TIMEOUT_S = 2.0
LOCK_POLL_S = 0.05
MARKER_PREFIX_LEN = 12
# Apply only to the 23-character tail of a line (see `strip_marker`): the leading `\s*` is
# quadratic on a long run of blanks. `<!-- k:` + 12 hex digits + ` -->` is 23 characters.
MARKER_RE = re.compile(r"\s*<!-- k:[0-9a-f]{12} -->$")
_MARKER_LEN = len("<!-- k:") + 12 + len(" -->")

_FORBIDDEN_IN_LINE = ("\n", "\r", "\u2028", "\u2029", "\u0085", "<!--", "-->")
_PREFIX_RE = re.compile(r"[0-9a-f]{12}")
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

MemoryStatus = Literal["ok", "absent", "unavailable"]


@dataclass(frozen=True)
class MemoryRead:
    text: str
    status: MemoryStatus
    truncated: bool = False


class MemoryFullError(Exception):
    """The write would take the file past MAX_BYTES. The message is a fixed code."""


def marker(prefix: str) -> str:
    return f"<!-- k:{prefix} -->"


def _check_prefix(prefix: str) -> None:
    if _PREFIX_RE.fullmatch(prefix) is None:
        raise ValueError("memory_prefix_invalid")


def _check_line(line: str) -> None:
    """Re-validate a line at the write path (the proposal schema already did)."""
    invalid = (
        not line.strip()
        or len(line) > LINE_MAX
        or any(bad in line for bad in _FORBIDDEN_IN_LINE)
        or any(unicodedata.category(c) in {"Cc", "Cf"} for c in line)
    )
    if invalid:
        raise ValueError("memory_line_invalid")


def _keep(char: str) -> bool:
    # Cc and Cf (bidi overrides, zero-width characters) go, like proposal args (spec 014).
    return char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf"}


def strip_marker(line: str) -> str:
    """Remove a trailing `<!-- k:<12 hex> -->` marker (and the blanks before it) from a line."""
    tail = line.rstrip()
    if len(tail) >= _MARKER_LEN and MARKER_RE.search(tail[-_MARKER_LEN:]):
        return tail[:-_MARKER_LEN].rstrip()
    return line


def clean_text(text: str) -> str:
    """Drop control and format characters (not newline or tab), then the end-of-line markers."""
    kept = "".join(c for c in text if _keep(c))
    return "\n".join(strip_marker(line) for line in kept.split("\n"))


def _cut_at_line(data: bytes) -> bytes:
    """`data` is MAX_BYTES + 1 bytes: keep whole lines within the first MAX_BYTES."""
    if data[MAX_BYTES] == 0x0A:
        return data[:MAX_BYTES]
    # A newline byte never sits inside a UTF-8 character, so the cut is safe.
    return data[: max(data.rfind(b"\n", 0, MAX_BYTES), 0)]


class MemoryFile:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / PREFERENCES_FILE
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(str(directory.absolute()), threading.Lock())

    def _read_bytes(self) -> bytes:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return b""

    @staticmethod
    def _has(data: bytes, prefix: str) -> bool:
        tag = marker(prefix).encode()
        return any(row.rstrip().endswith(tag) for row in data.split(b"\n"))

    def has_marker(self, prefix: str) -> bool:
        _check_prefix(prefix)
        return self._has(self._read_bytes(), prefix)

    def _prepare_directory(self) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)  # also tightens a directory that already existed

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Serialise read-modify-replace: a thread lock, and a `flock` on a lock file so a
        second process (another worker, the CLI) can never lose an update."""
        if not self._lock.acquire(timeout=LOCK_TIMEOUT_S):
            raise OSError("memory_lock_timeout")
        try:
            self._prepare_directory()
            fd = os.open(self.directory / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                deadline = time.monotonic() + LOCK_TIMEOUT_S
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise OSError("memory_lock_timeout") from None
                        time.sleep(LOCK_POLL_S)
                yield
            finally:
                os.close(fd)  # closing releases the flock
        finally:
            self._lock.release()

    def _replace(self, data: bytes) -> None:
        """Temp file in the same directory, fsync, then an atomic replace (mode 0o600)."""
        self._prepare_directory()
        fd, temp = tempfile.mkstemp(dir=self.directory, prefix=".preferences-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
            dir_fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)  # the rename itself survives a power loss
            finally:
                os.close(dir_fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise

    def append_line(self, line: str, prefix: str) -> None:
        """Add `- <line> <marker>` atomically. ValueError (code only) for a bad line or prefix;
        MemoryFullError when the file would pass MAX_BYTES; OSError for I/O."""
        _check_prefix(prefix)
        _check_line(line)
        entry = f"- {line} {marker(prefix)}\n".encode()
        with self._exclusive():
            data = self._read_bytes()
            if self._has(data, prefix):
                return  # already written (a second executor, or a retry): never twice
            if data and not data.endswith(b"\n"):
                data += b"\n"
            if len(data) + len(entry) > MAX_BYTES:
                raise MemoryFullError("memory_full")
            self._replace(data + entry)

    def remove_marked(self, prefix: str) -> bool:
        """Drop the line(s) carrying the marker; False when none did."""
        _check_prefix(prefix)
        if not self.directory.is_dir():
            return False
        with self._exclusive():
            data = self._read_bytes()
            rows = data.splitlines(keepends=True)
            tag = marker(prefix).encode()
            kept = [row for row in rows if not row.rstrip().endswith(tag)]
            if len(kept) == len(rows):
                return False
            self._replace(b"".join(kept))
            return True

    def read(self) -> MemoryRead:
        try:
            with self.path.open("rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return MemoryRead("", "absent")
        except OSError:
            return MemoryRead("", "unavailable")
        truncated = len(data) > MAX_BYTES
        if truncated:
            data = _cut_at_line(data)
        try:
            text = clean_text(data.decode("utf-8"))
        except UnicodeDecodeError:
            return MemoryRead("", "unavailable")
        return MemoryRead(text if text.strip() else "", "ok", truncated)
