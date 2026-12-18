"""Docker's own commands aimed at the project's containers: exec, cp, top, ps; and `pandora
logs`: the firewall's log (saved and live) and the activity log.

The user's words go to docker untouched, but for the container Pandora fills in (for exec
the CLI also serves origin, and adds an agent's flags).
"""

import subprocess
import sys
import threading
import time
from collections import Counter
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
    """`docker ps` of the project instance's containers (by label), with the user's args."""
    label = f"label={docker.PROJECT_LABEL}={project.main_worktree}"
    if project.instance is not None:
        inst = f"label={docker.INSTANCE_LABEL}={project.instance}"
        return ["docker", "ps", "--filter", label, "--filter", inst, *args]
    return [
        "docker", "ps", "--filter", label,
        "--filter", f"name=^/{project.container}$",
        "--filter", f"name=^/{project.firewall}$",
        *args,
    ]  # fmt: skip


def show(
    project: Project,
    log_dir: Path,
    *,
    source: str | None,
    follow: bool,
    lines: int | None,
    since: float | None = None,
    until: float | None = None,
    no_log_prefix: bool = False,
    blocked: bool = False,
    summary: bool = False,
    fmt: str = "text",
) -> None:
    """`pandora logs`: source's log (firewall, pandora) from log_dir, or both merged by
    time; supports time windows (`since`/`until`), `blocked` filtering, `--summary`,
    `--format json`, `--no-log-prefix`, `-n`/`lines`, and gap-free `-f`/`follow`."""
    fw, ours = source in (None, "firewall"), source in (None, "pandora")
    data = docker.inspect_container(project.firewall) if fw else None
    running = data is not None and data["State"]["Running"]
    follow_since = int(time.time()) - 1 if (fw and running and follow) else None
    live = (
        activity.output_lines(docker.output(project.firewall))
        if (fw and data is not None)
        else []
    )
    theirs_raw = (activity.read(log_dir, activity.FIREWALL_LOG) + live) if fw else []
    theirs = (
        activity.filter_lines(
            theirs_raw, source="firewall", since=since, until=until, blocked_only=blocked
        )
        if fw
        else []
    )
    if ours:
        mine_raw, tail = (
            activity.read_with_tail(log_dir) if follow else (activity.read(log_dir), None)
        )
        mine = activity.filter_lines(
            mine_raw, source="pandora", since=since, until=until, blocked_only=blocked
        )
    else:
        mine, tail = [], None

    if fw and ours:
        entries = activity.merged_entries(theirs, mine)
    else:
        only = "firewall" if fw else "pandora"
        entries = [(only, ln) for ln in (theirs + mine)]
    entries = activity.last(entries, lines)

    out = sys.stdout
    if summary:
        fw_s = [ln for src, ln in entries if src == "firewall"]
        pa_s = [ln for src, ln in entries if src == "pandora"]
        out.write(activity.summarize(fw_s, pa_s))
        out.flush()
        return

    def render(name: str, ln: str) -> str:
        if fmt == "json":
            return activity.format_json(name, ln)
        prefix = activity.PREFIX[name] if (fw and ours and not no_log_prefix) else ""
        return prefix + ln

    for src, ln in entries:
        out.write(render(src, ln) + "\n")
    out.flush()

    if not follow or not (running or tail):
        return
    if until is not None and time.time() > until:
        return

    overlap, max_live_ts = _overlap_window(live, follow_since)
    lock = threading.Lock()
    stop_until = threading.Event()
    last_stamp = {"firewall": None, "pandora": None}  # type: dict[str, float | None]

    def emit(name: str, ln: str) -> None:
        stamp = activity.line_timestamp(ln)
        if stamp is not None:
            last_stamp[name] = stamp
        else:
            stamp = last_stamp[name]
        if name == "firewall" and overlap:
            if stamp is not None and max_live_ts is not None and stamp > max_live_ts:
                overlap.clear()
            elif overlap[ln] > 0:
                overlap[ln] -= 1
                return
        if until is not None and stamp is not None and stamp > until:
            stop_until.set()
            return
        if since is not None and (stamp is None or stamp < since):
            return
        if blocked and not activity.is_blocked(name, ln):
            return
        with lock:
            out.write(render(name, ln) + "\n")
            out.flush()

    proc_and_thread = (
        _follow_firewall(project, emit, since=follow_since) if running else None
    )
    proc = proc_and_thread[0] if proc_and_thread else None
    pump_thread = proc_and_thread[1] if proc_and_thread else None
    try:
        while True:
            for ln in tail.read_new() if tail else []:
                emit("pandora", ln)
            if stop_until.is_set() or (until is not None and time.time() > until):
                return
            if proc is not None and proc.poll() is not None:
                assert pump_thread is not None
                pump_thread.join(timeout=0.5)
                if stop_until.is_set() or (until is not None and time.time() > until):
                    return
                raise Error("the firewall's log ended: the firewall stopped")
            stop_until.wait(POLL)
    finally:
        if proc is not None:
            proc.kill()


def _overlap_window(
    live: list[str], follow_since: int | None
) -> tuple[Counter[str], float | None]:
    """Lines in the live firewall snapshot at or after `follow_since`, plus the snapshot's
    max timestamp, so `docker logs -f --since` boundary duplicates are dropped cleanly."""
    if follow_since is None or not live:
        return Counter(), None
    overlap: Counter[str] = Counter()
    last_ts: float | None = None
    max_ts: float | None = None
    for ln in live:
        ts = activity.line_timestamp(ln)
        if ts is not None:
            last_ts = ts
            max_ts = ts if max_ts is None or ts > max_ts else max_ts
        else:
            ts = last_ts
        if ts is None or ts >= follow_since:
            overlap[ln] += 1
    return overlap, max_ts


def firewall_lines(project: Project, log_dir: Path, exists: bool) -> list[str]:
    """The firewall's log: what was saved of removed firewalls, then the current one's."""
    saved = activity.read(log_dir, activity.FIREWALL_LOG)
    live = activity.output_lines(docker.output(project.firewall)) if exists else []
    return saved + live


def _follow_firewall(
    project: Project, emit: Callable[[str, str], None], *, since: int | None = None
) -> tuple[subprocess.Popen[bytes], threading.Thread]:
    """`docker logs -f` of the firewall from `since` (or tail 0), each line to emit in a
    thread."""
    window = ["--since", str(since)] if since is not None else ["--tail", "0"]
    argv = ["docker", "logs", "-f", *window, project.firewall]
    # bytes: text mode would split lines at a "\r" too
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def pump() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            ln = raw.decode(errors="replace").removesuffix("\n")
            emit("firewall", activity.escape(ln))

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    return proc, thread
