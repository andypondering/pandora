"""The docker CLI, as pandora calls it: inspecting objects, running and removing containers,
running commands in a container and building images.

Every docker call goes through here, so tests can stand a fake `docker` on PATH.
"""

import json
import subprocess

from pandora import Error

BUILD_ERROR_LINES = 30  # of a failed build's output, in its error
LOG_LINES = 10  # of an exited container's output, in its error
PROJECT_LABEL = (
    "pandora.project"  # the main worktree's path; decides which project owns it
)


def inspect_container(name: str) -> dict | None:
    """The container's inspect data, or None when there is no such container."""
    return _inspect(["inspect", "--type", "container", name])


def inspect_volume(name: str) -> dict | None:
    """The volume's inspect data, or None when there is no such volume."""
    return _inspect(["volume", "inspect", name])


def exec_in(
    container: str, argv: list[str], *, user: str = "agent", stdin: str | None = None
) -> str:
    """Run argv as user in the running container, stdin on its input; return its stdout."""
    interactive = ["-i"] if stdin is not None else []
    r = subprocess.run(
        ["docker", "exec", *interactive, "-u", user, container, *argv],
        input=stdin,
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode:
        raise Error(f"in {container}: {' '.join(argv)} failed: {r.stderr.strip()}")
    return r.stdout


def run(argv: list[str]) -> str:
    """Run a docker argv (`docker run -d`, `create`, `cp`, `start`, ...); return its stdout."""
    r = subprocess.run(argv, check=False, capture_output=True, text=True)
    if r.returncode:
        raise Error(f"{' '.join(argv)} failed: {r.stderr.strip()}")
    return r.stdout


def logs(container: str) -> str:
    """The end of the container's output (stdout and stderr), for an error message."""
    r = subprocess.run(
        ["docker", "logs", "--tail", str(LOG_LINES), container],
        check=False, capture_output=True, text=True,
    )  # fmt: skip
    return (r.stdout + r.stderr).strip()


def remove(container: str) -> None:
    """Remove the container, running or not; a missing one is not an error."""
    subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)


def build(argv: list[str], dockerfile: str | None = None) -> None:
    """Run a `docker build` argv; dockerfile goes to stdin, for an argv that reads it there."""
    r = subprocess.run(
        argv, input=dockerfile, check=False, capture_output=True, text=True
    )
    if r.returncode:  # the failing step's output and BuildKit's error come last
        tail = "\n".join(r.stderr.strip().splitlines()[-BUILD_ERROR_LINES:])
        raise Error(f"{' '.join(argv)} failed:\n{tail}")


def _inspect(args: list[str]) -> dict | None:
    # NOTE: "no such object" and "docker unreachable" both exit 1; both mean "not usable".
    r = subprocess.run(["docker", *args], check=False, capture_output=True, text=True)
    if r.returncode:
        return None
    return json.loads(r.stdout)[0]
