"""Command-line interface: argument parsing and dispatch to subcommands.

Errors print as `pandora: <message>` and exit 1 (agent and pass-through commands: 125,
as docker); progress goes to stderr, so stdout stays for a command's output.
"""

import argparse
import json
import os
import shlex
import sys
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TextIO

from pandora import (
    Error,
    __version__,
    activity,
    agents,
    clone,
    config,
    containers,
    docker,
    firewall,
    forward,
    images,
    move,
    passthrough,
    project,
    session,
)  # fmt: skip
from pandora.agents import Agent

LOGS_HELP = (
    "Pandora's activity log and the firewall's (allowed and blocked network activity)"
)
FW_LOGS_HELP = (
    "the firewall's log: allowed and blocked lookups, packets and connections, reloads"
)
FORCE = ("-f", "--force", "-y", "--yes")  # --yes, -y: compose's name for it
# WARN: no global -f: `logs -f` follows, and compose's global -f names its file
GLOBAL_FORCE = ("--force", "-y", "--yes")
# The agent and pass-through commands' code for Pandora's own error, as docker's: then
# their command's codes (1 above all) keep their meaning.
OWN_FAILURE = 125


def build_parser() -> argparse.ArgumentParser:
    """The `pandora` parser: each command sets `run`, called with the parsed args; each
    known agent is a command too, unless a command has its name."""
    parser = argparse.ArgumentParser(
        prog="pandora",
        description="Run coding agents YOLO in a firewalled container.",
    )
    parser.add_argument("--version", action="version", version=f"pandora {__version__}")
    parser.add_argument(
        "-W", "--worktree", action="store_true",
        help="use this worktree's .pandora/ instead of the main worktree's",
    )  # fmt: skip
    # not --name: names one container in docker (`exec --name` would read as docker's);
    # not -p: docker's publish
    parser.add_argument(
        "--instance", metavar="NAME", default=None,
        help="target named instance (env: PANDORA_INSTANCE; config: instance)",
    )  # fmt: skip
    parser.add_argument(
        *GLOBAL_FORCE, action="store_true",
        help="go on when the containers run another worktree's config (AGENT, "
        "firewall reload); up, down, move, repair: as their --force",
    )  # fmt: skip
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser(
        "init", help="write the project's and Pandora's config files when missing"
    ).set_defaults(run=_init)

    up = sub.add_parser(
        "up", help="build, create, start or recreate the containers; seed the clone"
    )
    up.add_argument(
        "--recreate", "--force-recreate", action="store_true",
        help="recreate both containers",
    )  # fmt: skip
    up.add_argument(
        *FORCE, action="store_true", default=argparse.SUPPRESS,
        help="recreate changed containers without asking",
    )  # fmt: skip
    up.add_argument(
        "-d", "--detach", action="store_true",
        help="no effect, as compose habit: the containers always run detached",
    )  # fmt: skip
    up.set_defaults(run=_up)

    down = sub.add_parser("down", help="remove the containers (with -v, the volumes)")
    down.add_argument(
        "-v", "--volumes", action="store_true",
        help="also remove the clone's and the agents' volumes",
    )  # fmt: skip
    down.add_argument(
        *FORCE, action="store_true", default=argparse.SUPPRESS,
        help="with -v, remove the volumes without asking",
    )  # fmt: skip
    down.set_defaults(run=_down)

    mv = sub.add_parser(
        "move", aliases=["mv"],
        help="move or rename the repo, as git worktree move, and its Pandora project",
    )  # fmt: skip
    mv.add_argument("new", metavar="NEW", help="the repo's new path; must not exist")
    mv.add_argument(
        "--force", action="store_true", default=argparse.SUPPRESS,
        help="remove the containers first (the volumes are kept)",
    )  # fmt: skip
    mv.set_defaults(run=_move)

    repair = sub.add_parser(
        "repair",
        help="after the repo moved, carry its Pandora project here; move the clone to "
        "the config's dest",
    )  # fmt: skip
    repair.add_argument(
        "old", nargs="?", metavar="OLD",
        help="the repo's path before it moved (default: from its `pandora` remote)",
    )  # fmt: skip
    repair.add_argument(
        "--force", action="store_true", default=argparse.SUPPRESS,
        help="remove the containers first (the volumes are kept)",
    )  # fmt: skip
    repair.set_defaults(run=_repair)

    start = sub.add_parser("start", help="start the containers as they are")
    start.set_defaults(run=_start)

    stop = sub.add_parser("stop", help="stop the containers, keeping them")
    stop.set_defaults(run=_stop)

    restart = sub.add_parser(
        "restart", help="stop, then start the containers (config changes need up)"
    )
    restart.set_defaults(run=_restart)

    build = sub.add_parser("build", help="build the project image")
    build.add_argument(
        "--no-cache", action="store_true",
        help="rebuild every layer (how a new agent version arrives)",
    )  # fmt: skip
    build.set_defaults(run=_build)

    config_cmd = sub.add_parser("config", help="print the effective config")
    config_cmd.add_argument(
        "--format", choices=("text", "toml", "json"), default="text",
        help="output format (text names each setting's file; toml is the keys as a "
             "config file spells them; json is for scripts)",
    )  # fmt: skip
    config_cmd.add_argument(
        "--defaults", action="store_true",
        help="print Pandora's default for every key instead; reads no config file",
    )  # fmt: skip
    config_cmd.set_defaults(run=_config)

    ls = sub.add_parser("ls", help="list running projects (with -a, all of them)")
    ls.add_argument(
        "-a", "--all", action="store_true",
        help="also stopped projects, and those with only volumes left",
    )  # fmt: skip
    ls.add_argument(
        "-q", "--quiet", action="store_true", help="only the projects' directories"
    )
    ls.add_argument(
        "--format", choices=("table", "json"), default="table", help="output format"
    )
    ls.set_defaults(run=_ls)

    fw = sub.add_parser("firewall", aliases=["fw"], help="the firewall's commands")
    fw.set_defaults(run=lambda args: fw.print_help())
    fw_sub = fw.add_subparsers(dest="fw_command", metavar="COMMAND")
    fw_sub.add_parser(
        "reload",
        help="apply the allowlist, denylist, check_hostnames and private_dns; the "
        "agent keeps running",
    ).set_defaults(run=_fw_reload)
    # `fw logs` is `logs firewall`; `logs` alone shows both, as `docker compose logs`
    logs = _logs_parser(sub, LOGS_HELP)
    logs.add_argument(
        "source", nargs="?", choices=("firewall", "pandora"),
        help="only this log; default both, each line prefixed with its source",
    )  # fmt: skip
    _logs_parser(fw_sub, FW_LOGS_HELP).set_defaults(source="firewall")

    for name, text, run in (
        ("exec", "docker exec in the agent container; serves origin, adds an agent's "
         "flags", _exec),
        ("cp", "docker cp, with :PATH in the agent container", _cp),
        ("top", "docker top of the agent container", _top),
        ("ps", "docker ps of the project's containers", _ps),
    ):
        _passthrough(sub, name, text).set_defaults(run=run)

    for name in agents.names():
        if name in sub.choices:
            continue  # commands win; `pandora exec NAME` still runs the agent
        agent = _passthrough(sub, name, f"run {name} in the agent container")
        agent.set_defaults(run=_agent, agent=name)
    return parser


