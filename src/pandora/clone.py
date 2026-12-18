"""Clone mode: the agent works in its own clones, in a volume; host repos are never mounted.

Git moves commits both ways, and refs behave as when a person clones a remote repo. Each
repo of the project (project.Repo) has a clone at /workspaces/<dest>, reached from the host
repo through a git remote that goes to `git-remote-pandora`: the primary's `pandora`, URL
`pandora::<key>`; another repo's `pandora-<primary dir>`, URL `pandora::<key>/<dest>`.
`up` records the repos in the state dir (repos.json); the helper and the session route by it.
"""

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from pandora import HOST_GIT, Error, docker, images
from pandora.project import (
    REMOTE, Project, Repo, make_state_dir, project_key, state_home,
)

SERVICES = ("git-upload-pack", "git-receive-pack")  # fetch, push
HELPER = "git-remote-pandora"
FSCK = "fetch.fsckObjects"  # set in the host repo with the remote, unless already set
WORKSPACES = "/workspaces"  # the clones' volume
# The clone's origin, the host repo: fetched through the image's pandora-origin and a
# session's socket (git appends the URL's path, /pandora/origin/<DEST>, to uploadpack).
# Pushes land in the outbox, whose hook signals the session to fetch them into the host's
# pandora/*. Outboxes are in the container's filesystem: nothing reads their contents.
ORIGIN_URL = "/pandora/origin"
ORIGIN_UPLOADPACK = "pandora-origin upload-pack"
OUTBOX_DIR = "/var/lib/pandora/outbox"  # made by the base images, owned by agent
OUTBOX_HOOK = "#!/bin/sh\nexec pandora-origin published\n"  # post-receive
REPOS_FILE = "repos.json"  # in the state dir


def primary(project: Project) -> Repo:
    """The project's own repo: its main worktree, cloned at project.dest, remote `pandora`."""
    return Repo(project.main_worktree, project.dest, REMOTE)


def save_repos(project: Project, repos: tuple[Repo, ...]) -> None:
    """Record the repos up clones: what the helper and the session accept."""
    data = [{"host": str(r.host), "dest": r.dest, "remote": r.remote} for r in repos]
    path = make_state_dir(project.state_dir) / REPOS_FILE
    path.write_text(json.dumps({"repos": data}, indent=2) + "\n")


def check_owner(project: Project) -> None:
    """Refuse a project whose key's state dir another repo recorded (a key collision)."""
    repos = _read_repos(project.state_dir)
    if repos and repos[0].host != project.main_worktree:
        raise Error(
            f"project key {project.key} belongs to {repos[0].host}, not "
            f"{project.main_worktree}: remove that project (`pandora down -v` there, or "
            f"delete {project.state_dir} if it is gone), or move this repo"
        )


def workspace(project: Project) -> str:
    """The primary's clone in the container: where up placed it."""
    return f"{WORKSPACES}/{load_repos(project)[0].dest}"


def load_repos(project: Project) -> tuple[Repo, ...]:
    """The repos up recorded; the primary alone before the first up."""
    return _read_repos(project.state_dir) or (primary(project),)


def _read_repos(state_dir: Path) -> tuple[Repo, ...] | None:
    path = state_dir / REPOS_FILE
    try:
        data = json.loads(path.read_text())
        return tuple(Repo(Path(r["host"]), r["dest"], r["remote"]) for r in data["repos"])
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as e:
        raise Error(f"{path}: not a Pandora repo list ({e})") from e


def moved_from(project: Project) -> Project | None:
    """The project this repo was before it moved: the one its `pandora` remote reaches."""
    url = host_git(
        project.main_worktree, "config", "--get", f"remote.{REMOTE}.url", check=False
    )
    key = url.removeprefix(f"{REMOTE}::")
    if key == url or key == project.key:
        return None
    old = _umbrella(key)
    if old is None:
        raise Error(
            f"remote {REMOTE} of {project.main_worktree} is {url}, a project whose state "
            "is gone: give its old path, `pandora repair OLD`"
        )
    return old


