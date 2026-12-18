"""The docker CLI, as Pandora calls it, and the labels Pandora puts on docker objects.

Every docker call goes through here, so tests can stand a fake `docker` on PATH.
"""

import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import NoReturn

from pandora import Error, activity

USER = "agent"  # the agent's user in the images, at the host's UID in the -uid image
LOG_LINES = 10  # of an exited container's output, in its error
# the main worktree's path; decides which project owns the object
PROJECT_LABEL = "pandora.project"
INSTANCE_LABEL = "pandora.instance"  # absent on the default instance
CONFIG_HASH_LABEL = "pandora.config-hash"  # see config_hash
# the linked worktree whose config (-W) created a container; absent: the main worktree's
WORKTREE_LABEL = "pandora.worktree"
# shared per-agent sign-in volume (`<agent>.auth = "shared"`); never carries PROJECT_LABEL
AUTH_LABEL = "pandora.auth"


def config_hash(argv: list[str], *inputs: str) -> str:
    """sha256 of a create argv (without this label) and what else decides the container, such
    as its image ID; `up` recreates a container whose label differs."""
    # Change detection is Docker's: `up` builds each time and the build cache decides whether
    # the image changed, so its ID plus the run arguments cover the container's config.
    return hashlib.sha256(json.dumps([argv, *inputs]).encode()).hexdigest()


def worktree_label(config_root: Path, main_worktree: Path) -> list[str]:
    """The worktree label options for a container created from config_root's config."""
    if config_root == main_worktree:
        return []
    return ["--label", f"{WORKTREE_LABEL}={config_root}"]


def instance_label(instance: str | None) -> list[str]:
    """The instance label options for a named instance's object; empty for default."""
    return ["--label", f"{INSTANCE_LABEL}={instance}"] if instance is not None else []


def hash_label(argv: list[str], *inputs: str) -> list[str]:
    """The config-hash label options for argv and inputs (see config_hash)."""
    return ["--label", f"{CONFIG_HASH_LABEL}={config_hash(argv, *inputs)}"]


def check_owner(
    kind: str,
    name: str,
    labels: dict | None,
    main_worktree: Path,
    instance: str | None = None,
) -> None:
    """Refuse an object (found by name) whose project or instance label differs."""
    owner = (labels or {}).get(PROJECT_LABEL)
    if owner != str(main_worktree):
        raise Error(
            f"{kind} {name} belongs to {owner or 'no Pandora project'}, not {main_worktree}"
        )
    owner_inst = (labels or {}).get(INSTANCE_LABEL) or None
    if owner_inst != instance:
        raise Error(
            f"{kind} {name} belongs to instance {owner_inst or 'default'} of "
            f"{main_worktree}, not {instance or 'default'}"
        )


def owned_container(
    name: str, main_worktree: Path, instance: str | None = None
) -> dict | None:
    """inspect_container, refusing a container of another project or instance."""
    data = inspect_container(name)
    if data is not None:
        check_owner(
            "container", name, data["Config"].get("Labels"), main_worktree, instance
        )
    return data


def owned_volume(
    name: str, main_worktree: Path, instance: str | None = None
) -> dict | None:
    """inspect_volume, refusing a volume of another project or instance."""
    data = inspect_volume(name)
    if data is not None:
        check_owner("volume", name, data.get("Labels"), main_worktree, instance)
    return data


def project_volumes(main_worktree: Path, instance: str | None = None) -> list[str]:
    """The volumes labelled as the project instance's, including those of removed agents."""
    label = f"{PROJECT_LABEL}={main_worktree}"
    fmt = f'{{{{.Name}}}}\t{{{{.Label "{INSTANCE_LABEL}"}}}}'
    out = run(["docker", "volume", "ls", "--filter", f"label={label}", "--format", fmt])
    volumes: list[str] = []
    for line in out.splitlines():
        name, _, inst = line.partition("\t")
        if name and (inst or None) == instance:
            volumes.append(name)
    return volumes


