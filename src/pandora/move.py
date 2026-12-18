"""Carry a project's Pandora side to its repo's new path: `pandora move` and `repair`.

A repo's path decides its project key: a moved repo needs its volumes, images, dirs and
remotes re-keyed, and a changed dest needs its clone moved in the volume. The agents' own
files are the user's: Pandora only says which clone paths changed.
"""

import shlex
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from pandora import Error, clone, containers, docker, images
from pandora.config import Config
from pandora.project import (
    REMOTE, Project, Repo, project_key, repos_remote, resolve_repos, state_home,
)  # fmt: skip

Move = tuple[str, str]  # a clone's dir under /workspaces: from, to


def project_at(main_worktree: Path, instance: str | None = None) -> Project:
    """The project of a main worktree path that need not exist (any more, or yet)."""
    key = project_key(main_worktree, instance)
    return Project(
        main_worktree, main_worktree, key, state_home() / key, instance=instance
    )


def instances_of(main_worktree: Path) -> list[str | None]:
    """Known instances (None for default, then sorted names) for main_worktree, from
    Docker, state dirs, and host remotes; defaults to [None] when none exist yet."""
    found = docker.project_instances(main_worktree) | clone.recorded_instances(main_worktree)
    if main_worktree.is_dir():
        found |= clone.host_instances(main_worktree)
    if not found:
        return [None]
    return sorted(found, key=lambda n: (n is not None, n or ""))


def move_repo(main_worktree: Path, dest: Path) -> None:
    """Rename the main worktree to dest, as `git worktree move` a linked one (refused: an
    existing dest, another filesystem); then repair git's links to its linked worktrees."""
    if dest.exists():
        raise Error(f"{dest} exists")
    if not dest.parent.is_dir():
        raise Error(f"no dir {dest.parent}")
    if not (main_worktree / ".git").is_dir():
        raise Error(f"{main_worktree} is not a main worktree with a .git dir")
    inside = [
        dest / p.relative_to(main_worktree)
        for p in _linked_worktrees(main_worktree)
        if p.is_relative_to(main_worktree)
    ]
    try:
        main_worktree.rename(dest)  # no copy: git refuses across filesystems too
    except OSError as e:
        raise Error(f"can't move {main_worktree} to {dest}: {e.strerror}") from e
    clone.host_git(dest, "worktree", "repair", *map(str, inside))


def _linked_worktrees(main_worktree: Path) -> list[Path]:
    out = clone.host_git(main_worktree, "worktree", "list", "--porcelain")
    paths = [Path(ln[len("worktree ") :]) for ln in out.splitlines() if ln.startswith("worktree ")]
    return paths[1:]  # the first is the main worktree


def check(old: Project, new: Project, *, force: bool) -> None:
    """Refuse a relocation that can't start: old's containers exist (without force), or
    new's name is taken."""
    found = [c for c in (old.container, old.firewall) if docker.inspect_container(c) is not None]
    if found and not force:
        raise Error(
            f"{', '.join(found)} exist: `pandora down` first, or --force removes them "
            "(the volumes are kept)"
        )
    if new.key == old.key:
        return
    for c in (new.container, new.firewall):
        if docker.inspect_container(c) is not None:
            raise Error(
                f"container {c} exists: {new.main_worktree} is a Pandora project"
            )
    if new.state_dir.exists():
        raise Error(f"{new.state_dir} exists: {new.main_worktree} is a Pandora project")


def pending(old: Project, new: Project, cfg: Config) -> bool:
    """Whether relocate has anything to do: a new key, or a clone to move."""
    if old.key != new.key:
        return True
    before = clone.load_repos(old)
    after = placed(before, resolve_repos(new, cfg.repos, cfg.dest), new)
    return bool(dest_moves(before, after))


