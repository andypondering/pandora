"""Docker's own commands aimed at the project's containers: exec, cp, top, ps; and `pandora
logs`: the firewall's log (saved and live) and the activity log.

The user's words go to docker untouched, but for the container Pandora fills in (for exec
the CLI also serves origin, and adds an agent's flags).
"""

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from pandora import Error, activity, clone, docker
from pandora.project import Project

POLL = 0.5  # seconds between checks for new activity lines, when following
# `docker exec`'s options that take a value as the next word
_EXEC_VALUED = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir",
                "--detach-keys"}  # fmt: skip


def split_exec(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """(docker exec options, command) of `pandora exec`'s words."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _EXEC_VALUED else 1
    return list(args[:i]), list(args[i:])


def exec_argv(project: Project, args: Sequence[str], *, tty: bool) -> list[str]:
    """`docker exec` in the agent container as agent, in the clone; the user's options come
    after Pandora's, so docker keeps theirs."""
    options, command = split_exec(args)
    return [*exec_prefix(project, tty=tty), *options, project.container, *command]


def exec_prefix(project: Project, *, tty: bool) -> list[str]:
    """`docker exec` with Pandora's options, before the user's."""
    return [
        "docker", "exec", "-i", *(["-t"] if tty else []),
        "-u", docker.USER, "-w", clone.workspace(project),
    ]  # fmt: skip


def cp_argv(project: Project, args: Sequence[str]) -> list[str]:
    """`docker cp` with `:PATH` naming the agent container's PATH, a relative one in the clone;
    a copy in keeps the source's owner (-a), which is agent's in the `-uid` image."""
    copy_in = bool(args) and args[-1].startswith(":")
    named = [_in_container(project, a[1:]) if a.startswith(":") else a for a in args]
    return ["docker", "cp", *(["-a"] if copy_in else []), *named]


def _in_container(project: Project, path: str) -> str:
    # docker reads a relative container path from `/`; Pandora's is from the clone, as exec's
    if not path.startswith("/"):
        path = f"{clone.workspace(project)}/{path}"
    return f"{project.container}:{path}"


def top_argv(project: Project, args: Iterable[str]) -> list[str]:
    """`docker top` of the agent container, with the user's args."""
    return ["docker", "top", project.container, *args]


def ps_argv(project: Project, args: Iterable[str]) -> list[str]:
    """`docker ps` of the project's containers (by label), with the user's args."""
    label = f"label={docker.PROJECT_LABEL}={project.main_worktree}"
    return ["docker", "ps", "--filter", label, *args]


def show(
    project: Project,
    log_dir: Path,
    *,
    source: str | None,
    follow: bool,
    lines: int | None,
) -> None:
    """`pandora logs`: source's log (firewall, pandora) from log_dir, or both merged by
    time; the last lines only for lines; follow then prints new lines as they come, the
    firewall's while it runs."""
    fw, ours = source in (None, "firewall"), source in (None, "pandora")
    data = docker.inspect_container(project.firewall) if fw else None
    theirs = firewall_lines(project, log_dir, data is not None) if fw else []
    mine = activity.read(log_dir) if ours else []
    shown = activity.merged(theirs, mine) if fw and ours else theirs + mine
    # XXX: lines written since the reads above are skipped
    tail = activity.Tail(log_dir / activity.LOG) if ours else None
    out = sys.stdout
    for ln in activity.last(shown, lines):
        out.write(ln + "\n")
    out.flush()
    running = data is not None and data["State"]["Running"]
    if not follow or not (running or tail):
        return
    lock = threading.Lock()

    def emit(name: str, ln: str) -> None:
        with lock:
            out.write((activity.PREFIX[name] if fw and ours else "") + ln + "\n")
            out.flush()

    proc = _follow_firewall(project, emit) if running else None
    try:
        while True:
            for ln in tail.read_new() if tail else []:
                emit("pandora", ln)
            if proc is not None and proc.poll() is not None:
                raise Error("the firewall's log ended: the firewall stopped")
            time.sleep(POLL)
    finally:
        if proc is not None:
            proc.kill()


def firewall_lines(project: Project, log_dir: Path, exists: bool) -> list[str]:
    """The firewall's log: what was saved of removed firewalls, then the current one's."""
    saved = activity.read(log_dir, activity.FIREWALL_LOG)
    live = activity.output_lines(docker.output(project.firewall)) if exists else []
    return saved + live


def _follow_firewall(
    project: Project, emit: Callable[[str, str], None]
) -> subprocess.Popen[bytes]:
    """`docker logs -f` of the firewall from now, each line to emit in a thread."""
    argv = ["docker", "logs", "-f", "--tail", "0", project.firewall]
    # bytes: text mode would split lines at a "\r" too
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def pump() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            ln = raw.decode(errors="replace").removesuffix("\n")
            emit("firewall", activity.escape(ln))

    threading.Thread(target=pump, daemon=True).start()
    return proc
