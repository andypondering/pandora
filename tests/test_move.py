"""relocate's parts: names and moves (pure), the replace script (run on local dirs), host
remotes (real git), and its order of steps with docker faked."""

import subprocess
from pathlib import Path

import pytest

from pandora import HOST_GIT, Error, clone, containers, docker, images, move
from pandora.config import Config
from pandora.project import Project, Repo, project_key

OLD, NEW = Path("/home/u/code/proj"), Path("/home/u/src/app")


def project(path: Path, state: Path) -> Project:
    """The project at host `path`, its state dir under `state`; nothing is created."""
    key = project_key(path)
    return Project(path, path, key, state / key)


def test_volume_pairs_rename_the_key_only():
    o, n = project_key(OLD), project_key(NEW)
    names = [
        f"pandora-{o}-repo",
        f"pandora-{o}-claude-config",
        "pandora-other-repo",
        "pandora-auth-codex",
    ]
    assert move.volume_pairs(names, o, n) == [
        (f"pandora-{o}-repo", f"pandora-{n}-repo"),
        (f"pandora-{o}-claude-config", f"pandora-{n}-claude-config"),
    ]
    assert move.volume_pairs(names, o, o) == []


def r(dest: str, host: str = "/h", remote: str = "pandora-proj") -> Repo:
    """A repo cloned at `dest`; host and remote rarely matter here."""
    return Repo(Path(host), dest, remote)


def test_dest_moves_carry_the_clones_inside():
    before = (r("proj", "/p", "pandora"), r("proj/front", "/f"), r("libs/x", "/x"))
    after = (r("app", "/p", "pandora"), r("app/front", "/f"), r("libs/x", "/x"))
    assert move.dest_moves(before, after) == [("proj", "app")]


def test_dest_moves_a_clone_inside_out_after_its_carrier():
    before = (r("proj", "/p", "pandora"), r("proj/front", "/f"))
    after = (r("app", "/p", "pandora"), r("front", "/f"))
    assert move.dest_moves(before, after) == [("proj", "app"), ("app/front", "front")]


def test_dest_moves_none_when_unchanged():
    repos = (r("proj", "/p", "pandora"), r("x", "/x"))
    assert move.dest_moves(repos, repos) == []


def test_placed_takes_the_resolved_and_carries_the_unlisted(tmp_path):
    new = project(NEW, tmp_path)
    before = (r("proj", str(OLD), "pandora"), r("proj/front", "/f"), r("x", "/x"))
    resolved = (r("app", str(NEW), "pandora"), r("x", "/x", "pandora-app"))
    assert move.placed(before, resolved, new) == (
        r("app", str(NEW), "pandora"),
        r("app/front", "/f", "pandora-app"),  # no longer listed: carried along
        r("x", "/x", "pandora-app"),
    )


# the replace script, run on a local dir standing in for /workspaces