def check_placed(project: Project, repos: tuple[Repo, ...]) -> None:
    """Refuse a moved repo, or a primary clone the config places elsewhere: repair's."""
    if old := moved_from(project):
        raise Error(
            f"{project.main_worktree} moved from {old.main_worktree}: "
            "`pandora repair` carries its Pandora project here"
        )
    recorded = _read_repos(project.state_dir)
    if recorded and recorded[0].dest != repos[0].dest:
        raise Error(
            f"the clone is at /workspaces/{recorded[0].dest}, the config puts it at "
            f"/workspaces/{repos[0].dest}: `pandora repair` moves it"
        )


def check_key(address: str, project: Project) -> None:
    """Refuse a `pandora::<address>` that isn't the key of the project git runs the helper in."""
    # WARN: any repo's .gitmodules can name a pandora:: URL; never act on another key.
    if address != project.key:
        raise Error(
            f"pandora::{address} is not this project's remote "
            f"(expected pandora::{project.key} for {project.main_worktree})"
        )


def resolve_address(address: str, here: Project) -> tuple[Project, Repo]:
    """The project and repo a `pandora::<address>` reaches from the repo git runs the helper
    in (here): `<key>` its own clone; `<key>/<dest>` a clone in another project that lists
    this repo at dest."""
    key, _, dest = address.partition("/")
    if not dest:
        check_key(address, here)
        return here, load_repos(here)[0]
    found = _listed(key, dest, here.main_worktree)
    if found is None:
        raise Error(
            f"pandora::{address} is not a remote of {here.main_worktree}: no Pandora "
            f"project lists it at /workspaces/{dest} (run `pandora up` in that project)"
        )
    return found


def _listed(key: str, dest: str, host: Path) -> tuple[Project, Repo] | None:
    """The project with key and its repo at dest, if that is host and not the primary."""
    umbrella = _umbrella(key)
    if umbrella is None:
        return None
    for repo in load_repos(umbrella)[1:]:
        if repo.dest == dest and repo.host == host:
            return umbrella, repo
    return None


def _umbrella(key: str) -> Project | None:
    """The project with key, from its recorded repos; None unless they match the key."""
    try:
        repos = _read_repos(state_home() / key)
    except Error:
        return None
    if not repos:
        return None
    main = repos[0].host
    if project_key(main) != key:  # also refuses a key such as `..`, no project's
        return None
    return Project(main_worktree=main, here=main, key=key, state_dir=state_home() / key)


def address(project: Project, repo: Repo) -> str:
    """The `pandora::<address>` part of repo's remote URL: `<key>`, or `<key>/<dest>`."""
    if repo.host == project.main_worktree:
        return project.key
    return f"{project.key}/{repo.dest}"


def remote_settings(project: Project, repo: Repo) -> list[tuple[str, str]]:
    """repo's remote to its clone: fetch the agent's branches, not its tags (one could leave
    with your `git push --tags`); push seeds `origin/*` and tags."""
    r = f"remote.{repo.remote}"
    return [
        (f"{r}.url", f"{REMOTE}::{address(project, repo)}"),
        (f"{r}.fetch", f"+refs/heads/*:refs/remotes/{repo.remote}/*"),
        (f"{r}.push", "+refs/heads/*:refs/remotes/origin/*"),
        (f"{r}.push", "+refs/tags/*:refs/tags/*"),
        (f"{r}.tagOpt", "--no-tags"),
    ]


def transport(project: Project) -> Callable[[Project, str, str], list[str]]:
    """The argv builder for this project's clone: the running agent, else a throwaway container."""
    container = docker.owned_container(project.container, project.main_worktree)
    if container is not None and container["State"]["Running"]:
        return exec_argv
    if docker.owned_volume(project.volume, project.main_worktree) is None:
        # WARN: `docker run -v` would create the missing volume: an empty, unowned clone.
        raise Error(
            f"no clone for {project.main_worktree}: volume {project.volume} is missing"
        )
    return run_argv