def _logs_parser(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]", text: str
) -> argparse.ArgumentParser:
    logs = sub.add_parser("logs", help=text)
    logs.add_argument("-f", "--follow", action="store_true", help="wait for more")
    logs.add_argument(
        "-n", "--tail", type=_tail, metavar="N",
        help='only the last N lines ("all": every line)',
    )  # fmt: skip
    logs.add_argument(
        "--since", metavar="TIME",
        help="entries since TIME (duration like 30m, timestamp, or epoch)",
    )  # fmt: skip
    logs.add_argument(
        "--until", metavar="TIME",
        help="entries up to TIME (duration like 30m, timestamp, or epoch)",
    )  # fmt: skip
    logs.add_argument(
        "--no-log-prefix", action="store_true",
        help="omit the `firewall | ` and `pandora  | ` prefixes",
    )  # fmt: skip
    logs.add_argument(
        "--blocked", action="store_true",
        help="only blocked or denied traffic, warnings, and failures",
    )  # fmt: skip
    logs.add_argument(
        "--summary", action="store_true",
        help="summarize targets, git transfers, sessions, and errors",
    )  # fmt: skip
    logs.add_argument(
        "--format", choices=("text", "json"), default="text",
        help="output format (text or JSON lines)",
    )  # fmt: skip
    logs.set_defaults(run=_logs)
    return logs


def _passthrough(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]", name: str, text: str
) -> argparse.ArgumentParser:
    """A command whose every following word is passed on, -h and -- included."""
    # prefix_chars no option can start with: argparse sees no options
    parser = sub.add_parser(name, help=text, add_help=False, prefix_chars="\0")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    parser.set_defaults(failure=OWN_FAILURE)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse argv (default: sys.argv[1:]) and run the command; return the exit code."""
    args = None
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if args.command is None:
            parser.print_help()
            return 0
        return args.run(args) or 0
    except Error as e:
        print(f"pandora: {e}", file=sys.stderr)
        return getattr(args, "failure", 1)
    except KeyboardInterrupt:
        return 130  # the shell's code for SIGINT, without a traceback


def asker(*, force: bool, stdin: TextIO, stderr: TextIO) -> Callable[[str], bool]:
    """ask(question) -> bool: yes on force, else [y/N] on a terminal; without one, refuses
    naming --force."""

    def ask(question: str) -> bool:
        if force:
            return True
        text = question.rstrip("\n")
        if not stdin.isatty():
            raise Error(
                f"{text}\nno terminal to answer on: rerun with --force to answer yes"
            )
        # a listed question gets the prompt below it
        sep = "\n" if "\n" in text else " "
        stderr.write(f"{text}{sep}[y/N] ")
        stderr.flush()
        return stdin.readline().strip().lower() in ("y", "yes")

    return ask


def _say(message: str) -> None:
    """Tell the user message, on stderr: stdout is for a command's output."""
    print(message, file=sys.stderr)


def _logged_say(p: project.Project, source: str) -> Callable[[str], None]:
    """_say that also writes each message to p's activity log, as source's."""

    def say(message: str) -> None:
        _say(message)
        activity.write(p, source, message)

    return say


