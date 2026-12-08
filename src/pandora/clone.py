"""Clone mode: the agent works in its own clone, in a volume; the host repo is never mounted.

The host reaches the clone through a git remote `pandora` (URL `pandora::<key>`) and
git-remote-pandora, which runs git's transport programs inside a container: `docker exec`
while the agent runs, else a throwaway offline container on the volume. This module holds
the pure parts: the URL's key check, the remote's settings and the docker argv.
"""

from pandora import Error
from pandora.project import Project

REMOTE = "pandora"
SERVICES = ("git-upload-pack", "git-receive-pack")  # fetch, push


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
    """Run service on the clone in a throwaway container from the project image (agent stopped)."""
    _check_service(service)
    return [
        "docker", "run", "--rm", "-i",
        "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-u", "agent",
        "--entrypoint", service,
        "-v", f"{project.volume}:/workspaces",
        project.image, project.workspace,
    ]  # fmt: skip


def _check_service(service: str) -> None:
    if service not in SERVICES:
        raise Error(
            f"unsupported git service {service!r}; expected one of {', '.join(SERVICES)}"
        )
