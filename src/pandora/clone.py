"""Clone mode: the agent works in its own clone, in a volume; the host repo is never mounted.

The host reaches the clone through the git remote `pandora`, URL `pandora::<key>`,
which goes to `git-remote-pandora`.

Ref behaviour: agent cloning host machine repo ~= human cloning remote repo.
"""

import shutil
import subprocess
from pathlib import Path
from collections.abc import Callable

from pandora import HOST_GIT, Error, docker, images
from pandora.project import Project

REMOTE = "pandora"
SERVICES = ("git-upload-pack", "git-receive-pack")  # fetch, push
HELPER = "git-remote-pandora"
# The clone's origin, the host repo: fetched through the image's pandora-origin and a
# session's socket (git appends the URL's path, /pandora/origin/<DEST>, to uploadpack).
# Pushes land in the outbox, whose hook signals the session to fetch them into the host's
# pandora/*. Outboxes are in the container's filesystem: nothing reads their contents.
ORIGIN_URL = "/pandora/origin"
ORIGIN_UPLOADPACK = "pandora-origin upload-pack"
OUTBOX_DIR = "/var/lib/pandora/outbox"  # made by the base images, owned by agent
OUTBOX_HOOK = "#!/bin/sh\nexec pandora-origin published\n"  # post-receive


def check_key(address: str, project: Project) -> None:
    """Refuse a `pandora::<address>` that isn't the key of the project git runs the helper in."""
    # WARN: any repo's .gitmodules can name a pandora:: URL; never act on another key.
    if address != project.key:
        raise Error(
            f"pandora::{address} is not this project's remote "
            f"(expected pandora::{project.key} for {project.main_worktree})"
        )


def remote_settings(project: Project) -> list[tuple[str, str]]:
    """The host repo's `pandora` remote: fetch the agent's branches; push seeds `origin/*` and tags."""
    r = f"remote.{REMOTE}"
    return [
        (f"{r}.url", f"{REMOTE}::{project.key}"),
        (f"{r}.fetch", f"+refs/heads/*:refs/remotes/{REMOTE}/*"),
        (f"{r}.push", "+refs/heads/*:refs/remotes/origin/*"),
        (f"{r}.push", "+refs/tags/*:refs/tags/*"),
    ]


def transport(project: Project) -> Callable[[Project, str], list[str]]:
    """The argv builder for this project's clone: the running agent, else a throwaway container."""
    container = docker.inspect_container(project.container)
    if container is not None:
        docker.check_owner(
            "container", project.container, container["Config"].get("Labels"),
            project.main_worktree,
        )  # fmt: skip
        if container["State"]["Running"]:
            return exec_argv
    volume = docker.inspect_volume(project.volume)
    if volume is None:
        # WARN: `docker run -v` would create the missing volume: an empty, unowned clone.
        raise Error(
            f"no clone for {project.main_worktree}: volume {project.volume} is missing"
        )
    docker.check_owner(
        "volume", project.volume, volume.get("Labels"), project.main_worktree
    )
    return run_argv


def add_remote(project: Project) -> None:
    """Add the `pandora` remote to the host repo; refuse one that points elsewhere."""
    if shutil.which(HELPER) is None:
        raise Error(
            f"{HELPER} is not on PATH; install it next to `pandora` (see README)"
        )
    url = dict(remote_settings(project))[f"remote.{REMOTE}.url"]
    current = _host_git(project, "config", "--get", f"remote.{REMOTE}.url", check=False)
    if current == url:
        return
    if current:
        raise Error(
            f"remote {REMOTE!r} already exists in {project.main_worktree} with URL {current}; "
            f"rename or remove it, Pandora needs it for {url}"
        )
    for key, value in remote_settings(project):
        _host_git(project, "config", "--add", key, value)


def seed(project: Project) -> None:
    """Fill a new, empty clone: init, push the host's branches and tags, check out the
    config root's HEAD."""
    root = project.config_root
    head = _host_git(
        project, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False, cwd=root
    )
    if not head:
        raise Error(f"{root} has no commits; commit first, then start pandora")
    branch = _host_git(
        project, "symbolic-ref", "-q", "--short", "HEAD", check=False, cwd=root
    )
    ws = project.workspace

    def in_clone(*args: str) -> None:
        docker.exec_in(project.container, ["git", "-C", ws, *args])

    docker.exec_in(project.container, ["git", "init", "-q", ws])
    in_clone("config", "remote.origin.url", f"{ORIGIN_URL}/{project.dest}")
    in_clone("config", "remote.origin.uploadpack", ORIGIN_UPLOADPACK)
    in_clone("config", "remote.origin.pushurl", outbox(project))
    in_clone("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    # via the helper; push refspecs fill origin/*
    _host_git(project, "push", "-q", REMOTE)
    if branch:
        in_clone(
            "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}"
        )
        in_clone("checkout", "-q", "-b", branch, "--track", f"origin/{branch}")
    else:  # detached, as git clone of a detached HEAD: no origin/HEAD
        in_clone("checkout", "-q", "--detach", head)


def outbox(project: Project) -> str:
    """The bare repo the agent's pushes to origin land in; its path names the clone."""
    return f"{OUTBOX_DIR}/{project.dest}.git"


def ensure_outbox(project: Project) -> None:
    """Make the outbox and its signalling hook if missing: at every up, as a recreated
    container has none."""
    box = outbox(project)
    docker.exec_in(project.container, ["git", "init", "-q", "--bare", box])
    docker.exec_in(
        project.container,
        ["sh", "-c", 'cat > "$1" && chmod 755 "$1"', "sh", f"{box}/hooks/post-receive"],
        stdin=OUTBOX_HOOK, what="writing the outbox's post-receive hook",
    )  # fmt: skip


def exec_argv(project: Project, service: str) -> list[str]:
    """Run service on the clone in the running agent container."""
    _check_service(service)
    return [
        "docker",
        "exec",
        "-i",
        "-u",
        "agent",
        project.container,
        service,
        project.workspace,
    ]


def run_argv(project: Project, service: str) -> list[str]:
    """Run service on the clone in a throwaway container from the run image (agent stopped)."""
    _check_service(service)
    return [
        "docker", "run", "--rm", "-i",
        "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-u", "agent",
        "--entrypoint", service,
        "-v", f"{project.volume}:/workspaces",
        images.run_image(project), project.workspace,
    ]  # fmt: skip


def _check_service(service: str) -> None:
    if service not in SERVICES:
        raise Error(
            f"unsupported git service {service!r}; expected one of {', '.join(SERVICES)}"
        )


def _host_git(
    project: Project, *args: str, check: bool = True, cwd: Path | None = None
) -> str:
    """Run host git in cwd (default the main worktree); stdout, or "" on failure when not
    check."""
    cwd = cwd or project.main_worktree
    r = subprocess.run(
        [*HOST_GIT, "-C", str(cwd), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode and check:
        raise Error(
            f"git {' '.join(args)} failed in {cwd}: {r.stderr.strip()}"
        )
    return r.stdout.strip() if not r.returncode else ""
