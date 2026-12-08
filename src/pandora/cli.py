"""Command-line interface: argument parsing and dispatch to subcommands.

No subcommands yet; without one, pandora prints its help.
"""

import argparse

from pandora import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pandora",
        description="Run coding agents YOLO in a firewalled devcontainer.",
    )
    parser.add_argument("--version", action="version", version=f"pandora {__version__}")
    parser.add_subparsers(dest="command", metavar="COMMAND")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse argv (default: sys.argv[1:]) and run the command; return the exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
    return 0
