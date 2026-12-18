"""git-remote-pandora's side of git's remote-helper protocol (`connect` only).

Git starts the helper for a `pandora::<key>` URL, asks its capabilities, then sends
`connect git-upload-pack` (fetch) or `connect git-receive-pack` (push). After the
helper's blank-line reply, the same stdin/stdout carry the pack protocol, so the
helper runs the transport program in a container on them (clone.transport) as a child.

Git runs the helper in the repo's top dir: the project comes from there, never the URL
alone. Another project's `<key>/<dest>` is accepted only where that project's recorded
repos list this repo at dest.
"""

import sys
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

from pandora import Error, activity, docker
from pandora.clone import SERVICES, check_owner, resolve_address, transport
from pandora.project import locate

VERBS = {"git-upload-pack": "git_fetch", "git-receive-pack": "git_push"}


def main(argv: list[str] | None = None) -> int:
    """`git-remote-pandora <remote> <address>`: as git calls it."""
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 2:
            raise Error("usage: git-remote-pandora <remote> <address> (git runs it)")
        here = locate(Path.cwd())
        check_owner(here)
        project, repo = resolve_address(args[1], here)
        if project.key != here.key:
            check_owner(project)
        build = transport(project)  # before serving: a refusal then reaches git cleanly
        service = serve(sys.stdin.buffer, sys.stdout.buffer)
        if service is None:
            return 0
        argv_ = build(project, service, repo.dest)
        source = VERBS[service]
        with suppress(Error, OSError):
            activity.write_event(
                project, source, "started", repo=repo.dest, remote=repo.remote
            )
    except Error as e:
        print(f"git-remote-pandora: {e}", file=sys.stderr)
        return 1
    try:
        # stdin/stdout carry binary git pack data; never write logs to them
        code = docker.run_child(argv_)
    except Error as e:
        with suppress(Error, OSError):
            activity.write_event(
                project, source, "failed", repo=repo.dest, remote=repo.remote,
                error=str(e),
            )  # fmt: skip
        print(f"git-remote-pandora: {e}", file=sys.stderr)
        return 1
    with suppress(Error, OSError):
        activity.write_event(
            project, source, "ended", repo=repo.dest, remote=repo.remote, exit=code
        )
    return code


def serve(stdin: BinaryIO, stdout: BinaryIO) -> str | None:
    """Answer git's commands until `connect <service>`; return the service, None if git ends.
    After the blank-line reply to connect, the pack protocol follows on the same stdin/stdout."""
    while line := stdin.readline():
        # WARN: readline must not read past the connect line: the pack data after it belongs
        # to the transport program. Safe, as git waits for the reply before sending any.
        cmd = line.decode().rstrip("\n")
        if not cmd:
            return None
        if cmd == "capabilities":
            _reply(stdout, b"connect\n\n")
        elif cmd.startswith("option "):
            _reply(stdout, b"unsupported\n")
        elif cmd.startswith("connect ") and cmd.removeprefix("connect ") in SERVICES:
            _reply(stdout, b"\n")
            return cmd.removeprefix("connect ")
        else:
            raise Error(f"unsupported command {cmd!r}")
    return None


def _reply(stdout: BinaryIO, data: bytes) -> None:
    stdout.write(data)
    stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