def add_remote(project: Project, repo: Repo) -> None:
    """Add repo's remote to its host repo; refuse one of that name that points elsewhere."""
    if shutil.which(HELPER) is None:
        raise Error(
            f"{HELPER} is not on PATH; install it next to `pandora` (see README)"
        )
    settings = remote_settings(project, repo)
    name = repo.remote
    url = dict(settings)[f"remote.{name}.url"]
    current = host_git(repo.host, "config", "--get", f"remote.{name}.url", check=False)
    if current == url:
        return
    if current:
        raise Error(
            f"remote {name!r} already exists in {repo.host} with URL {current}; "
            f"rename or remove it, Pandora needs it for {url}"
        )
    for key, value in settings:
        host_git(repo.host, "config", "--add", key, value)
    # no per-remote fsck in git: repo-wide, for the user's own fetches of the agent's objects
    if not host_git(repo.host, "config", "--get", FSCK, check=False):
        host_git(repo.host, "config", FSCK, "true")


def seed(project: Project, repo: Repo) -> None:
    """Fill repo's new, empty clone: init, push the host's branches and tags, check out the
    HEAD of the primary's config root, or of another repo's main worktree."""
    root = project.config_root if repo.host == project.main_worktree else repo.host
    head = host_git(root, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False)
    if not head:
        raise Error(f"{root} has no commits; commit first, then start pandora")
    branch = host_git(root, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    ws = f"{WORKSPACES}/{repo.dest}"

    def in_clone(*args: str) -> None:
        docker.exec_in(project.container, ["git", "-C", ws, *args])

    docker.exec_in(project.container, ["git", "init", "-q", ws])
    in_clone("config", "remote.origin.url", f"{ORIGIN_URL}/{repo.dest}")
    in_clone("config", "remote.origin.uploadpack", ORIGIN_UPLOADPACK)
    in_clone("config", "remote.origin.pushurl", outbox(repo.dest))
    in_clone("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    # goes through the helper; the remote's push refspecs fill origin/*
    host_git(repo.host, "push", "-q", repo.remote)
    if branch:
        in_clone(
            "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}"
        )
        in_clone("checkout", "-q", "-b", branch, "--track", f"origin/{branch}")
    else:  # detached, as git clone of a detached HEAD: no origin/HEAD
        in_clone("checkout", "-q", "--detach", head)


def outbox(dest: str) -> str:
    """The bare repo the agent's pushes to origin land in; its path names the clone."""
    return f"{OUTBOX_DIR}/{dest}.git"


def ensure_outbox(project: Project, dest: str) -> None:
    """Make the clone's outbox and its signalling hook if missing: at every up, as a
    recreated container has none."""
    box = outbox(dest)
    docker.exec_in(project.container, ["git", "init", "-q", "--bare", box])
    docker.exec_in(
        project.container,
        ["sh", "-c", 'cat > "$1" && chmod 755 "$1"', "sh", f"{box}/hooks/post-receive"],
        stdin=OUTBOX_HOOK, what="writing the outbox's post-receive hook",
    )  # fmt: skip


def exec_argv(project: Project, service: str, dest: str) -> list[str]:
    """The argv that runs service on the clone at dest in the running agent container."""
    _check_service(service)
    return ["docker", "exec", "-i", "-u", docker.USER, project.container, service,
            f"{WORKSPACES}/{dest}"]  # fmt: skip


def run_argv(project: Project, service: str, dest: str) -> list[str]:
    """The argv that runs service on the clone at dest in a throwaway container from the
    run image, for when the agent container is not running."""
    _check_service(service)
    return [
        "docker", "run", "--rm", "-i",
        "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-u", docker.USER,
        "--entrypoint", service,
        "-v", f"{project.volume}:{WORKSPACES}",
        images.run_image(project), f"{WORKSPACES}/{dest}",
    ]  # fmt: skip


def _check_service(service: str) -> None:
    if service not in SERVICES:
        raise Error(
            f"unsupported git service {service!r}; expected one of {', '.join(SERVICES)}"
        )


def host_git(cwd: Path, *args: str, check: bool = True) -> str:
    """Run host git in cwd; stdout, or "" on failure when not check."""
    r = subprocess.run(
        [*HOST_GIT, "-C", str(cwd), *args], check=False, capture_output=True, text=True
    )
    if r.returncode and check:
        raise Error(f"git {' '.join(args)} failed in {cwd}: {r.stderr.strip()}")
    return r.stdout.strip() if not r.returncode else ""