def _ask(args: argparse.Namespace) -> Callable[[str], bool]:
    return asker(force=args.force, stdin=sys.stdin, stderr=sys.stderr)


def _requested_instance(args: argparse.Namespace) -> str | None:
    if args.instance is not None:
        return project.validate_instance(args.instance)
    if env_inst := os.environ.get("PANDORA_INSTANCE"):
        return project.validate_instance(env_inst)
    return None


def _locate(args: argparse.Namespace) -> project.Project:
    instance = _requested_instance(args)
    if instance is not None:
        p = project.locate(Path.cwd(), worktree=args.worktree, instance=instance)
        clone.check_owner(p)
        return p
    p = project.locate(Path.cwd(), worktree=args.worktree)
    cfg_inst = config.load(p.config_root, os.environ).instance
    if cfg_inst is not None:
        p = project.locate(Path.cwd(), worktree=args.worktree, instance=cfg_inst)
    clone.check_owner(p)
    return p


def _init(args: argparse.Namespace) -> None:
    init_files(project.locate(Path.cwd(), worktree=args.worktree).config_root, os.environ, _say)


_INIT_HINTS = {"Dockerfile": " (uncomment an agent's line, then pandora up)"}


def init_files(root: Path, env: Mapping[str, str], say: Callable[[str], None]) -> None:
    """Write each missing config file; says what it wrote and skipped."""
    user = config.config_dir(env) / "config.toml"
    if not user.exists():
        _write(user, config.user_template(env))
        say(f"wrote your Pandora user config {user}")
    pandora = root / ".pandora"
    for name, text in (
        ("Dockerfile", images.project_dockerfile(images.DEFAULT_TAG, ())),
        ("config.toml", config.project_template()),
        (".gitignore", f"{config.LOCAL_FILE.name}\n"),
    ):
        path = pandora / name
        if path.exists():
            say(f"skipped {path} (exists)")
            continue
        _write(path, text)
        say(f"wrote {path}{_INIT_HINTS.get(name, '')}")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@contextmanager
def _log_errors(p: project.Project, source: str) -> Generator[None]:
    try:
        yield
    except Error as e:
        with suppress(Error, OSError):
            activity.write_event(p, source, "failed", error=str(e))
        raise


def _up(args: argparse.Namespace) -> None:
    p = _locate(args)
    with _log_errors(p, "up"):
        cfg = config.load(p.config_root, os.environ, instance=p.instance)
        say = _logged_say(p, "up")
        containers.up(p, cfg, recreate=args.recreate, ask=_ask(args), say=say)


def _down(args: argparse.Namespace) -> None:
    p = _locate(args)
    with _log_errors(p, "down"):
        containers.down(p, volumes=args.volumes, ask=_ask(args), say=_logged_say(p, "down"))


def _ordered_instances(instances: Iterable[str | None]) -> list[str | None]:
    return sorted(set(instances), key=lambda n: (n is not None, n or ""))


def _instance_project(
    base: project.Project, worktree: bool, inst: str | None
) -> project.Project:
    if inst is None:
        return base
    return project.locate(Path.cwd(), worktree=worktree, instance=inst)


def _move(args: argparse.Namespace) -> None:
    if args.instance is not None:
        raise Error("move relocates every instance of the repo; run it without --instance")
    base = project.locate(Path.cwd(), worktree=args.worktree)
    new_path = Path(os.path.abspath(args.new))
    pairs = [
        (
            base if inst is None else move.project_at(base.main_worktree, inst),
            move.project_at(new_path, inst),
        )
        for inst in move.instances_of(base.main_worktree)
    ]
    for old_i, new_i in pairs:
        clone.check_owner(old_i)
        with _log_errors(old_i, "move"):
            move.check(old_i, new_i, force=args.force)
    with _log_errors(pairs[0][0], "move"):
        move.move_repo(base.main_worktree, new_path)
    try:
        for old_i, new_i in pairs:
            cfg = config.load(new_i.config_root, os.environ, instance=new_i.instance)
            _relocate_loaded(old_i, new_i, cfg, "move")
    except Error as e:
        raise Error(
            f"{e}\nthe repo is at {new_path}: `pandora repair` there finishes"
        ) from e


def _repair(args: argparse.Namespace) -> None:
    if args.instance is not None:
        p = _locate(args)
        if args.old:
            old = move.project_at(Path(os.path.abspath(args.old)), p.instance)
        else:
            old = clone.moved_from(p) or p
        _relocate(old, p, "repair", force=args.force)
        return

    base = project.locate(Path.cwd(), worktree=args.worktree)
    if args.old:
        old_path = Path(os.path.abspath(args.old))
        names = _ordered_instances(
            [*move.instances_of(old_path), *move.instances_of(base.main_worktree)]
        )
        pairs = [
            (move.project_at(old_path, inst), _instance_project(base, args.worktree, inst))
            for inst in names
        ]
    else:
        moved = clone.moved_instances(base.main_worktree)
        if moved:
            by_inst: dict[str | None, project.Project] = {m.instance: m for m in moved}
            old_paths = {m.main_worktree for m in moved}
            if len(old_paths) == 1:
                only_old = next(iter(old_paths))
                for inst in move.instances_of(only_old):
                    by_inst.setdefault(inst, move.project_at(only_old, inst))
            names = _ordered_instances(by_inst)
            pairs = [
                (by_inst[inst], _instance_project(base, args.worktree, inst))
                for inst in names
            ]
        else:
            pairs = [
                (p, p)
                for inst in move.instances_of(base.main_worktree)
                for p in (_instance_project(base, args.worktree, inst),)
            ]

    pending: list[tuple[project.Project, project.Project, config.Config]] = []
    for old_i, new_i in pairs:
        clone.check_owner(new_i)
        cfg = config.load(new_i.config_root, os.environ, instance=new_i.instance)
        if move.pending(old_i, new_i, cfg):
            pending.append((old_i, new_i, cfg))
    if not pending:
        _say("nothing to repair")
        return
    for old_i, new_i, _ in pending:
        with _log_errors(new_i, "repair"):
            move.check(old_i, new_i, force=args.force)
    for old_i, new_i, cfg in pending:
        _relocate_loaded(old_i, new_i, cfg, "repair")


