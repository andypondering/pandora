"""Pandora's activity log: what the agent and Pandora did, in <log.dir>/<key>/activity.log.

Lines are `YYYY-MM-DD HH:MM:SS source: message`, in UTC like the firewall's log, with
control characters escaped: they carry the agent's text. firewall.log beside it holds the
output of each firewall Pandora removed. Both rotate as Docker's `local` log driver, sized
by the config's [log]; `pandora logs` shows them merged, as `docker compose logs` shows
services.
"""

import fcntl
import heapq
import os
import re
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TextIO

from pandora import config
from pandora.project import Project

LOG = "activity.log"
FIREWALL_LOG = "firewall.log"  # saved before Pandora removes a firewall
LOCK = ".activity.lock"  # held while appending or rotating either log
# control characters, and every other separator str.splitlines() breaks a line at
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_NAMED = {"\n": r"\n", "\r": r"\r", "\t": r"\t"}
_STAMP = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")  # both logs' lines start so
# as compose's `service |`
PREFIX = {
    "firewall": "firewall | ",
    "pandora": "pandora  | ",
}


def write(project: Project, source: str, message: str) -> None:
    """Append source's message to project's log."""
    _append_by_config(project, line(source, message, time.gmtime()), LOG)


def save_firewall(project: Project, output: str) -> None:
    """Append a firewall's output (its `docker logs`) to project's firewall.log,
    escaped."""
    text = "".join(ln + "\n" for ln in output_lines(output))
    _append_by_config(project, text, FIREWALL_LOG)


def _append_by_config(project: Project, text: str, name: str) -> None:
    cfg = config.load(project.config_root, os.environ)
    d = cfg.log_dir_for(project.key)
    append(d, text, max_size=cfg.log_size(), max_file=cfg.log_files(), name=name)


def log_dir(project: Project) -> Path:
    """The dir of project's log, by its config's log.dir."""
    return config.load(project.config_root, os.environ).log_dir_for(project.key)


def line(source: str, message: str, when: time.struct_time) -> str:
    """One log line; control characters escaped, so the agent's text can't forge a line or
    drive the terminal that shows it."""
    text = escape(f"{source}: {message}")
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', when)} {text}\n"


def output_lines(output: str) -> list[str]:
    """A container's output as escaped lines, split at "\\n" only. Escaped because the
    firewall's relay logs the agent's TLS server name, which must not forge a line or drive
    the terminal."""
    if not output:
        return []
    return [escape(ln) for ln in output.removesuffix("\n").split("\n")]


def escape(text: str) -> str:
    """text with control characters and line separators written as escapes."""
    return _CONTROL.sub(_escape, text)


def _escape(m: re.Match[str]) -> str:
    c = ord(m[0])
    return _NAMED.get(m[0], f"\\x{c:02x}" if c < 0x100 else f"\\u{c:04x}")


def append(
    log_dir: Path, entry: str, *, max_size: int | None, max_file: int, name: str = LOG
) -> None:
    """Append entry's lines to the log name in log_dir, rotating first whenever the next
    line would pass max_size."""
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)  # mkdir's mode skips an existing dir; it holds the agent's activity
    path = log_dir / name
    with _open_private(log_dir / LOCK) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        size = path.stat().st_size if path.exists() else 0
        f = _open_private(path)
        try:
            for ln in entry.splitlines():
                ln += "\n"
                n = len(ln.encode())
                if max_size is not None and size and size + n > max_size:
                    f.close()
                    _rotate(path, max_file)
                    f, size = _open_private(path), 0
                f.write(ln)
                size += n
        finally:
            f.close()


def _open_private(path: Path) -> TextIO:
    """path opened to append, created 0600, an existing file made so."""
    f = open(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a")
    os.fchmod(f.fileno(), 0o600)
    return f


def _rotate(path: Path, max_file: int) -> None:
    """Shift <log>.N-1 -> .N ... <log> -> .1, keeping max_file files in all."""
    if max_file == 1:
        path.write_text("")
        return
    for n in range(max_file - 1, 1, -1):
        older = _rotated(path, n - 1)
        if older.exists():
            older.replace(_rotated(path, n))
    path.replace(_rotated(path, 1))


def _rotated(path: Path, n: int) -> Path:
    return path.with_name(f"{path.name}.{n}")


def read(log_dir: Path, name: str = LOG) -> list[str]:
    """Every line of the log name in log_dir, oldest first, the rotated files' included."""
    files = [log_dir / name]
    files += sorted(
        (p for p in log_dir.glob(f"{name}.*") if p.suffix[1:].isdigit()),
        key=lambda p: int(p.suffix[1:]),
    )
    return [
        ln for p in reversed(files) if p.exists() for ln in p.read_text().splitlines()
    ]


def last(lines: list[str], n: int | None) -> list[str]:
    """The last n lines; all of them for None."""
    return lines if n is None else lines[max(len(lines) - n, 0) :]


def merged(firewall: Iterable[str], pandora: Iterable[str]) -> list[str]:
    """Both logs prefixed, in time order. A line without a leading time (HAProxy's) keeps
    its place after the line before it; on equal times the firewall's come first."""
    both = heapq.merge(_timed("firewall", firewall), _timed("pandora", pandora),
                       key=lambda t: t[0])  # fmt: skip
    return [entry for _, entry in both]


def _timed(source: str, lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    stamp = ""
    for ln in lines:
        if m := _STAMP.match(ln):
            stamp = m[0]
        yield stamp, PREFIX[source] + ln


class Tail:
    """New lines of a log that rotates, as `tail -F`: from its end at creation; read_new
    returns them.

    WARN: a file rotated twice between two reads loses its lines (20m files: never)."""

    def __init__(self, path: Path):
        self.path = path
        self.file = self._open()
        if self.file is not None:
            self.file.seek(0, os.SEEK_END)

    def _open(self) -> TextIO | None:
        try:
            return self.path.open()
        except FileNotFoundError:
            return None

    def read_new(self) -> list[str]:
        """The lines written since the last call, those of a file since rotated away first."""
        lines = self.file.read().splitlines() if self.file is not None else []
        if self._replaced():
            if self.file is not None:
                self.file.close()
            self.file = self._open()
            lines += self.file.read().splitlines() if self.file is not None else []
        return lines

    def _replaced(self) -> bool:
        try:
            now = self.path.stat()
        except FileNotFoundError:
            return False
        if self.file is None:
            return True
        then = os.fstat(self.file.fileno())
        return (now.st_ino, now.st_dev) != (then.st_ino, then.st_dev)
