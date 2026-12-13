"""Command-line interface: argument parsing and dispatch to subcommands.

Errors print as `pandora: <message>` and exit 1. Progress goes to stderr, so stdout stays
for output. Questions are [y/N] on a terminal; --force answers yes; with no terminal a
question is refused, naming --force. Each agent is a command: `pandora [-e ...] AGENT ARGS`
passes ARGS to the agent untouched. -W takes `.pandora/` from the current worktree.
"""

import argparse
import json
import os
import shlex
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TextIO

from pandora import (
    Error,
    __version__,
    activity,
    agents,
    config,
    containers,
    docker,
    firewall,
    images,
    passthrough,
    project,
    session,
)  # fmt: skip
from pandora.agents import Agent

LOGS_HELP = (
    "Pandora's activity log and the firewall's (blocked packets, refused connections)"
)
FW_LOGS_HELP = "the firewall's log: blocked packets, refused connections, reloads"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pandora",
        description="Run coding agents YOLO in a firewalled container.",
    )
    parser.add_argument("--version", action="version", version=f"pandora {__version__}")
    parser.add_argument(
        "-e", "--env", action="append", default=[], metavar="KEY[=VAL]",
        help="env for this agent run only (before the agent's name)",
    )  # fmt: skip
    parser.add_argument(
        "--env-file", action="append", default=[], metavar="FILE",
        help="env file for this agent run only (before the agent's name)",
    )  # fmt: skip
    parser.add_argument(
        "-W", "--worktree", action="store_true",
        help="use this worktree's .pandora/ instead of the main worktree's",
    )  # fmt: skip
    parser.add_argument(
        "--force", action="store_true",
        help="go on when the containers run another worktree's config (AGENT, "
        "firewall reload); up, down: as their --force",
    )  # fmt: skip
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser(
        "init", help="write the project's and Pandora's config files when missing"
    ).set_defaults(run=_init)

    up = sub.add_parser(
        "up", help="build, create, start or recreate the containers; seed the clone"
    )
    up.add_argument("--recreate", action="store_true", help="recreate both containers")
    up.add_argument(
        "--force", action="store_true", default=argparse.SUPPRESS,
        help="recreate changed containers without asking",
    )  # fmt: skip
    up.set_defaults(run=_up)

    down = sub.add_parser("down", help="remove the containers (with -v, the volumes)")
    down.add_argument(
        "-v", "--volumes", action="store_true",
        help="also remove the clone's and the agents' volumes",
    )  # fmt: skip
    down.add_argument(
        "--force", action="store_true", default=argparse.SUPPRESS,
        help="with -v, remove the volumes without asking",
    )  # fmt: skip
    down.set_defaults(run=_down)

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

    sub.add_parser("config", help="print the effective config").set_defaults(
        run=_config
    )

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
        help="apply the allowlist, denylist and check_hostnames; the agent keeps running",
    ).set_defaults(run=_fw_reload)
    # `fw logs` is `logs firewall`; `logs` alone shows both, as `docker compose logs`
    logs = _logs_parser(sub, LOGS_HELP)
    logs.add_argument(
        "source", nargs="?", choices=("firewall", "pandora"),
        help="only this log; default both, each line prefixed with its source",
    )  # fmt: skip
    _logs_parser(fw_sub, FW_LOGS_HELP).set_defaults(source="firewall")

    for name, text, run in (
        ("exec", "docker exec in the agent container", _exec),
        ("cp", "docker cp, with :PATH in the agent container", _cp),
        ("top", "docker top of the agent container", _top),
        ("ps", "docker ps of the project's containers", _ps),
    ):
        _passthrough(sub, name, text).set_defaults(run=run)

    for name in agents.names():
        if name in sub.choices:
            raise Error(f"agent definition {name!r} has the name of a pandora command")
        agent = _passthrough(sub, name, f"run {name} in the agent container")
        agent.set_defaults(run=_agent, agent=name)
    return parser


def _logs_parser(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]", text: str
) -> argparse.ArgumentParser:
    logs = sub.add_parser("logs", help=text)
    logs.add_argument("-f", "--follow", action="store_true", help="wait for more")
    logs.add_argument(
        "-n", "--lines", type=int, metavar="N", help="only the last N lines"
    )
    logs.set_defaults(run=_logs)
    return logs