def project_instances(main_worktree: Path) -> set[str | None]:
    """Instance names (None for default) with any container or volume for main_worktree."""
    label = f"label={PROJECT_LABEL}={main_worktree}"
    fmt = f'{{{{.Label "{INSTANCE_LABEL}"}}}}'
    found: set[str | None] = set()
    for argv in (
        ["docker", "ps", "-a", "--filter", label, "--format", fmt],
        ["docker", "volume", "ls", "--filter", label, "--format", fmt],
    ):
        out = run(argv)
        if out:
            found.update((line or None) for line in out.splitlines())
    return found


def create_volume(name: str, main_worktree: Path, instance: str | None = None) -> None:
    """Create the volume, labelled as the project instance's."""
    label = f"{PROJECT_LABEL}={main_worktree}"
    run(["docker", "volume", "create", "--label", label, *instance_label(instance), name])


def check_auth_owner(name: str, labels: dict | None, agent: str) -> None:
    """Refuse a shared auth volume whose auth label is not agent."""
    owner = (labels or {}).get(AUTH_LABEL)
    if owner != agent:
        raise Error(
            f"volume {name} belongs to {owner or 'no Pandora shared auth'}, not {agent}"
        )


def owned_auth_volume(name: str, agent: str) -> dict | None:
    """inspect_volume, refusing a shared auth volume owned by another agent or unlabelled."""
    data = inspect_volume(name)
    if data is not None:
        check_auth_owner(name, data.get("Labels"), agent)
    return data


def create_auth_volume(name: str, agent: str) -> None:
    """Create a shared auth volume labelled for agent, without pandora.project."""
    run(["docker", "volume", "create", "--label", f"{AUTH_LABEL}={agent}", name])


def inspect_container(name: str) -> dict | None:
    """The container's inspect data, or None when there is no such container."""
    return _inspect(["inspect", "--type", "container", name])


def inspect_image(name: str) -> dict | None:
    """The image's inspect data, or None when there is no such local image."""
    return _inspect(["image", "inspect", name])


def inspect_volume(name: str) -> dict | None:
    """The volume's inspect data, or None when there is no such volume."""
    return _inspect(["volume", "inspect", name])


def image_id(image: str) -> str:
    """The ID of a local image (a tag or an ID); refuses a missing one."""
    return run(["docker", "image", "inspect", "-f", "{{.Id}}", image]).strip()


