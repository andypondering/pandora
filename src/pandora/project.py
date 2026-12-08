"""Project identity: which checkout pandora serves, and the names derived from it.

A project is a main git checkout; its worktrees must live under it and share its
containers. The project key `<dir>-<hash>` names the containers, the project image
and the host state dir (`$XDG_STATE_HOME/pandora/<key>`).

Requires: git to read from `rev-parse`.
"""

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from pandora import Error


@dataclass(frozen=True)
class Project:
    root: Path  # the main checkout
    here: Path  # the checkout pandora was run in: root or a worktree under it
    key: str
    state_dir: Path

    @property
    def container(self) -> str:
        return f"pandora-{self.key}"

    @property
    def firewall(self) -> str:
        return f"pandora-{self.key}-fw"

    @property
    def image(self) -> str:
        return f"pandora-{self.key}"


def locate(cwd: Path) -> Project:
    """The project for cwd; refuses a dir outside any repo or a worktree outside the main checkout."""
    root, here = _checkouts(cwd)
    if not here.is_relative_to(root):
        raise Error(
            f"worktree {here} is outside its main checkout {root}; "
            "the container mounts only the main checkout, please move the worktree under it"
        )
    key = project_key(root)
    return Project(root=root, here=here, key=key, state_dir=state_home() / key)


def project_key(root: Path) -> str:
    """`<dir>-<8 hex>`: the dir name sanitized to a valid Docker image name, plus a hash of the path."""
    name = re.sub(r"[^a-z0-9._-]+", "-", root.name.lower()).lstrip("._-") or "project"
    digest = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    return f"{name}-{digest}"


def state_home() -> Path:
    """pandora's host state dir; a relative $XDG_STATE_HOME is ignored, per XDG spec."""
    xdg = os.environ.get("XDG_STATE_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".local" / "state"
    return base / "pandora"


def _checkouts(cwd: Path) -> tuple[Path, Path]:
    here = Path(_git(cwd, "rev-parse", "--show-toplevel"))
    common = Path(_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    # A main checkout's common dir is its .git; a bare repo's worktrees have no main checkout.
    root = common.parent if common.name == ".git" else here
    return root, here


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(cwd), *args], check=False, capture_output=True, text=True
    )
    if r.returncode:
        raise Error(f"{cwd} is not in a git repo")
    return r.stdout.strip()
