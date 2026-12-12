"""Pandora's activity log: what the agent and Pandora did, in <state dir>/activity.log.

Lines are `YYYY-MM-DD HH:MM:SS source: message`, in UTC like the firewall's log. Rotated as
Docker's `local` log driver, sized by the machine config's [log].
"""

import fcntl
import os
import re
import time
from pathlib import Path

from pandora import config
from pandora.project import Project

LOG = "activity.log"
LOCK = ".activity.lock"  # held while appending or rotating: sessions, helpers, commands
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_NAMED = {"\n": r"\n", "\r": r"\r", "\t": r"\t"}


def write(project: Project, source: str, message: str) -> None:
    """Append source's message to project's log."""
    env = os.environ
    machine = config.config_dir(env) / "config.toml"
    cfg = config.load_file(machine, "machine", env, project.main_worktree)
    max_size = config.size_bytes(cfg.log_max_size)
    entry = line(source, message, time.gmtime())
    append(project.state_dir, entry, max_size=max_size, max_file=cfg.log_max_file)


def line(source: str, message: str, when: time.struct_time) -> str:
    """One log line; control characters escaped, so the agent's text can't forge a line or
    drive the terminal that shows it."""
    text = _CONTROL.sub(_escape, f"{source}: {message}")
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', when)} {text}\n"


def _escape(m: re.Match[str]) -> str:
    return _NAMED.get(m[0], f"\\x{ord(m[0]):02x}")


def append(state_dir: Path, entry: str, *, max_size: int | None, max_file: int) -> None:
    """Append entry to the log in state_dir, rotating first when it would pass max_size."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / LOG
    with (state_dir / LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        size = path.stat().st_size if path.exists() else 0
        if max_size is not None and size and size + len(entry.encode()) > max_size:
            _rotate(path, max_file)
        with path.open("a") as f:
            f.write(entry)


def _rotate(path: Path, max_file: int) -> None:
    """activity.log.N-1 -> .N ... activity.log -> .1, keeping max_file files in all."""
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


def read(state_dir: Path) -> list[str]:
    """Every line of the log in state_dir, oldest first, the rotated files' included."""
    files = [state_dir / LOG]
    files += sorted(
        (p for p in state_dir.glob(f"{LOG}.*") if p.suffix[1:].isdigit()),
        key=lambda p: int(p.suffix[1:]),
    )
    return [ln for p in reversed(files) if p.exists() for ln in p.read_text().splitlines()]