def relocate(
    old: Project, new: Project, cfg: Config, *, say: Callable[[str], None]
) -> None:
    """Carry old's Pandora side to new (new's config cfg); call check first.

    Re-keys to new's key and re-places each clone at the config's dest: volumes copied to
    the new key's names, images re-tagged, state and log dirs renamed, host remotes pointed
    at the new key, clones whose dest changed moved inside the volume. A failure before the
    old volumes are removed leaves old as it was."""
    resolved = resolve_repos(new, cfg.repos, cfg.dest)  # refusals before anything
    containers.down(old, volumes=False, ask=lambda q: True, say=say)
    before = clone.load_repos(old)
    after = placed(before, resolved, new)
    volumes = docker.project_volumes(old.main_worktree, old.instance)
    pairs = volume_pairs(volumes, old.key, new.key)
    moves = dest_moves(before, after)
    _tag_images(old, new)
    # as up: from the cache when tagged; built when old had none (git and agent's UID)
    images.ensure_base(
        new, build=cfg.images_build is True, dockerfile=cfg.images_dockerfile
    )
    image = images.build_project(new, dockerfile=cfg.images_dockerfile)
    made: list[str] = []
    try:
        for src, dst in pairs:
            _create_volume(new, dst)
            made.append(dst)  # before the copy: a failed copy's volume goes too
            docker.run(copy_argv(image, src, dst))
        if moves:
            say(
                "move "
                + ", ".join(f"/workspaces/{a} -> /workspaces/{b}" for a, b in moves)
            )
            docker.run(replace_argv(new, image, before, after, moves))
    except Error:
        if made:
            docker.run(["docker", "volume", "rm", *made])
        raise
    if pairs:
        say("remove volumes " + " ".join(src for src, _ in pairs))
        docker.run(["docker", "volume", "rm", *(src for src, _ in pairs)])
    _untag_images(old, new)
    _rename_dirs(old, new, cfg)
    for b, a in zip(before, after, strict=True):
        _repoint(old, b, new, a)
    clone.save_repos(new, after)
    _remind(before[0].dest, after[0].dest, say)


def placed(
    before: tuple[Repo, ...], resolved: tuple[Repo, ...], new: Project
) -> tuple[Repo, ...]:
    """The recorded repos at new: the primary and listed ones as resolved; one no longer
    listed keeps its place, carried along when it was inside the primary's clone."""
    by_host = {r.host: r for r in resolved[1:]}
    primary = resolved[0]
    moved = [(before[0].dest, primary.dest)]
    rest = tuple(
        by_host.get(r.host)
        or Repo(r.host, _after(r.dest, moved), repos_remote(new))
        for r in before[1:]
    )
    return (primary, *rest)


def volume_pairs(names: list[str], old_key: str, new_key: str) -> list[tuple[str, str]]:
    """Each of old's volumes and its name under new_key; none when the key is the same."""
    if old_key == new_key:
        return []
    prefix = f"pandora-{old_key}-"
    return [
        (n, f"pandora-{new_key}-{n.removeprefix(prefix)}")
        for n in names
        if n.startswith(prefix)
    ]


def dest_moves(before: tuple[Repo, ...], after: tuple[Repo, ...]) -> list[Move]:
    """The dir renames, in order, that take each clone from its dest before to after; a
    move carries the clones inside it."""
    moves: list[Move] = []
    for b, a in zip(before, after, strict=True):
        at = _after(b.dest, moves)
        if at != a.dest:
            moves.append((at, a.dest))
    return moves


def _after(dest: str, moves: list[Move]) -> str:
    """Where dest is after moves."""
    for src, dst in moves:
        if dest == src or dest.startswith(f"{src}/"):
            dest = dst + dest[len(src) :]
    return dest