def _relocate(
    old: project.Project, new: project.Project, source: str, *, force: bool
) -> None:
    with _log_errors(new, source):
        cfg = config.load(new.config_root, os.environ, instance=new.instance)
        if not move.pending(old, new, cfg):
            _say(f"nothing to {source}")
            return
        move.check(old, new, force=force)
        _relocate_loaded(old, new, cfg, source)


def _relocate_loaded(
    old: project.Project, new: project.Project, cfg: config.Config, source: str
) -> None:
    with _log_errors(new, source):
        said: list[str] = []

        def say(message: str) -> None:
            _say(message)
            said.append(message)

        try:
            move.relocate(old, new, cfg, say=say)
        finally:
            for message in said:  # now: the log dir moved with the state dir
                with suppress(Error, OSError):
                    activity.write(new, source, message)


def _start(args: argparse.Namespace) -> None:
    p = _locate(args)
    with _log_errors(p, "start"):
        cfg = config.load(p.config_root, os.environ, instance=p.instance)
        containers.start(p, say=_logged_say(p, "start"), post_start=cfg.post_start)


def _stop(args: argparse.Namespace) -> None:
    p = _locate(args)
    with _log_errors(p, "stop"):
        containers.stop(p, say=_logged_say(p, "stop"))


def _restart(args: argparse.Namespace) -> None:
    _stop(args)
    _start(args)


def _agent(args: argparse.Namespace) -> int:
    """`pandora AGENT ARGS`: `pandora exec AGENT ARGS` after starting what's missing;
    ARGS reach the agent untouched."""
    p = _locate(args)
    with _log_errors(p, args.agent):
        cfg = config.load(p.config_root, os.environ, instance=p.instance)
        # a question, not a notice: nothing may print before the fullscreen agent
        if not containers.check_worktree(p, args.agent, _ask(args), _say):
            return OWN_FAILURE
        containers.ensure_running(p, cfg, say=_logged_say(p, args.agent))
        containers.check_installed(p, args.agent)
        agent = agents.load(args.agent)
        argv = containers.agent_exec_argv(
            p, agent, args.args, cfg.agent_settings(agent.name), tty=sys.stdin.isatty()
        )
    return _session(p, cfg, agent.name, argv)


def _exec(args: argparse.Namespace) -> int:
    """docker exec, overloaded: Pandora serves origin while it runs, and an installed
    agent's command gets its flags and config args, as `pandora AGENT`."""
    p = _locate(args)
    cfg = config.load(p.config_root, os.environ, instance=p.instance)
    options, command = passthrough.split_exec(args.args)
    agent = _installed_agent(p, command[0]) if command else None
    if agent is None:
        argv = passthrough.exec_argv(p, args.args, tty=sys.stdin.isatty())
        return _session(p, cfg, "exec", argv, cmd=shlex.join(args.args))
    argv = containers.agent_exec_argv(
        p, agent, command[1:], cfg.agent_settings(agent.name), tty=sys.stdin.isatty(),
        options=options,
    )  # fmt: skip
    return _session(p, cfg, agent.name, argv)


def _installed_agent(p: project.Project, command: str) -> Agent | None:
    """The installed agent whose command is command, if any."""
    matches = [a for a in map(agents.load, agents.names()) if a.command == command]
    if not matches:
        return None
    try:
        installed = containers.installed_names(p)
    except Error:
        return None  # not running: docker's own error says so, as for any exec
    return next((a for a in matches if a.name in installed), None)


def _session(
    p: project.Project,
    cfg: config.Config,
    source: str,
    argv: list[str],
    *,
    cmd: str | None = None,
) -> int:
    """Run argv as a child while serving its origin, logged as source; its exit code."""
    # a child, not exec: Pandora serves origin while it runs
    activity.write_event(p, source, "session_started", cmd=cmd)
    try:
        with session.serving(
            p,
            request_timeout=cfg.request_timeout(),
            max_connections=cfg.max_connections(),
            push_fetch_timeout=cfg.push_fetch_timeout(),
            stop_grace_period=cfg.stop_grace_period(),
            say=_say,
        ):
            with forward.forwarding(
                p.firewall,
                cfg.ports,
                log=lambda message: activity.write(p, "forward", message),
                max_connections=cfg.max_connections(),
                stop_grace_period=cfg.stop_grace_period(),
            ):
                code = docker.run_child(argv)
    except Error as e:
        activity.write_event(p, source, "session_failed", error=str(e))
        raise
    activity.write_event(p, source, "session_ended", exit=code)
    return code


