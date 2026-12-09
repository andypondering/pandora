"""Docker's own commands aimed at the project's containers: exec, cp, top, ps, and the
firewall's blocked-packet log. The user's words go to docker untouched, but for the
container Pandora fills in."""

from collections.abc import Iterable, Sequence

from pandora import docker, firewall
from pandora.containers import USER
from pandora.project import Project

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


def blocked_argv(project: Project, *, follow: bool, lines: int | None) -> list[str]:
    """The firewall's blocked-packet log: all of it, or its last lines; follow waits for more."""
    tail = ["-n", "+1" if lines is None else str(lines), *(["-f"] if follow else [])]
    return ["docker", "exec", project.firewall, "tail", *tail, firewall.BLOCKED_LOG]