def exec_in(
    container: str,
    argv: list[str],
    *,
    user: str = USER,
    stdin: str | None = None,
    what: str | None = None,
) -> str:
    """Run argv as user in the running container, stdin on its input; return its stdout.
    what names it in the error (default: argv)."""
    interactive = ["-i"] if stdin is not None else []
    r = subprocess.run(
        ["docker", "exec", *interactive, "-u", user, container, *argv],
        input=stdin,
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode:
        err = activity.escape(r.stderr.strip())  # the agent's hooks may write it
        raise Error(f"in {container}: {what or ' '.join(argv)} failed: {err}")
    return r.stdout


def exec_shown(container: str, argv: list[str], *, workdir: str) -> int:
    """Run argv as USER in workdir of the running container, its output on the terminal;
    its exit code."""
    sys.stdout.flush()
    cmd = ["docker", "exec", "-u", USER, "-w", workdir, container, *argv]
    return subprocess.run(cmd, check=False, stdin=subprocess.DEVNULL).returncode


def read_file(container: str, path: str) -> str | None:
    """A file's text from the container, running or not; None when it has no such file."""
    r = subprocess.run(["docker", "cp", f"{container}:{path}", "-"], check=False,
                       capture_output=True)  # fmt: skip
    if r.returncode:
        return None
    # `docker cp ... -` writes a tar of the one file
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
        member = tar.next()
        f = tar.extractfile(member) if member else None
        return f.read().decode() if f else None


def run(argv: list[str]) -> str:
    """Run a docker argv (`docker run -d`, `create`, `cp`, `start`, ...); return its stdout."""
    r = subprocess.run(argv, check=False, capture_output=True, text=True)
    if r.returncode:
        raise Error(f"{' '.join(argv)} failed: {r.stderr.strip()}")
    return r.stdout


def replace(argv: list[str]) -> NoReturn:
    """Replace Pandora with a docker argv: the terminal, signals and exit code are docker's."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execvp(argv[0], argv)
    except OSError as e:
        raise Error(f"cannot run {argv[0]}: {e.strerror}") from e


FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def run_child(argv: list[str]) -> int:
    """Run a docker argv as Pandora's child, forwarding FORWARDED to it; its exit code, 128+N
    when signal N killed it (as shells say). Main thread only: it sets signal handlers."""
    # NOTE: with a tty, docker puts the terminal in raw mode: ^C reaches the agent as a byte
    sys.stdout.flush()
    sys.stderr.flush()
    child: subprocess.Popen | None = None

    def forward(sig: int, _frame) -> None:
        if child is not None:
            child.send_signal(sig)

    # handlers, not SIG_IGN: exec resets handlers in the child, but keeps ignored signals
    previous = {s: signal.signal(s, forward) for s in FORWARDED}
    try:
        child = subprocess.Popen(argv)
        code = child.wait()
    except OSError as e:
        raise Error(f"cannot run {argv[0]}: {e.strerror}") from e
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
    return 128 - code if code < 0 else code


def logs(container: str) -> str:
    """The end of the container's output (stdout and stderr), for an error message."""
    r = subprocess.run(
        ["docker", "logs", "--tail", str(LOG_LINES), container],
        check=False, capture_output=True, text=True,
    )  # fmt: skip
    return (r.stdout + r.stderr).strip()


def output(container: str) -> str:
    """All of the container's output, stdout and stderr in the order docker gives them;
    "\\r" kept (bytes: text mode turns it into a newline), bad UTF-8 replaced."""
    r = subprocess.run(
        ["docker", "logs", container],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )  # fmt: skip
    out = r.stdout.decode(errors="replace")
    if r.returncode:
        raise Error(f"docker logs {container} failed: {out.strip()}")
    return out


def remove(container: str) -> None:
    """Remove the container, running or not; a missing one is not an error."""
    subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)


def build(what: str, argv: list[str], dockerfile: str | None = None) -> None:
    """Run a `docker build` argv, its output streamed to stderr after a `build <what>` line;
    dockerfile goes to stdin, for an argv that reads it there."""
    print(f"build {what}", file=sys.stderr, flush=True)
    # stderr inherited: BuildKit shows its TTY view on a terminal, plain output when piped
    r = subprocess.run(argv, input=dockerfile, check=False, stdout=2, text=True)
    if r.returncode:  # its output, the failing step's included, is already on stderr
        raise Error(f"docker build of {what} failed")


def pull(image: str) -> None:
    """`docker pull` image, its output streamed to stderr after a `pull <image>` line."""
    print(f"pull {image}", file=sys.stderr, flush=True)
    r = subprocess.run(["docker", "pull", image], check=False, stdout=2)
    if r.returncode:  # docker's cause (offline, rate limit, no such tag) is already shown
        raise Error(
            f"docker pull {image} failed; to build it locally instead, set "
            "images.build = true (docs/reference/config.md)"
        )


def tag(source: str, target: str) -> None:
    """`docker tag` source as target."""
    run(["docker", "tag", source, target])


def _inspect(args: list[str]) -> dict | None:
    # NOTE: "no such object" and "docker unreachable" both exit 1; both mean "not usable".
    r = subprocess.run(["docker", *args], check=False, capture_output=True, text=True)
    if r.returncode:
        return None
    return json.loads(r.stdout)[0]