def _cp(args: argparse.Namespace) -> int:
    p = _locate(args)
    joined = shlex.join(args.args)
    activity.write_event(p, "cp", "started", args=joined)
    try:
        code = docker.run_child(passthrough.cp_argv(p, args.args))
    except Error as e:
        activity.write_event(p, "cp", "failed", args=joined, error=str(e))
        raise
    activity.write_event(p, "cp", "ended", args=joined, exit=code)
    return code


def _top(args: argparse.Namespace) -> None:
    docker.replace(passthrough.top_argv(_locate(args), args.args))


def _ps(args: argparse.Namespace) -> None:
    docker.replace(passthrough.ps_argv(_locate(args), args.args))


def _ls(args: argparse.Namespace) -> None:
    rows = containers.list_projects(all=args.all)
    print(ls_text(rows, quiet=args.quiet, fmt=args.format), end="")


def ls_text(rows: list[containers.Listed], *, quiet: bool, fmt: str) -> str:
    """`ls` output: compose's table or a one-line json array; quiet: directories only."""
    if quiet:
        return "".join(f"{r.directory}\n" for r in rows)
    if fmt == "json":
        items = [
            {
                "Name": r.name,
                "Instance": r.instance,
                "Status": r.status,
                "Directory": r.directory,
                "Worktree": r.worktree,
            }
            for r in rows
        ]
        return json.dumps(items, separators=(",", ":"), ensure_ascii=False) + "\n"
    return _table([
        ("NAME", "INSTANCE", "STATUS", "DIRECTORY"),
        *((r.name, r.instance or "-", r.status, _directory(r)) for r in rows),
    ])


def _directory(r: containers.Listed) -> str:
    return f"{r.directory} (config from {r.worktree})" if r.worktree else r.directory


def _table(lines: list[tuple[str, ...]]) -> str:
    """Columns as compose's tabwriter: at least 20 wide, 3 spaces past the widest cell."""
    widths = [max(20, max(len(c) for c in col) + 3) for col in zip(*lines, strict=True)]
    return "".join(
        "".join(c.ljust(w) for c, w in zip(line[:-1], widths, strict=False))
        + line[-1]
        + "\n"
        for line in lines
    )


def _fw_reload(args: argparse.Namespace) -> int | None:
    p = _locate(args)
    with _log_errors(p, "fw reload"):
        cfg = config.load(p.config_root, os.environ, instance=p.instance)
        if not containers.check_worktree(p, "fw reload", _ask(args), _say):
            return 1
        containers.reload_firewall(p, cfg, say=_logged_say(p, "fw reload"))
    return None


def _tail(value: str) -> int | None:
    """--tail's N, as docker's: a count, or "all" (None)."""
    if value == "all":
        return None
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'{value!r} is not a number or "all"') from None


def _logs(args: argparse.Namespace) -> None:
    if args.follow and args.summary:
        raise Error("cannot combine --follow with --summary")
    if args.summary and args.format == "json":
        raise Error("cannot combine --summary with --format json")
    now = time.time()
    since = activity.parse_time_spec(args.since, now=now) if args.since else None
    until = activity.parse_time_spec(args.until, now=now) if args.until else None
    if since is not None and until is not None and since > until:
        raise Error("--since must not be after --until")
    p = _locate(args)
    log_dir = config.load(p.config_root, os.environ, instance=p.instance).log_dir_for(p.key)
    if args.source != "pandora" and not _running(p.firewall):
        _say("the firewall is not running: its log so far is shown")
    passthrough.show(
        p,
        log_dir,
        source=args.source,
        follow=args.follow,
        lines=args.tail,
        since=since,
        until=until,
        no_log_prefix=args.no_log_prefix,
        blocked=args.blocked,
        summary=args.summary,
        fmt=args.format,
    )


def _running(container: str) -> bool:
    data = docker.inspect_container(container)
    return data is not None and data["State"]["Running"]


def _build(args: argparse.Namespace) -> None:
    p = _locate(args)
    _note_worktree(p)
    activity.write_event(p, "build", "started", no_cache="true" if args.no_cache else None)
    try:
        cfg = config.load(p.config_root, os.environ, instance=p.instance)
        build = cfg.images_build is True
        images.ensure_base(p, build=build, dockerfile=cfg.images_dockerfile)
        image = images.build_project(
            p, no_cache=args.no_cache, dockerfile=cfg.images_dockerfile
        )
    except Error as e:
        activity.write_event(p, "build", "failed", error=str(e))
        raise
    activity.write_event(p, "build", "built", image=image)


def _config(args: argparse.Namespace) -> None:
    if args.defaults:
        print(config_defaults(args.format))
        return
    p = _locate(args)
    layers = config.load_layers(p.config_root, os.environ, instance=p.instance)
    cfg = config.merge(c for _, _, c in layers)
    _note_worktree(p)
    image = images.run_image(p)
    built = docker.inspect_image(image) is not None
    installed = images.installed_agents(image) if built else None
    agents_in = installed or ()
    config_allowlist = cfg.allowlist_for(a.name for a in agents_in)
    allowlist = firewall.compose(config_allowlist, agents_in, cfg.denylist, cfg.private_dns)
    repos = project.resolve_repos(p, cfg.repos, cfg.dest)
    if args.format == "json":
        out = config_json(p, layers, cfg, installed, allowlist, repos)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    if args.format == "toml":
        print(config_toml(p, cfg, installed))
        return
    print(config_text(p, layers, cfg, installed, allowlist, repos))