def replace_argv(
    new: Project,
    image: str, before: tuple[Repo, ...], after: tuple[Repo, ...], moves: list[Move]
) -> list[str]:
    """A throwaway container, as agent, that makes the moves in the clones' volume and
    points each moved clone's origin at its new dest. Rerun after a failure, it skips a
    move already made."""
    ws = clone.WORKSPACES
    lines = ["set -e"]
    for src, dst in moves:
        s, d = shlex.quote(f"{ws}/{src}"), shlex.quote(f"{ws}/{dst}")
        parent = shlex.quote(str(PurePosixPath(ws, dst).parent))
        lines.append(
            f"if [ -e {s} ]; then [ ! -e {d} ] || {{ echo {d} exists >&2; exit 1; }}; "
            f"mkdir -p {parent}; mv {s} {d}; fi"
        )
    for b, a in zip(before, after, strict=True):
        if b.dest != a.dest:
            git = f"git -C {shlex.quote(f'{ws}/{a.dest}')} config"
            lines.append(
                f"{git} remote.origin.url {shlex.quote(f'{clone.ORIGIN_URL}/{a.dest}')}"
            )
            lines.append(
                f"{git} remote.origin.pushurl {shlex.quote(clone.outbox(a.dest))}"
            )
    return [
        "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "-u", docker.USER, "--entrypoint", "sh",
        "-v", f"{new.volume}:{ws}", image, "-c", "\n".join(lines),
    ]  # fmt: skip


def copy_argv(image: str, src: str, dst: str) -> list[str]:
    """A throwaway container, as root, that copies volume src into dst, owners kept."""
    return [
        "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
        # cp -a as root: chown, read and write anything, keep setgid bits
        "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
        "--cap-add", "FSETID", "--security-opt", "no-new-privileges", "-u", "0",
        "--entrypoint", "sh", "-v", f"{src}:/from:ro", "-v", f"{dst}:/to", image, "-c",
        # the new volume's root is root's: give it the old one's owner and mode too
        "cp -a /from/. /to/ && chown --reference=/from /to && chmod --reference=/from /to",
    ]  # fmt: skip


def _create_volume(new: Project, dst: str) -> None:
    if docker.inspect_volume(dst) is not None:
        raise Error(f"volume {dst} exists: {new.main_worktree} has Pandora volumes")
    docker.create_volume(dst, new.main_worktree, new.instance)


def _image_pairs(old: Project, new: Project) -> list[tuple[str, str]]:
    if old.key == new.key:
        return []
    return [(old.image, new.image), (old.uid_image, new.uid_image)]


def _tag_images(old: Project, new: Project) -> None:
    """Tag new's images from old's, unless new has its own."""
    for src, dst in _image_pairs(old, new):
        if docker.inspect_image(src) is not None and docker.inspect_image(dst) is None:
            docker.run(["docker", "tag", src, dst])


def _untag_images(old: Project, new: Project) -> None:
    for src, _ in _image_pairs(old, new):
        if docker.inspect_image(src) is not None:
            docker.run(["docker", "rmi", src])


def _rename_dirs(old: Project, new: Project, cfg: Config) -> None:
    """Rename the state dir, and the log dir when log.dir puts it elsewhere."""
    if old.key == new.key:
        return
    for src, dst in {
        (old.state_dir, new.state_dir),
        (cfg.log_dir_for(old.key), cfg.log_dir_for(new.key)),
    }:
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)


def _repoint(old: Project, b: Repo, new: Project, a: Repo) -> None:
    """b's host remote, when it still reaches old, renamed to a's and pointed at new."""
    url = f"{REMOTE}::{clone.address(old, b)}"
    key = f"remote.{b.remote}.url"
    if clone.host_git(a.host, "config", "--get", key, check=False) != url:
        return  # removed or changed by the user: up adds or refuses it
    if a.remote != b.remote:
        clone.host_git(a.host, "remote", "rename", b.remote, a.remote)
    new_url = f"{REMOTE}::{clone.address(new, a)}"
    clone.host_git(a.host, "config", f"remote.{a.remote}.url", new_url)


def _remind(was: str, now: str, say: Callable[[str], None]) -> None:
    if was == now:
        return
    say(
        f"the clone moved from /workspaces/{was} to /workspaces/{now}: the agents' files "
        f"that name the old path are yours to move. To keep the old path instead: "
        f'dest = "{was}" in the config, then `pandora repair`'
    )
