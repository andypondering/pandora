"""git-remote-pandora's side of git's remote-helper protocol (`connect` only).

Git starts the helper for a `pandora::<key>` URL, asks its capabilities, then sends
`connect git-upload-pack` (fetch) or `connect git-receive-pack` (push). After the
helper's blank-line reply, the same stdin/stdout carry the pack protocol, so the
helper hands them to the transport program in a container (wired up in clone mode).
"""

from typing import BinaryIO

from pandora import Error
from pandora.clone import SERVICES


def serve(stdin: BinaryIO, stdout: BinaryIO) -> str | None:
    """Answer git's commands until `connect <service>`; return the service, None if git ends."""
    while line := stdin.readline():
        # WARN: readline must not read past the connect line: the pack data after it belongs
        # to the transport program. Safe, as git waits for our reply before sending any.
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
            raise Error(f"git-remote-pandora: unsupported command {cmd!r}")
    return None


def _reply(stdout: BinaryIO, data: bytes) -> None:
    stdout.write(data)
    stdout.flush()