def _note_worktree(p: project.Project) -> None:
    if note := containers.worktree_note(p):
        _say(note)


Layers = Sequence[tuple[str, Path, config.Config]]


def config_text(
    p: project.Project,
    layers: Layers,
    cfg: config.Config,
    installed: tuple[Agent, ...] | None,
    allowlist: Iterable[str],
    repos: Iterable[project.Repo],
) -> str:
    """The effective config (cfg, the layers merged), for `pandora config`, each setting
    with the file it came from; installed is None before a build."""
    names = [a.name for a in installed] if installed is not None else agents.names()
    lines = [
        f"project: {p.main_worktree}",
        *([f"instance: {p.instance}"] if p.instance is not None else []),
        f"config from: {p.config_root}",
        f"agent container: {p.container}",
        f"firewall container: {p.firewall}",
        f"image: {p.image}",
        *_listed(f"clones (volume {p.volume})", _clone_lines(repos, cfg, layers)),
        "installed agents: "
        + (" ".join(names) if installed is not None
           else "unknown (the project image is not built)"),
        *(line for n in names for line in _agent_lines(n, cfg, layers)),
        "firewall.check_hostnames: " + str(cfg.check_hostnames is not False).lower()
        + _set_in(layers, lambda c: c.check_hostnames),
        "nested_containers: " + str(cfg.nested_containers is True).lower()
        + _set_in(layers, lambda c: c.nested_containers),
        "images.build: " + str(cfg.images_build is True).lower()
        + _set_in(layers, lambda c: c.images_build),
        f"images.dockerfile: {cfg.images_dockerfile or p.config_root / '.pandora' / 'Dockerfile'}"
        + _set_in(layers, lambda c: c.images_dockerfile),
        _git_line("name", cfg.git_name, layers),
        _git_line("email", cfg.git_email, layers),
        f"log.max_size: {cfg.log_max_size or config.LOG_MAX_SIZE}"
        + (", unlimited" if cfg.log_size() is None else "")
        + _set_in(layers, lambda c: c.log_max_size),
        f"log.max_file: {cfg.log_files()}{_set_in(layers, lambda c: c.log_max_file)}",
        f"log dir: {cfg.log_dir_for(p.key)}{_set_in(layers, lambda c: c.log_dir)}",
        f"session.request_timeout: {cfg.request_timeout()}"
        + _set_in(layers, lambda c: c.session_request_timeout),
        f"session.max_connections: {cfg.max_connections()}"
        + _set_in(layers, lambda c: c.session_max_connections),
        f"session.git_push_fetch_timeout: {cfg.push_fetch_timeout()}"
        + _set_in(layers, lambda c: c.session_push_fetch_timeout),
        f"session.stop_grace_period: {cfg.stop_grace_period()}"
        + _set_in(layers, lambda c: c.session_stop_grace_period),
        *_listed("allowlist (base, agents', config's)",
                 (e + _from(layers, e, lambda c: c.allowlist_for(names))
                  for e in allowlist if not e.startswith(firewall.MARKS))),
        *_listed("denylist (taken out of the allowlist)",
                 (e + _from(layers, e, lambda c: c.denylist) for e in cfg.denylist)),
        *_listed("private_dns (may answer with private addresses)",
                 (e + _from(layers, e, lambda c: c.private_dns) for e in cfg.private_dns)),
        *_listed("mounts (config's, installed agents')",
                 (m + _from(layers, m, lambda c: c.mounts_for(names))
                  for m in cfg.mounts_for(names))),
        *_listed("symlinks (config's, installed agents')",
                 (f"{lk[1]} -> {lk[0]}"
                  + _from(layers, lk, lambda c: c.symlinks_for(names))
                  for lk in cfg.symlinks_for(names))),
        *_listed("env", (e + _from(layers, e, lambda c: c.env) for e in cfg.env)),
        *_listed("env_file", (f"{f}" + _from(layers, f, lambda c: c.env_file)
                              for f in cfg.env_file)),
        *_listed("post_start (after each start Pandora makes)",
                 (line + _from(layers, line, lambda c: c.post_start)
                  for line in cfg.post_start)),
        *_listed("ports (host -> the agent's port)",
                 (_port_text(pt) + _from(layers, pt, lambda c: c.ports)
                  for pt in cfg.ports)),
    ]  # fmt: skip
    return "\n".join(lines)


