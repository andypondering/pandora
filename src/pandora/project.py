"""Project identity: which main worktree Pandora serves, and the names derived from it.

A project is a git repo's main worktree; its linked worktrees, anywhere on the host,
share its containers and clone. Config (`.pandora/`) comes from the main worktree, or with
`-W` from the worktree Pandora runs in: config_root.
"""

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from pandora import HOST_GIT, Error


@dataclass(frozen=True)
class Project:
    main_worktree: Path
    here: Path  # the worktree Pandora was run in: the main one or a linked one
    key: str
    state_dir: Path
    worktree: bool = False  # -W: config from here

    @property
    def config_root(self) -> Path:
        """The worktree whose `.pandora/` (and its relative paths) Pandora reads."""
        return self.here if self.worktree else self.main_worktree

    @property
    def container(self) -> str:
        return f"pandora-{self.key}"

    @property
    def firewall(self) -> str:
        return f"pandora-{self.key}-fw"

    @property
    def image(self) -> str:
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
        """The clone's path relative to /workspaces; names it in `origin` and its outbox."""
        return self.main_worktree.name

    @property
    def workspace(self) -> str:
        """The clone's path in the container."""
        return f"/workspaces/{self.dest}"


def locate(cwd: Path, *, worktree: bool = False) -> Project:
    """The project for cwd, from any of its worktrees; refuses a dir outside any repo.
    worktree: config from cwd's worktree, not the main one."""
    main_worktree, here = _worktrees(cwd)
    key = project_key(main_worktree)
    return Project(
        main_worktree=main_worktree, here=here, key=key, state_dir=state_home() / key,
        worktree=worktree and here != main_worktree,
    )  # fmt: skip


def project_key(main_worktree: Path) -> str:
    """`<dir>-<sha256 hex>`: the dir name sanitized to a valid Docker image name, plus a hash of
    the path (the dir is only a hint for humans; the hash identifies the project)."""
    name = (
        re.sub(r"[^a-z0-9._-]+", "-", main_worktree.name.lower()).lstrip("._-")
        or "project"
    )
    # ref: devcontainer vsc-<basename dir>-<hash>
    digest = hashlib.sha256(str(main_worktree).encode()).hexdigest()
    return f"{name}-{digest}"


def state_home() -> Path:
    """Pandora's host state dir; a relative $XDG_STATE_HOME is ignored, per XDG spec."""
    xdg = os.environ.get("XDG_STATE_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".local" / "state"
    return base / "pandora"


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
