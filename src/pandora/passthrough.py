"""Docker's own commands aimed at the project's containers: exec, cp, top, ps, and the
firewall's log. The user's words go to docker untouched, but for the
container Pandora fills in. Also `pandora logs`: the firewall's log and the activity log."""

import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from pandora import Error, activity, docker, firewall
from pandora.containers import USER
from pandora.project import Project

POLL = 0.5  # seconds between checks for new activity lines, when following
# `docker exec`'s options that take a value as the next word
_EXEC_VALUED = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir",
                "--detach-keys"}  # fmt: skip


def exec_argv(project: Project, args: Sequence[str], *, tty: bool) -> list[str]:
    """`docker exec` in the agent container as agent, in the clone; the user's options come
    after Pandora's, so docker keeps theirs."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _EXEC_VALUED else 1
    return [
        "docker", "exec", "-i", *(["-t"] if tty else []),
        "-u", USER, "-w", project.workspace,
        *args[:i], project.container, *args[i:],
    ]  # fmt: skip


def cp_argv(project: Project, args: Sequence[str]) -> list[str]:
    """`docker cp` with `:PATH` naming the agent container's PATH; a copy in keeps the
    source's owner (-a), which is agent's in the `-uid` image."""
    copy_in = bool(args) and args[-1].startswith(":")
    named = [f"{project.container}{a}" if a.startswith(":") else a for a in args]
    return ["docker", "cp", *(["-a"] if copy_in else []), *named]


def top_argv(project: Project, args: Iterable[str]) -> list[str]:
    return ["docker", "top", project.container, *args]


def ps_argv(project: Project, args: Iterable[str]) -> list[str]:
    label = f"label={docker.PROJECT_LABEL}={project.main_worktree}"
    return ["docker", "ps", "--filter", label, *args]


def logs_argv(project: Project, *, follow: bool, lines: int | None) -> list[str]:
    """The firewall's log: all of it, or its last lines; follow waits for more."""
    tail = ["-n", "+1" if lines is None else str(lines), *(["-f"] if follow else [])]
    return ["docker", "exec", project.firewall, "tail", *tail, firewall.BLOCKED_LOG]


def show(
    project: Project, log_dir: Path, *, firewall: bool, follow: bool, lines: int | None
) -> None:
    """`pandora logs`: the activity log in log_dir, merged with the running firewall's when firewall;
    the last lines only for lines; follow then prints new lines as they come."""
    ours = activity.read(log_dir)
    if firewall:
        theirs = docker.run(logs_argv(project, follow=False, lines=None))
        shown = activity.merged(theirs.splitlines(), ours)
    else:
        shown = ours
    # XXX: lines written since read() are skipped
    tail = activity.Tail(log_dir / activity.LOG)
    out = sys.stdout
    for ln in activity.last(shown, lines):
        out.write(ln + "\n")
    out.flush()
    if not follow:
        return
    lock = threading.Lock()
    ours_prefix = activity.PREFIX["pandora"] if firewall else ""

    def emit(prefix: str, ln: str) -> None:
        with lock:
            out.write(prefix + ln + "\n")
            out.flush()

    proc = _follow_firewall(project, emit) if firewall else None
    try:
        while True:
            for ln in tail.read_new():
                emit(ours_prefix, ln)
            if proc is not None and proc.poll() is not None:
                raise Error("the firewall's log ended: the firewall stopped")
            time.sleep(POLL)
    finally:
        if proc is not None:
            proc.kill()


def _follow_firewall(
    project: Project, emit: Callable[[str, str], None]
) -> subprocess.Popen[str]:
    """`tail -f` of the firewall's log from now, each line to emit in a thread."""
    argv = logs_argv(project, follow=True, lines=0)
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)

    def pump() -> None:
        assert proc.stdout is not None
        for ln in proc.stdout:
            emit(activity.PREFIX["firewall"], ln.rstrip("\n"))

    threading.Thread(target=pump, daemon=True).start()
    return proc
