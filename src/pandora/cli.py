"""Command-line interface: argument parsing and dispatch to subcommands.

Errors print as `pandora: <message>` and exit 1. Progress goes to stderr, so stdout stays
for output. Questions are [y/N] on a terminal; --force answers yes; with no terminal a
question is refused, naming --force. Each agent is a command: `pandora [-e ...] AGENT ARGS`
passes ARGS to the agent untouched.
"""

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from pandora import Error, __version__, agents, config, containers, docker, project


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
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    up = sub.add_parser(
        "up", help="build, create, start or recreate the containers; seed the clone"
    )
    up.add_argument("--recreate", action="store_true", help="recreate both containers")
    up.add_argument(
        "--force", action="store_true",
        help="recreate changed containers and stop running agent sessions without asking",
    )  # fmt: skip
    up.set_defaults(run=_up)

    down = sub.add_parser("down", help="remove the containers (with -v, the volumes)")
    down.add_argument(
        "-v", "--volumes", action="store_true",
        help="also remove the clone's and the agents' volumes",
    )  # fmt: skip
    down.add_argument(
        "--force", action="store_true",
        help="stop running agent sessions, and with -v remove the volumes, without asking",
    )  # fmt: skip
    down.set_defaults(run=_down)

    start = sub.add_parser("start", help="start the containers as they are")
    start.add_argument(
        "--force", action="store_true",
        help="restart an agent whose firewall had stopped, stopping its sessions, "
        "without asking",
    )  # fmt: skip
    start.set_defaults(run=_start)

    stop = sub.add_parser("stop", help="stop the containers, keeping them")
    stop.add_argument(
        "--force", action="store_true",
        help="stop running agent sessions without asking",
    )  # fmt: skip
    stop.set_defaults(run=_stop)

    restart = sub.add_parser(
        "restart", help="stop, then start the containers (config changes need up)"
    )
    restart.add_argument(
        "--force", action="store_true",
        help="stop running agent sessions without asking",
    )  # fmt: skip
    restart.set_defaults(run=_restart)

    for name in agents.names():
        if name in sub.choices:
            raise Error(f"agent definition {name!r} has the name of a pandora command")
        # prefix_chars no option can start with: every word after the name is the agent's
        agent = sub.add_parser(
            name, help=f"run {name} in the agent container", add_help=False,
            prefix_chars="\0",
        )  # fmt: skip
        agent.add_argument("args", nargs=argparse.REMAINDER)
        agent.set_defaults(run=_agent, agent=name)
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


def asker(
    *,
    force: bool,
    stdin: TextIO,
    stderr: TextIO,
    fix: str = "rerun with --force to answer yes",
) -> Callable[[str], bool]:
    """ask(question) -> bool: yes on force, else [y/N] on a terminal; without one, refuses
    naming fix."""

    def ask(question: str) -> bool:
        if force:
            return True
        text = question.rstrip("\n")
        if not stdin.isatty():
            raise Error(f"{text}\nno terminal to answer on: {fix}")
        # a listed question gets the prompt below it
        sep = "\n" if "\n" in text else " "
        stderr.write(f"{text}{sep}[y/N] ")
        stderr.flush()
        return stdin.readline().strip().lower() in ("y", "yes")

    return ask


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _ask(args: argparse.Namespace) -> Callable[[str], bool]:
    return asker(force=args.force, stdin=sys.stdin, stderr=sys.stderr)


def _up(args: argparse.Namespace) -> None:
    p = project.locate(Path.cwd())
    cfg = config.load(p.main_worktree, os.environ)
    containers.up(p, cfg, recreate=args.recreate, ask=_ask(args), say=_say)


def _down(args: argparse.Namespace) -> None:
    p = project.locate(Path.cwd())
    containers.down(p, volumes=args.volumes, ask=_ask(args), say=_say)


def _start(args: argparse.Namespace) -> None:
    p = project.locate(Path.cwd())
    containers.start(p, ask=_ask(args), say=_say)


def _stop(args: argparse.Namespace) -> None:
    p = project.locate(Path.cwd())
    containers.stop(p, ask=_ask(args), say=_say)


def _restart(args: argparse.Namespace) -> None:
    _stop(args)
    _start(args)


def _agent(args: argparse.Namespace) -> None:
    p = project.locate(Path.cwd())
    cfg = config.load(p.main_worktree, os.environ)
    ask = asker(
        force=False, stdin=sys.stdin, stderr=sys.stderr,
        fix="run `pandora up --force` first",  # the words after the name are the agent's
    )  # fmt: skip
    containers.ensure_running(p, cfg, ask=ask, say=_say)
    containers.check_installed(p, args.agent)
    agent = agents.load(args.agent)
    docker.replace(containers.agent_exec_argv(
        p, agent, args.args, cfg.agent_settings(agent.name), tty=sys.stdin.isatty(),
        env=args.env, env_files=args.env_file,
    ))  # fmt: skip
