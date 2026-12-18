"""Project identity: which main worktree Pandora serves, and the names derived from it.

A project is a git repo's main worktree; its linked worktrees, anywhere on the host,
share its containers and clone. Config (`.pandora/`) comes from the main worktree, or with
`-W` from the worktree Pandora runs in: config_root.
Its repos: the primary (this repo) and the others its `repos` key lists, each cloned at
/workspaces/<dest>.
"""

import hashlib
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pandora import HOST_GIT, Error

REMOTE = "pandora"  # the primary's remote in its host repo, and the helper's URL scheme
INSTANCE_MAX_LEN = 32
# no `.`: it separates the instance in remote names (`pandora.<name>`)
_INSTANCE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def validate_instance(name: str) -> str:
    """Refuse an invalid instance name; return name."""
    if (
        not isinstance(name, str)
        or not name
        or len(name) > INSTANCE_MAX_LEN
        or _INSTANCE.fullmatch(name) is None
    ):
        raise Error(
            f"invalid instance name {name!r}: expected 1-{INSTANCE_MAX_LEN} "
            "lowercase letters, digits, '-' or '_', starting with a letter or digit"
        )
    return name


@dataclass(frozen=True)
class Project:
    """A located project (see locate): its worktrees, key and state dir, and the Docker
    object names derived from the key."""

    main_worktree: Path
    here: Path  # the worktree Pandora was run in: the main one or a linked one
    key: str
    state_dir: Path
    worktree: bool = False  # -W: config from here
    instance: str | None = None

    @property
    def primary_remote(self) -> str:
        """The host repo's remote name for the primary clone."""
        # not `-`: clashes with other repos' `pandora-<primary dir>`; not `/`: reads as
        # one of the `pandora` remote's branches
        return f"{REMOTE}.{self.instance}" if self.instance else REMOTE

    @property
    def config_root(self) -> Path:
        """The worktree whose `.pandora/` (and its relative paths) Pandora reads."""
        return self.here if self.worktree else self.main_worktree

    @property
    def container(self) -> str:
        """The agent container's name."""
        return f"pandora-{self.key}"

    @property
    def firewall(self) -> str:
        """The firewall container's name."""
        return f"pandora-{self.key}-fw"

    @property
    def image(self) -> str:
        """The project image's name, built from `.pandora/`."""
        return f"pandora-{self.key}"

    @property
    def uid_image(self) -> str:
        """The project image with `agent` at the host's UID/GID (see images.py)."""
        return f"pandora-{self.key}-uid"

    @property
    def volume(self) -> str:
        """The clone's volume, mounted at /workspaces."""
        return f"pandora-{self.key}-repo"

    @property
    def dest(self) -> str:
        """The clone's default path relative to /workspaces (config's `dest` overrides)."""
        # /workspaces/<basename>, as dev containers place a tool's own copy. Not the host
        # path: clone mode has no host mount, it would leak the host path, and sibling
        # worktrees would need the volume on the host's parent dir. Not ~/workspace (sbx's
        # default): upward config searches would pass through the agent's home.
        return self.main_worktree.name


@dataclass(frozen=True)
class RepoEntry:
    """A `repos` entry as configured: a host path (unresolved) and an optional DEST."""

    host: Path
    dest: str | None  # None: the placement rule's
    file: Path  # the config file that lists it, for errors


@dataclass(frozen=True)
class Repo:
    """A repo the agent works on: its main worktree, its clone at /workspaces/<dest>, and
    the remote that reaches the clone from it."""

    host: Path
    dest: str
    remote: str


def resolve_repos(
    project: Project, entries: Iterable[RepoEntry], dest: str | None = None
) -> tuple[Repo, ...]:
    """The primary at dest (config's; None: its dir name), then each entry: its main
    worktree, placed; refuses what can't be cloned (missing, not git, the primary, listed
    twice, a DEST taken)."""
    repos = [Repo(project.main_worktree, dest or project.dest, project.primary_remote)]
    remote = repos_remote(project)
    for e in entries:
        host = _entry_main_worktree(e)
        if host == project.main_worktree:
            raise Error(f"{e.file}: repos entry {str(e.host)!r} is this project's own repo")
        if any(r.host == host for r in repos):
            raise Error(f"{e.file}: repos: {host} is listed twice")
        dest = e.dest or _placement(host, project, repos[0].dest)
        if taken := next((r for r in repos if r.dest == dest), None):
            raise Error(
                f"{e.file}: repos: {taken.host} and {host} would both be cloned at "
                f"/workspaces/{dest}; give one a DEST (HOST_PATH:DEST)"
            )
        repos.append(Repo(host, dest, remote))
    return tuple(repos)