def config_json(
    p: project.Project,
    layers: Layers,
    cfg: config.Config,
    installed: tuple[Agent, ...] | None,
    allowlist: Iterable[str],
    repos: Iterable[project.Repo],
) -> dict:
    """The effective config for `pandora config --format json`: the project's facts, the
    files merged, and under "config" the merged keys as the TOML has them, defaults
    filled in; installed is None before a build."""
    # Plain values, not {"value","from"}: provenance is the text view's; besides the
    # keys, scripts get the files in merge order, container names, the composed allowlist.
    names = [a.name for a in installed] if installed is not None else agents.names()
    return {
        "project": str(p.main_worktree),
        "instance": p.instance,
        "config_root": str(p.config_root),
        "containers": {"agent": p.container, "firewall": p.firewall},
        "image": p.image,
        "volume": p.volume,
        "clones": [{"path": f"/workspaces/{r.dest}", "host": str(r.host)} for r in repos],
        "installed_agents": names if installed is not None else None,
        "allowlist": [e for e in allowlist if not e.startswith(firewall.MARKS)],
        "files": [
            {"layer": name, "path": str(path)}
            for name, path, _ in layers
            if " [" not in name
        ],
        "config": _config_keys(p, cfg, names),
    }


def config_toml(
    p: project.Project, cfg: config.Config, installed: tuple[Agent, ...] | None
) -> str:
    """The merged keys for `pandora config --format toml`, as a config file spells them,
    defaults filled in; a key still unset is a comment naming where its value comes from;
    installed is None before a build."""
    names = [a.name for a in installed] if installed is not None else agents.names()
    return "\n".join([_SCHEMA_LINE, *_toml_lines(_config_keys(p, cfg, names), names)])


def config_defaults(fmt: str) -> str:
    """Pandora's default for every key, every agent's table included, for `pandora config
    --defaults` in fmt (text, toml or json); a key with no fixed default is null in JSON,
    else words naming where its value comes from."""
    names = agents.names()
    keys = _config_keys(None, config.Config(), names)
    if fmt == "json":
        return json.dumps(keys, indent=2, ensure_ascii=False)
    adds = {n: _agent_adds(agents.load(n)) for n in names}
    if fmt == "toml":
        return "\n".join([
            _SCHEMA_LINE,
            "# Pandora's defaults. Keys and examples: docs/reference/config.md in Pandora's repo",
            "",
            *_toml_lines(keys, names, adds),
            "",
            f"# [instances.<name>]: {_INSTANCES}",
        ])  # fmt: skip
    top = {k: v for k, v in keys.items() if k not in names}
    lines = [f"{k}: {_readable(k, v)}" for k, v in _flat(top)]
    for n in names:
        lines += [f"{k}: {_readable(k, v)}" for k, v in _flat(keys[n], f"{n}.")]
        lines += [f"{n} {line}" for line in adds[n]]
    return "\n".join([*lines, f"instances.<name>: {_INSTANCES}"])


_SCHEMA_LINE = f"#:schema {config.SCHEMA_URL}"  # Taplo's and Tombi's directive

_INSTANCES = (
    "any key above except instance and instances; unset keys fall back to the values above"
)


def _agent_adds(agent: Agent) -> list[str]:
    """What the agent's definition adds beside its keys: domains, volumes, shared sign-in."""
    lines = [f"adds: domains {' '.join(agent.allowlist)}"] if agent.allowlist else []
    if agent.volumes:
        lines.append(f"adds: volumes at {' '.join(agent.volumes.values())}")
    if (spec := agent.auth) is None:
        return lines
    shared = 'adds with auth = "shared":'
    if spec.volume is not None:
        path = agent.volumes[spec.volume]
        return [*lines, f"{shared} its volume at {path}, shared across projects"]
    links = " ".join((*spec.files, *spec.dirs))
    return [*lines, f"{shared} links {links} to a sign-in store shared across projects"]


def _readable(name: str, value: object) -> str:
    if value is None:
        return _UNSET[name]
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        return ", ".join(map(str, value)) or "-"
    return str(value)


# What a key with no fixed default falls back to: config.md's Default column, in words.
# images.dockerfile is not `.pandora/Dockerfile`: pasted into the user or system file,
# a relative path resolves from that file's dir.
_UNSET = {
    "dest": "the repo's dir name",
    "instance": "none (default instance)",
    "images.dockerfile": ".pandora/Dockerfile in the main worktree",
    "git.name": "host git's user.name",
    "git.email": "host git's user.email",
    "log.dir": "Pandora's state dir",
}


# not tomli_w: no new dependency for this flat shape
def _toml_lines(
    keys: dict, names: Iterable[str], notes: Mapping[str, list[str]] | None = None
) -> list[str]:
    """keys as TOML: top-level keys dotted, then each agent's table (a table header
    captures every key below it), ending in its notes as comments."""
    names = list(names)
    top = {k: v for k, v in keys.items() if k not in names}
    lines = _dotted(top)
    for n in names:
        extra = [f"# {n} {line}" for line in (notes or {}).get(n, ())]
        lines += ["", f"[{n}]", *_dotted(keys[n]), *extra]
    return lines


def _dotted(keys: dict) -> list[str]:
    return [
        f"# {k}: {_UNSET[k]}" if v is None else f"{k} = {_toml_value(v)}"
        for k, v in _flat(keys)
    ]


def _flat(keys: dict, prefix: str = "") -> Iterable[tuple[str, object]]:
    """Each value in keys with its dotted name, nested tables flattened, in order."""
    for k, v in keys.items():
        if isinstance(v, dict):
            yield from _flat(v, f"{prefix}{k}.")
        else:
            yield prefix + k, v


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(e) for e in v) + "]"
    # JSON's string escapes are TOML's, but TOML also refuses a raw DEL
    return json.dumps(str(v), ensure_ascii=False).replace("\x7f", "\\u007f")


