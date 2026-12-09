"""Clone mode: the agent works in its own clone, in a volume; the host repo is never mounted.

The host reaches the clone through a git remote `pandora` (URL `pandora::<key>`) and
git-remote-pandora, which runs git's transport programs inside a container: `docker exec`
while the agent runs, else a throwaway offline container on the volume.

Ref behaviour: agent cloning host machine repo ~= human cloning remote repo.
"""

import shutil
import subprocess
from collections.abc import Callable

from pandora import HOST_GIT, Error, docker, images
from pandora.project import Project

REMOTE = "pandora"
SERVICES = ("git-upload-pack", "git-receive-pack")  # fetch, push
HELPER = "git-remote-pandora"
# The clone's origin: the host repo, which the agent can't reach; the host pushes instead.
ORIGIN_PLACEHOLDER = "/pandora-host-pushes-here"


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
        _check_owner(project, "container", container["Config"].get("Labels"))
        if container["State"]["Running"]:
            return exec_argv
    volume = docker.inspect_volume(project.volume)
    if volume is None:
        # WARN: `docker run -v` would create the missing volume: an empty, unowned clone.
        raise Error(
            f"no clone for {project.main_worktree}: volume {project.volume} is missing"
        )
    _check_owner(project, "volume", volume.get("Labels"))
    return run_argv


def add_remote(project: Project) -> None:
    """Add the `pandora` remote to the host repo; refuse one that points elsewhere."""
    if shutil.which(HELPER) is None:
        raise Error(f"{HELPER} is not on PATH; install it next to `pandora` (see README)")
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
    """Fill a new, empty clone: init, push the host's branches and tags, check out its HEAD."""
    head = _host_git(
        project, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False
    )
    if not head:
        raise Error(
            f"{project.main_worktree} has no commits; commit first, then start pandora"
        )
    branch = _host_git(project, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    ws = project.workspace

    def in_clone(*args: str) -> None:
        docker.exec_in(project.container, ["git", "-C", ws, *args])

    docker.exec_in(project.container, ["git", "init", "-q", ws])
    in_clone("config", "remote.origin.url", ORIGIN_PLACEHOLDER)
    in_clone("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    _host_git(
        project, "push", "-q", REMOTE
    )  # through the helper: push refspecs fill origin/*
    if branch:
        in_clone(
            "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}"
        )
        in_clone("checkout", "-q", "-b", branch, "--track", f"origin/{branch}")
    else:  # detached, as git clone of a detached HEAD: no origin/HEAD
        in_clone("checkout", "-q", "--detach", head)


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


def _check_owner(project: Project, kind: str, labels: dict | None) -> None:
    owner = (labels or {}).get(docker.PROJECT_LABEL)
    if owner != str(project.main_worktree):
        raise Error(
            f"{kind} {getattr(project, kind)} belongs to {owner or 'no Pandora project'}, "
            f"not {project.main_worktree}"
        )


def _host_git(project: Project, *args: str, check: bool = True) -> str:
    """Run host git in the main worktree; stdout, or "" on failure when not check."""
    r = subprocess.run(
        [*HOST_GIT, "-C", str(project.main_worktree), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode and check:
        raise Error(
            f"git {' '.join(args)} failed in {project.main_worktree}: {r.stderr.strip()}"
        )
    return r.stdout.strip() if not r.returncode else ""