def repos_remote(project: Project) -> str:
    """The remote that reaches the project's clone of another repo, named for the primary."""
    base = f"{REMOTE}-{_key_name(project.main_worktree)}"
    return f"{base}.{project.instance}" if project.instance else base


def _entry_main_worktree(e: RepoEntry) -> Path:
    if not e.host.is_dir():
        raise Error(f"{e.file}: repos entry {str(e.host)!r}: the dir does not exist")
    try:
        return _worktrees(e.host)[0]
    except Error:
        raise Error(f"{e.file}: repos entry {str(e.host)!r} is not in a git repo") from None


def _placement(host: Path, project: Project, primary: str) -> str:
    """Inside the config root: the same path inside the primary's clone; else the dir name."""
    if host.is_relative_to(project.config_root):
        return f"{primary}/{host.relative_to(project.config_root).as_posix()}"
    return host.name


def locate_roots(cwd: Path, *, worktree: bool = False) -> tuple[Path, Path, Path]:
    """(main_worktree, here, config_root) for cwd, without selecting an instance."""
    main_worktree, here = _worktrees(cwd)
    use_here = worktree and here != main_worktree
    return main_worktree, here, here if use_here else main_worktree


def locate(
    cwd: Path, *, worktree: bool = False, instance: str | None = None
) -> Project:
    """The project for cwd, from any of its worktrees; refuses a dir outside any repo.
    worktree: config from cwd's worktree, not the main one."""
    if instance is not None:
        validate_instance(instance)
    main_worktree, here = _worktrees(cwd)
    key = project_key(main_worktree, instance)
    return Project(
        main_worktree=main_worktree, here=here, key=key, state_dir=state_home() / key,
        worktree=worktree and here != main_worktree, instance=instance,
    )  # fmt: skip


def project_key(main_worktree: Path, instance: str | None = None) -> str:
    """`<dir>-<12 hex>` (or `<dir>-<instance>-<12 hex>`): the dir name sanitized to a
    valid Docker image name, plus a hash of the path (and instance)."""
    # After dev containers' vsc-<basename dir>-<hash>. Names are for convenience: the
    # project label decides, so a collision (48 bits) is refused (clone.check_owner,
    # docker.check_owner). Not 8 hex: needlessly short. Not Claude Code's path encoding:
    # lossy, keeps case, invalid for image names. Not parent+basename.
    # Names are computed, never parsed: repo `a-b` and repo `a` instance `b` look alike,
    # only the hex differs. Not the instance after the hex: it would collide with the
    # `-fw`, `-repo`, ... suffixes.
    if instance is None:
        raw = str(main_worktree)
        digest = hashlib.sha256(raw.encode()).hexdigest()[:12]
        return f"{_key_name(main_worktree)}-{digest}"
    validate_instance(instance)
    raw = f"{main_worktree}\0{instance}"
    digest = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return f"{_key_name(main_worktree)}-{instance}-{digest}"


def _key_name(main_worktree: Path) -> str:
    """The dir name sanitized to a valid Docker image name."""
    name = re.sub(r"[^a-z0-9._-]+", "-", main_worktree.name.lower())
    return name.lstrip("._-") or "project"


def state_home() -> Path:
    """Pandora's host state dir; a relative $XDG_STATE_HOME is ignored, per XDG spec."""
    xdg = os.environ.get("XDG_STATE_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".local" / "state"
    return base / "pandora"


def make_state_dir(state_dir: Path) -> Path:
    """state_dir, made or tightened to 0700 with its parent (the state home): it holds
    the create argv's env values and the firewall files."""
    for d in (state_dir.parent, state_dir):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        d.chmod(0o700)
    return state_dir


def _worktrees(cwd: Path) -> tuple[Path, Path]:
    here = Path(_git(cwd, "rev-parse", "--show-toplevel"))
    common = Path(_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    # A main worktree's common dir is its .git; a bare repo's worktrees have no main worktree.
    main_worktree = common.parent if common.name == ".git" else here
    return main_worktree, here


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        [*HOST_GIT, "-C", str(cwd), *args], check=False, capture_output=True, text=True
    )
    if r.returncode:
        raise Error(f"{cwd} is not in a git repo")
    return r.stdout.strip()