def git(cwd: Path, *args: str) -> str:
    """Run host git (HOST_GIT) in `cwd`: its stdout, stripped."""
    return subprocess.run(
        [*HOST_GIT, "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def init_git(path: Path) -> None:
    """A new repo at `path` with a committer identity, as a clone in the volume."""
    git(path.parent, "init", "-q", str(path))
    git(path, "config", "user.name", "Pandora tests")
    git(path, "config", "user.email", "tests@example.invalid")


def run_script(tmp_path: Path, before, after) -> subprocess.CompletedProcess:
    """Run the replace script for the repos `before` -> `after` on tmp_path/ws, which
    stands in for /workspaces; doesn't check its exit code."""
    argv = move.replace_argv(
        project(NEW, tmp_path), "img", before, after, move.dest_moves(before, after)
    )
    script = argv[-1].replace("/workspaces", f"{tmp_path}/ws")
    return subprocess.run(["sh", "-c", script], check=False, capture_output=True, text=True)


def test_replace_script_moves_clones_and_points_their_origin(tmp_path):
    for d in ("proj", "proj/front"):
        git(tmp_path, "init", "-q", str(tmp_path / "ws" / d))
    before = (r("proj", "/p", "pandora"), r("proj/front", "/f"))
    after = (r("app", "/p", "pandora"), r("web/front", "/f"))
    assert run_script(tmp_path, before, after).returncode == 0
    ws = tmp_path / "ws"
    assert not (ws / "proj").exists()
    assert git(ws / "app", "config", "remote.origin.url") == "/pandora/origin/app"
    assert git(ws / "web/front", "config", "remote.origin.pushurl") == clone.outbox(
        "web/front"
    )
    assert (
        run_script(tmp_path, before, after).returncode == 0
    )  # rerun: moves already made


def test_replace_script_refuses_a_taken_dest(tmp_path):
    for d in ("proj", "app"):
        git(tmp_path, "init", "-q", str(tmp_path / "ws" / d))
    got = run_script(
        tmp_path, (r("proj", "/p", "pandora"),), (r("app", "/p", "pandora"),)
    )
    assert got.returncode == 1
    assert "app exists" in got.stderr


def test_replace_argv_runs_as_agent_without_network(tmp_path):
    new = project(NEW, tmp_path)
    argv = move.replace_argv(new, "img", (), (), [])
    assert argv[:-2] == [
        "docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "-u", "agent", "--entrypoint", "sh",
        "-v", f"{new.volume}:/workspaces", "img",
    ]  # fmt: skip


# host remotes


def test_repoint_renames_and_points_a_remote_that_reached_old(tmp_path):
    old, new = project(OLD, tmp_path), project(NEW, tmp_path)
    host = tmp_path / "back"
    git(tmp_path, "init", "-q", str(host))
    git(host, "remote", "add", "pandora-proj", f"pandora::{old.key}/back")
    move._repoint(old, r("back", str(host)), new, r("back", str(host), "pandora-app"))
    assert git(host, "config", "remote.pandora-app.url") == f"pandora::{new.key}/back"
    assert git(host, "remote") == "pandora-app"


def test_repoint_leaves_a_remote_the_user_changed(tmp_path):
    old, new = project(OLD, tmp_path), project(NEW, tmp_path)
    host = tmp_path / "p"
    git(tmp_path, "init", "-q", str(host))
    git(host, "remote", "add", "pandora", "pandora::elsewhere")
    move._repoint(
        old, r("proj", str(host), "pandora"), new, r("app", str(host), "pandora")
    )
    assert git(host, "config", "remote.pandora.url") == "pandora::elsewhere"


# check and relocate, docker faked


class Fake:
    """Stands in for docker and the steps around relocate: records events; the containers,
    volumes and images sets are what exists; a docker call holding `fail_on` fails."""

    def __init__(self, monkeypatch, tmp_path: Path):
        self.events: list[str] = []
        self.containers: set[str] = set()
        self.volumes: set[str] = set()
        self.images: set[str] = set()
        self.fail_on = ""
        monkeypatch.setattr(docker, "run", self.run)
        monkeypatch.setattr(
            docker, "inspect_container", lambda c: {} if c in self.containers else None
        )
        monkeypatch.setattr(
            docker, "inspect_volume", lambda v: {} if v in self.volumes else None
        )
        monkeypatch.setattr(
            docker, "inspect_image", lambda i: {} if i in self.images else None
        )
        monkeypatch.setattr(
            images, "ensure_base", lambda p, *, build, dockerfile=None: self.events.append("base")
        )

        def build_project(p, dockerfile=None):  # as up: from the cache when tagged, else a build
            self.events.append("build" if p.image in self.images else "build anew")
            return p.image

        monkeypatch.setattr(images, "build_project", build_project)
        monkeypatch.setattr(
            containers, "down", lambda p, **kw: self.events.append(f"down {p.key}")
        )
        monkeypatch.setattr(
            move, "_repoint", lambda o, b, n, a: self.events.append(f"repoint {a.dest}")
        )

    def run(self, argv: list[str]) -> str:
        what = " ".join(argv[1:3])
        self.events.append(what)
        if self.fail_on and self.fail_on in " ".join(argv):
            raise Error(f"failed: {what}")
        if argv[1] == "tag":
            self.images.add(argv[3])
        if argv[1:3] == ["volume", "ls"]:
            return "\n".join(sorted(self.volumes))
        return ""


@pytest.fixture
def world(monkeypatch, tmp_path):
    """(Fake, the old project, the new project); each config lists only the primary."""
    monkeypatch.setattr(
        move,
        "resolve_repos",
        lambda p, e, d: (Repo(p.main_worktree, d or p.dest, "pandora"),),
    )
    return Fake(monkeypatch, tmp_path), project(OLD, tmp_path), project(NEW, tmp_path)


def test_check_refuses_old_containers_without_force(world):
    fake, old, new = world
    fake.containers.add(old.container)
    with pytest.raises(Error, match="pandora down"):
        move.check(old, new, force=False)
    move.check(old, new, force=True)


def test_check_refuses_a_new_path_that_is_a_project(world):
    _, old, new = world
    new.state_dir.mkdir(parents=True)
    with pytest.raises(Error, match="is a Pandora project"):
        move.check(old, new, force=False)


@pytest.mark.parametrize("which", ["container", "firewall"])
def test_check_refuses_a_new_path_whose_containers_exist(world, which):
    fake, old, new = world
    fake.containers.add(getattr(new, which))
    with pytest.raises(Error, match=f"container {getattr(new, which)} exists"):
        move.check(old, new, force=True)


def test_relocate_copies_then_removes_and_moves_the_state(world):
    fake, old, new = world
    fake.volumes |= {old.volume}
    fake.images |= {old.image}
    old.state_dir.mkdir(parents=True)
    said: list[str] = []
    move.relocate(old, new, Config(), say=said.append)
    assert fake.events == [
        f"down {old.key}", "volume ls", "tag " + old.image, "base", "build",
        "volume create", "run --rm",
        "run --rm",  # the replace: proj -> app
        "volume rm", "rmi " + old.image, "repoint app",
    ]  # fmt: skip
    assert new.state_dir.is_dir() and not old.state_dir.exists()
    assert clone.load_repos(new) == (Repo(NEW, "app", "pandora"),)
    assert 'dest = "proj"' in said[-1]


def test_relocate_with_dest_kept_moves_no_clone(world):
    fake, old, new = world
    move.relocate(old, new, Config(dest="proj"), say=[].append)
    assert "run --rm" not in fake.events


def test_relocate_failure_removes_only_the_new_volumes(world):
    fake, old, new = world
    fake.volumes |= {old.volume}
    fake.fail_on = "set -e"  # the replace script
    with pytest.raises(Error):
        move.relocate(old, new, Config(), say=[].append)
    assert fake.events[-1] == "volume rm"
    assert "rmi" not in " ".join(fake.events)


def test_relocate_failed_copy_removes_its_new_volume(world):
    fake, old, new = world
    fake.volumes |= {old.volume}
    fake.fail_on = "/from/."  # the copy
    with pytest.raises(Error):
        move.relocate(old, new, Config(), say=[].append)
    assert fake.events[-2:] == ["run --rm", "volume rm"]


# moved_from: the old project, from the repo's own pandora remote


def test_moved_from_reads_the_old_key_from_the_pandora_remote(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    main = tmp_path / "app"
    git(tmp_path, "init", "-q", str(main))
    here, old = move.project_at(main), move.project_at(tmp_path / "proj")
    assert clone.moved_from(here) is None  # no remote
    clone.save_repos(old, (Repo(old.main_worktree, "proj", "pandora"),))
    git(main, "remote", "add", "pandora", f"pandora::{old.key}")
    assert clone.moved_from(here) == old
    git(main, "config", "remote.pandora.url", f"pandora::{here.key}")
    assert clone.moved_from(here) is None  # its own


def test_moved_from_without_the_old_state_asks_for_the_path(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    main = tmp_path / "app"
    git(tmp_path, "init", "-q", str(main))
    git(main, "remote", "add", "pandora", f"pandora::{project_key(OLD)}")
    with pytest.raises(Error, match="pandora repair OLD"):
        clone.moved_from(move.project_at(main))


def test_pending(world):
    _, old, new = world
    assert move.pending(old, new, Config())
    assert not move.pending(old, old, Config())
    assert move.pending(old, old, Config(dest="elsewhere"))


# move_repo: the host dir, as git worktree move, then git's worktree links


def test_move_repo_renames_and_repairs_linked_worktrees(tmp_path):
    main = tmp_path / "proj"
    init_git(main)
    git(main, "commit", "-q", "--allow-empty", "-m", "x")
    git(main, "worktree", "add", "-q", str(tmp_path / "outside"))
    git(main, "worktree", "add", "-q", str(main / "inside"))
    new = tmp_path / "src" / "app"
    new.parent.mkdir()
    move.move_repo(main, new)
    assert not main.exists()
    listed = git(new, "worktree", "list", "--porcelain")
    assert f"worktree {new}/inside" in listed and "prunable" not in listed
    assert git(tmp_path / "outside", "rev-parse", "--git-common-dir") == f"{new}/.git"


def test_move_repo_refuses_a_linked_worktree(tmp_path):
    main = tmp_path / "proj"
    init_git(main)
    git(main, "commit", "-q", "--allow-empty", "-m", "x")
    git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    with pytest.raises(Error, match="not a main worktree"):
        move.move_repo(tmp_path / "wt", tmp_path / "app")
    assert (tmp_path / "wt").is_dir()


@pytest.mark.parametrize("target, error", [("taken", "exists"), ("no/such", "no dir")])
def test_move_repo_refuses(tmp_path, target, error):
    main = tmp_path / "proj"
    git(tmp_path, "init", "-q", str(main))
    (tmp_path / "taken").mkdir()
    with pytest.raises(Error, match=error):
        move.move_repo(main, tmp_path / target)
    assert main.is_dir()


def test_relocate_builds_the_image_when_old_has_none(world):
    fake, old, new = world
    fake.volumes |= {old.volume}
    move.relocate(old, new, Config(), say=[].append)
    assert fake.events[2:5] == ["base", "build anew", "volume create"]


def test_relocate_named_instance_keeps_sibling_volumes_and_repoints_remotes(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(
        move,
        "resolve_repos",
        lambda p, e, d: (Repo(p.main_worktree, d or p.dest, p.primary_remote),),
    )
    fake = Fake(monkeypatch, tmp_path)
    monkeypatch.setattr(
        move, "_repoint", lambda o, b, n, a: fake.events.append(f"repoint {b.remote}->{a.remote}")
    )
    old = move.project_at(OLD, "codex")
    new = move.project_at(NEW, "codex")
    sibling = move.project_at(OLD)
    fake.volumes = {old.volume, sibling.volume}
    old.state_dir.mkdir(parents=True)

    # Return only old's volume when project_volumes filters by instance
    monkeypatch.setattr(
        docker,
        "project_volumes",
        lambda mw, inst=None: [old.volume] if inst == "codex" else [sibling.volume],
    )
    created: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        docker,
        "create_volume",
        lambda name, mw, inst=None: created.append((name, inst)),
    )
    move.relocate(old, new, Config(), say=[].append)
    assert created == [(new.volume, "codex")]
    assert f"docker volume rm {sibling.volume}" not in fake.events
    assert "repoint pandora.codex->pandora.codex" in fake.events


def test_moved_instances_and_instances_of_discover_all_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    main = tmp_path / "app"
    old_path = tmp_path / "proj"
    init_git(main)
    old_def = move.project_at(old_path)
    old_codex = move.project_at(old_path, "codex")
    clone.save_repos(old_def, (Repo(old_path, "proj", "pandora"),))
    clone.save_repos(old_codex, (Repo(old_path, "proj", "pandora.codex"),))
    git(main, "remote", "add", "pandora", f"pandora::{old_def.key}")
    git(main, "remote", "add", "pandora.codex", f"pandora::{old_codex.key}")
    git(main, "remote", "add", "pandora-proj.codex", f"pandora::{old_codex.key}/sub")

    assert clone.moved_instances(main) == [old_def, old_codex]

    monkeypatch.setattr(docker, "project_instances", lambda mw: {"review"})
    assert move.instances_of(old_path) == [None, "codex", "review"]
    # When nothing exists anywhere, defaults to [None]
    monkeypatch.setattr(docker, "project_instances", lambda mw: set())
    assert move.instances_of(tmp_path / "fresh") == [None]