def _config_keys(
    p: project.Project | None, cfg: config.Config, names: Iterable[str]
) -> dict:
    """The keys as the files spell them, defaults filled in; without a project, a default
    that depends on the project or host is None."""
    dockerfile = cfg.images_dockerfile or (p and p.config_root / ".pandora" / "Dockerfile")
    log_dir = cfg.log_dir or (p and project.state_home())
    return {
        "firewall": {
            "allowlist": list(cfg.allowlist),
            "denylist": list(cfg.denylist),
            "check_hostnames": cfg.check_hostnames is not False,
            "private_dns": list(cfg.private_dns),
        },
        "mounts": list(cfg.mounts),
        "symlinks": [_link_entry(lk) for lk in cfg.symlinks],
        "repos": [_repo_entry(e) for e in cfg.repos],
        "dest": cfg.dest or (p and p.dest),
        "instance": cfg.instance,
        "env": list(cfg.env),
        "env_file": [str(f) for f in cfg.env_file],
        "nested_containers": cfg.nested_containers is True,
        "ports": [_port_entry(pt) for pt in cfg.ports],
        "post_start": list(cfg.post_start),
        "images": {
            "build": cfg.images_build is True,
            "dockerfile": dockerfile and str(dockerfile),
        },
        "git": {"name": cfg.git_name, "email": cfg.git_email},
        "log": {
            "dir": log_dir and str(log_dir),
            "max_size": cfg.log_max_size or config.LOG_MAX_SIZE,
            "max_file": cfg.log_files(),
        },
        "session": {
            "request_timeout": cfg.request_timeout(),
            "max_connections": cfg.max_connections(),
            "git_push_fetch_timeout": cfg.push_fetch_timeout(),
            "stop_grace_period": cfg.stop_grace_period(),
        },
        **{n: _agent_keys(cfg.agent_settings(n)) for n in names},
    }


def _agent_keys(s: config.AgentSettings) -> dict:
    return {
        "skip_permissions": s.skip_permissions,
        "auth": s.auth,
        "args": list(s.args),
        "mounts": list(s.mounts),
        "symlinks": [_link_entry(lk) for lk in s.symlinks],
        "firewall": {"allowlist": list(s.allowlist)},
    }


def _link_entry(link: tuple[str, str]) -> str:
    return f"{link[0]}:{link[1]}"


def _repo_entry(entry: project.RepoEntry) -> str:
    return f"{entry.host}:{entry.dest}" if entry.dest else str(entry.host)


def _port_entry(port: config.Port) -> str:
    """As a `ports` entry: `IP:HOST:CONTAINER`, an IPv6 address in brackets."""
    host = f"[{port.address}]" if ":" in port.address else port.address
    return f"{host}:{port.host}:{port.container}"


def _port_text(port: config.Port) -> str:
    host = f"[{port.address}]" if ":" in port.address else port.address
    return f"{host}:{port.host} -> {port.container}"


def _set_in(layers: Layers, get: Callable[[config.Config], object]) -> str:
    """ " (<layer>)": the last file that sets get; " (default)" when none does."""
    found = [name for name, _, c in layers if get(c) is not None]
    return f" ({found[-1]})" if found else " (default)"


def _from(
    layers: Layers, entry: object, get: Callable[[config.Config], Iterable]
) -> str:
    """ " (<layer>, ...)": the files that list entry; "" when none does (not a file's)."""
    found = [name for name, _, c in layers if entry in tuple(get(c))]
    return f" ({', '.join(found)})" if found else ""


def _git_line(key: str, value: str | None, layers: Layers) -> str:
    if value is None:
        return f"git.{key}: from host git"
    return f"git.{key}: {value}{_set_in(layers, lambda c: getattr(c, f'git_{key}'))}"


def _clone_lines(
    repos: Iterable[project.Repo], cfg: config.Config, layers: Layers
) -> list[str]:
    """The primary clone, then each repos entry's with the file that lists it."""
    lines = [f"/workspaces/{r.dest}: {r.host}" for r in repos]
    tagged = [
        f"{ln}{_from(layers, e, lambda c: c.repos) or f' ({e.file})'}"
        for ln, e in zip(lines[1:], cfg.repos, strict=True)
    ]
    dest = _set_in(layers, lambda c: c.dest) if cfg.dest else ""  # the primary's
    return [ln + dest for ln in lines[:1]] + tagged


def _agent_lines(name: str, cfg: config.Config, layers: Layers) -> list[str]:
    def table(c: config.Config) -> config.AgentSettings:
        return c.agents_settings.get(name, config.AgentSettings())

    s = cfg.agent_settings(name)
    skip = _set_in(layers, lambda c: table(c).skip_permissions)
    auth = _set_in(layers, lambda c: table(c).auth)
    lines = [
        f"{name}: skip_permissions = {str(s.skip_permissions).lower()}{skip}",
        f"{name}: auth = {s.auth}{auth}",
    ]
    if not s.args:
        return lines
    found = ", ".join(n for n, _, c in layers if table(c).args)
    return [*lines, f"{name}: args = {shlex.join(s.args)} ({found})"]


def _listed(title: str, entries: Iterable[str]) -> list[str]:
    entries = list(entries)
    return [f"{title}:", *(f"  {e}" for e in entries)] if entries else [f"{title}: -"]