def _passthrough(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]", name: str, text: str
) -> argparse.ArgumentParser:
    """A command whose every following word is passed on, -h and -- included."""
    # prefix_chars no option can start with: argparse sees no options
    parser = sub.add_parser(name, help=text, add_help=False, prefix_chars="\0")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse argv (default: sys.argv[1:]) and run the command; return the exit code."""
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if args.command is None:
            parser.print_help()
            return 0
        if (args.env or args.env_file) and not hasattr(args, "agent"):
            # argparse's usual message, as docker's "unknown flag": only agents take them
            given = [f"-e {e}" for e in args.env]
            given += [f"--env-file {f}" for f in args.env_file]
            parser.error(f"unrecognized arguments: {' '.join(given)}")
        return args.run(args) or 0
    except Error as e:
        print(f"pandora: {e}", file=sys.stderr)
        return 1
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
    print(message, file=sys.stderr)


def _logged_say(p: project.Project, source: str) -> Callable[[str], None]:
    """_say that also writes each message to p's activity log, as source's."""

    def say(message: str) -> None:
        _say(message)
        activity.write(p, source, message)

    return say


def _ask(args: argparse.Namespace) -> Callable[[str], bool]:
    return asker(force=args.force, stdin=sys.stdin, stderr=sys.stderr)


def _locate(args: argparse.Namespace) -> project.Project:
    return project.locate(Path.cwd(), worktree=args.worktree)


def _init(args: argparse.Namespace) -> None:
    init_files(_locate(args).config_root, os.environ, _say)


def init_files(root: Path, env: Mapping[str, str], say: Callable[[str], None]) -> None:
    """Write each missing config file, the machine's first: it holds the Dockerfile's
    [init]: the Dockerfile's base image and agents. Says what it wrote and skipped."""
    machine = config.config_dir(env) / "config.toml"
    if not machine.exists():
        _write(machine, config.machine_template())
        say(
            f"wrote Pandora's machine config {machine} "
            "([init]: a new project's base image and agents)"
        )
    cfg = config.load_file(machine, "machine", env, root)
    dockerfile = images.project_dockerfile(cfg.init_base_image, cfg.init_agents)
    pandora = root / ".pandora"
    for name, text in (
        ("Dockerfile", dockerfile),
        ("config.toml", config.project_template()),
        ("config.local.toml", config.local_template()),
        (".gitignore", f"{config.LOCAL_FILE.name}\n"),
    ):
        path = pandora / name
        if path.exists():
            say(f"skipped {path} (exists)")
            continue
        _write(path, text)
        say(f"wrote {path}")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _up(args: argparse.Namespace) -> None:
    p = _locate(args)
    cfg = config.load(p.config_root, os.environ)
    say = _logged_say(p, "up")
    containers.up(p, cfg, recreate=args.recreate, ask=_ask(args), say=say)


def _down(args: argparse.Namespace) -> None:
    p = _locate(args)
    containers.down(p, volumes=args.volumes, ask=_ask(args), say=_logged_say(p, "down"))


def _start(args: argparse.Namespace) -> None:
    p = _locate(args)
    containers.start(p, say=_logged_say(p, "start"))


def _stop(args: argparse.Namespace) -> None:
    p = _locate(args)
    containers.stop(p, say=_logged_say(p, "stop"))


def _restart(args: argparse.Namespace) -> None:
    _stop(args)
    _start(args)


def _agent(args: argparse.Namespace) -> int:
    p = _locate(args)
    cfg = config.load(p.config_root, os.environ)
    # a question, not a notice: nothing may print before the fullscreen agent
    if not containers.check_worktree(p, args.agent, _ask(args), _say):
        return 1
    containers.ensure_running(p, cfg, say=_logged_say(p, args.agent))
    containers.check_installed(p, args.agent)
    agent = agents.load(args.agent)
    argv = containers.agent_exec_argv(
        p, agent, args.args, cfg.agent_settings(agent.name), tty=sys.stdin.isatty(),
        env=args.env, env_files=args.env_file,
    )  # fmt: skip
    # a child, not exec: Pandora serves the agent's origin while it runs
    activity.write(p, args.agent, "session started")
    try:
        with session.serving(p):
            code = docker.run_child(argv)
    except Error as e:
        activity.write(p, args.agent, f"session failed: {e}")
        raise
    activity.write(p, args.agent, f"session ended (exit {code})")
    return code


def _exec(args: argparse.Namespace) -> None:
    p = _locate(args)
    # at start: docker replaces Pandora
    activity.write(p, "exec", shlex.join(args.args))
    docker.replace(passthrough.exec_argv(p, args.args, tty=sys.stdin.isatty()))


def _cp(args: argparse.Namespace) -> None:
    p = _locate(args)
    activity.write(p, "cp", shlex.join(args.args))  # at start: docker replaces Pandora
    docker.replace(passthrough.cp_argv(p, args.args))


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
        items = [{"Name": r.name, "Status": r.status, "Directory": r.directory,
                  "Worktree": r.worktree} for r in rows]  # fmt: skip
        return json.dumps(items, separators=(",", ":"), ensure_ascii=False) + "\n"
    return _table([("NAME", "STATUS", "DIRECTORY"),
                   *((r.name, r.status, _directory(r)) for r in rows)])  # fmt: skip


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
    cfg = config.load(p.config_root, os.environ)
    if not containers.check_worktree(p, "fw reload", _ask(args), _say):
        return 1
    containers.reload_firewall(p, cfg, say=_logged_say(p, "fw reload"))


def _logs(args: argparse.Namespace) -> None:
    p = _locate(args)
    log_dir = config.load(p.config_root, os.environ).log_dir_for(p.key)
    if args.source != "pandora" and not _running(p.firewall):
        _say("the firewall is not running: its log so far is shown")
    passthrough.show(
        p, log_dir, source=args.source, follow=args.follow, lines=args.lines
    )


def _running(container: str) -> bool:
    data = docker.inspect_container(container)
    return data is not None and data["State"]["Running"]


def _build(args: argparse.Namespace) -> None:
    p = _locate(args)
    _note_worktree(p)
    activity.write(p, "build", "started" + (" (--no-cache)" if args.no_cache else ""))
    try:
        images.ensure_base(p)
        image = images.build_project(p, no_cache=args.no_cache)
    except Error as e:
        activity.write(p, "build", f"failed: {e}")
        raise
    activity.write(p, "build", f"built {image}")


def _config(args: argparse.Namespace) -> None:
    p = _locate(args)
    cfg = config.load(p.config_root, os.environ)
    _note_worktree(p)
    image = images.run_image(p)
    built = docker.inspect_image(image) is not None
    installed = images.installed_agents(image) if built else None
    agents_in = installed or ()
    config_allowlist = cfg.allowlist_for(a.name for a in agents_in)
    allowlist = firewall.compose(config_allowlist, agents_in, cfg.denylist)
    repos = project.resolve_repos(p, cfg.repos)
    print(config_text(p, cfg, installed, allowlist, repos))


def _note_worktree(p: project.Project) -> None:
    if note := containers.worktree_note(p):
        _say(note)


def config_text(
    p: project.Project,
    cfg: config.Config,
    installed: tuple[Agent, ...] | None,
    allowlist: Iterable[str],
    repos: Iterable[project.Repo],
) -> str:
    """The effective config, for `pandora config`; installed is None before a build."""
    names = [a.name for a in installed] if installed is not None else agents.names()
    lines = [
        f"project: {p.main_worktree}",
        f"config from: {p.config_root}",
        f"agent container: {p.container}",
        f"firewall container: {p.firewall}",
        f"image: {p.image}",
        *_listed(f"clones (volume {p.volume})",
                 (f"/workspaces/{r.dest}: {r.host}" for r in repos)),
        f"init.base_image: {cfg.init_base_image}",
        f"init.agents: {' '.join(cfg.init_agents) or '-'}",
        "installed agents: "
        + (" ".join(names) if installed is not None
           else "unknown (the project image is not built)"),
        *(line for n in names for line in _agent_lines(n, cfg)),
        f"git: {cfg.git_name or 'from host git'} <{cfg.git_email or 'from host git'}>",
        _log_line(cfg),
        f"log dir: {cfg.log_dir_for(p.key)}",
        *_listed("allowlist (base, agents', config's)",
                 (e for e in allowlist if not e.startswith(firewall.CARVE_OUT))),
        *_listed("denylist (taken out of the allowlist)", cfg.denylist),
        *_listed("mounts (config's, installed agents')", cfg.mounts_for(names)),
        *_listed("links (config's, installed agents')",
                 (f"{link} -> {target}" for target, link in cfg.links_for(names))),
        *_listed("env", cfg.env),
        *_listed("env_file", (str(f) for f in cfg.env_file)),
    ]  # fmt: skip
    return "\n".join(lines)


def _log_line(cfg: config.Config) -> str:
    size = cfg.log_max_size or config.LOG_MAX_SIZE
    unlimited = " (unlimited)" if cfg.log_size() is None else ""
    return f"log: max_size = {size}{unlimited}, max_file = {cfg.log_files()}"


def _agent_lines(name: str, cfg: config.Config) -> list[str]:
    s = cfg.agent_settings(name)
    lines = [f"{name}: skip_permissions = {str(s.skip_permissions).lower()}"]
    return lines + ([f"{name}: args = {shlex.join(s.args)}"] if s.args else [])


def _listed(title: str, entries: Iterable[str]) -> list[str]:
    entries = list(entries)
    return [f"{title}:", *(f"  {e}" for e in entries)] if entries else [f"{title}: -"]
