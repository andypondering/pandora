"""Tests for project identity: main worktree, project key, names, state dir."""

import re
import stat
import subprocess
from pathlib import Path

import pytest

from pandora import HOST_GIT, Error
from pandora.project import (
    Repo,
    RepoEntry,
    locate,
    locate_roots,
    make_state_dir,
    project_key,
    resolve_repos,
    state_home,
    validate_instance,
)


def git(cwd: Path, *args: str) -> None:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def repo(path: Path) -> Path:
    """A new repo at `path` with one empty commit."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "init")
    return path


@pytest.fixture(autouse=True)
def no_outer_repo(tmp_path, monkeypatch):
    """git never finds a repo above tmp_path, so "outside any repo" holds in a checkout."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def test_main_worktree_from_its_top(tmp_path):
    main = repo(tmp_path / "proj")
    p = locate(main)
    assert (p.main_worktree, p.here) == (main, main)


def test_git_calls_are_hardened(tmp_path, git_calls):
    main = repo(tmp_path / "proj")
    git_calls.clear()  # only Pandora's own calls
    locate(main)
    assert git_calls and all(c[: len(HOST_GIT)] == list(HOST_GIT) for c in git_calls)


def test_main_worktree_from_subdir(tmp_path):
    main = repo(tmp_path / "proj")
    (main / "a" / "b").mkdir(parents=True)
    p = locate(main / "a" / "b")
    assert (p.main_worktree, p.here) == (main, main)


def test_worktree_under_main_worktree_uses_it(tmp_path):
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", "wt/feature")
    p = locate(main / "wt" / "feature")
    assert (p.main_worktree, p.here) == (main, main / "wt" / "feature")


def test_worktree_outside_main_worktree_uses_it(tmp_path):
    # Clone mode mounts nothing of the host, so a sibling worktree is fine.
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", str(tmp_path / "sibling"))
    p = locate(tmp_path / "sibling")
    assert (p.main_worktree, p.here) == (main, tmp_path / "sibling")
    assert p.key == locate(main).key


def test_refuses_dir_outside_any_repo(tmp_path):
    with pytest.raises(Error, match="not in a git repo"):
        locate(tmp_path)


def test_names_from_key(tmp_path):
    p = locate(repo(tmp_path / "proj"))
    assert p.key.startswith("proj-")
    assert p.container == f"pandora-{p.key}"
    assert p.firewall == f"pandora-{p.key}-fw"
    assert p.image == f"pandora-{p.key}"


def test_key_is_stable_and_differs_by_path():
    assert project_key(Path("/a/proj")) == project_key(Path("/a/proj"))
    assert project_key(Path("/a/proj")) != project_key(Path("/b/proj"))


def test_key_is_a_valid_docker_name():
    # Image names must be lowercase [a-z0-9] with . _ - separators.
    key = project_key(Path("/x/My Proj+1"))
    assert key.startswith("my-proj-1-")
    assert re.fullmatch(r"[0-9a-f]{12}", key.rsplit("-", 1)[1])


def test_key_of_odd_dir_name_starts_alphanumeric():
    assert project_key(Path("/x/.hidden"))[0].isalnum()


def test_state_dir_default(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert state_home() == tmp_path / "home" / ".local" / "state" / "pandora"


def test_state_dir_from_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "st"))
    p = locate(repo(tmp_path / "proj"))
    assert p.state_dir == tmp_path / "st" / "pandora" / p.key


def test_state_dir_ignores_relative_xdg(tmp_path, monkeypatch):
    # The XDG spec says a relative path is invalid and must be ignored.
    monkeypatch.setenv("XDG_STATE_HOME", "rel")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert state_home() == tmp_path / "home" / ".local" / "state" / "pandora"


def test_state_dir_ignores_empty_xdg(tmp_path, monkeypatch):
    # The XDG spec: unset or empty means the default.
    monkeypatch.setenv("XDG_STATE_HOME", "")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert state_home() == tmp_path / "home" / ".local" / "state" / "pandora"


def test_config_root_is_the_main_worktree_by_default(tmp_path):
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    assert locate(tmp_path / "wt").config_root == main


def test_config_root_with_worktree_is_here(tmp_path):
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    p = locate(tmp_path / "wt", worktree=True)
    assert p.config_root == tmp_path / "wt"
    assert (p.main_worktree, p.key) == (main, locate(main).key)


def test_config_root_with_worktree_on_the_main_worktree(tmp_path):
    main = repo(tmp_path / "proj")
    assert locate(main, worktree=True).config_root == main


# repos: the primary and the repos its config lists

CFG = Path("/cfg/config.toml")  # the config file an entry came from


def entry(host: Path, dest: str | None = None) -> RepoEntry:
    """A config entry for the repo at `host`, from CFG."""
    return RepoEntry(host, dest, CFG)


def test_repos_start_with_the_primary(tmp_path):
    main = repo(tmp_path / "proj")
    assert resolve_repos(locate(main), []) == (Repo(main, "proj", "pandora"),)


def test_repos_placement_inside_the_primary_and_beside_it(tmp_path):
    main = repo(tmp_path / "proj")
    front = repo(main / "frontend")
    shared = repo(main / "libs" / "shared")
    back = repo(tmp_path / "elsewhere" / "backend")
    p = locate(main)
    got = resolve_repos(p, [entry(front), entry(main / "libs/shared"), entry(back)])
    assert got[1:] == (
        Repo(front, "proj/frontend", "pandora-proj"),
        Repo(shared, "proj/libs/shared", "pandora-proj"),
        Repo(back, "backend", "pandora-proj"),
    )


def test_repos_primary_dest_from_config_places_inside_entries_under_it(tmp_path):
    main = repo(tmp_path / "proj")
    front = repo(main / "frontend")
    got = resolve_repos(locate(main), [entry(front)], dest="old")
    assert got == (
        Repo(main, "old", "pandora"),
        Repo(front, "old/frontend", "pandora-proj"),  # the remote names the host dir
    )


def test_repos_dest_given_is_kept(tmp_path):
    main = repo(tmp_path / "proj")
    back = repo(tmp_path / "backend")
    got = resolve_repos(locate(main), [entry(back, "apps/api")])
    assert got[1] == Repo(back, "apps/api", "pandora-proj")


def test_repos_a_subdir_or_worktree_means_the_main_worktree(tmp_path):
    main = repo(tmp_path / "proj")
    back = repo(tmp_path / "backend")
    (back / "src").mkdir()
    git(back, "worktree", "add", "-q", str(main / "back-wt"))
    got = resolve_repos(locate(main), [entry(back / "src")])
    assert got[1] == Repo(back, "backend", "pandora-proj")
    got = resolve_repos(locate(main), [entry(main / "back-wt")])
    assert got[1] == Repo(back, "backend", "pandora-proj")  # placed by its main worktree


def test_repos_placement_from_the_config_root_under_worktree_flag(tmp_path):
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    front = repo(tmp_path / "wt" / "frontend")
    got = resolve_repos(locate(tmp_path / "wt", worktree=True), [entry(front)])
    assert got[1] == Repo(front, "proj/frontend", "pandora-proj")


def test_repos_remote_names_the_primary_dir_sanitized(tmp_path):
    main = repo(tmp_path / "My Proj")
    back = repo(tmp_path / "backend")
    assert resolve_repos(locate(main), [entry(back)])[1].remote == "pandora-my-proj"


def refused_repos(p, entries) -> str:
    """The error resolve_repos raises for `entries`; fails the test if it raises none."""
    with pytest.raises(Error) as e:
        resolve_repos(p, entries)
    return str(e.value)


def test_repos_refuses_a_missing_path_naming_the_file(tmp_path):
    p = locate(repo(tmp_path / "proj"))
    error = refused_repos(p, [entry(tmp_path / "nope")])
    assert str(CFG) in error and "does not exist" in error


def test_repos_refuses_a_dir_outside_any_repo(tmp_path):
    p = locate(repo(tmp_path / "proj"))
    (tmp_path / "plain").mkdir()
    error = refused_repos(p, [entry(tmp_path / "plain")])
    assert str(CFG) in error and "not in a git repo" in error


def test_repos_refuses_the_primary_itself(tmp_path):
    main = repo(tmp_path / "proj")
    git(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    for path in (main, tmp_path / "wt"):
        assert "this project's own repo" in refused_repos(locate(main), [entry(path)])


def test_repos_refuses_a_repo_listed_twice(tmp_path):
    p = locate(repo(tmp_path / "proj"))
    back = repo(tmp_path / "backend")
    error = refused_repos(p, [entry(back), entry(back / ".", "other")])
    assert f"{back} is listed twice" in error


def test_repos_refuses_two_clones_at_one_dest_naming_both(tmp_path):
    main = repo(tmp_path / "proj")
    a = repo(tmp_path / "a" / "backend")
    b = repo(tmp_path / "b" / "backend")
    error = refused_repos(locate(main), [entry(a), entry(b)])
    assert f"{a} and {b} would both be cloned at /workspaces/backend" in error
    error = refused_repos(locate(main), [entry(a, "proj")])
    assert f"{main} and {a} would both be cloned at /workspaces/proj" in error


def test_make_state_dir_is_private_with_its_state_home(tmp_path):
    home = tmp_path / "pandora"
    home.mkdir(mode=0o755)  # made before: the state home is tightened too
    d = make_state_dir(home / "key")
    assert d == home / "key"
    for path in (home, d):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_named_instance_key_remotes_and_validation(tmp_path):
    main = repo(tmp_path / "proj")
    back = repo(tmp_path / "backend")
    default = locate(main)
    codex = locate(main, instance="codex")
    assert codex.instance == "codex"
    assert codex.key.startswith("proj-codex-")
    assert codex.key != default.key
    assert codex.primary_remote == "pandora.codex"
    assert resolve_repos(codex, [entry(back)]) == (
        Repo(main, "proj", "pandora.codex"),
        Repo(back, "backend", "pandora-proj.codex"),
    )
    assert locate_roots(main) == (main, main, main)
    assert validate_instance("a-b_1") == "a-b_1"
    for bad in ("", "Codex", ".dot", "a.b", "-lead", "_lead", "x" * 33):
        with pytest.raises(Error, match="invalid instance name"):
            validate_instance(bad)
        with pytest.raises(Error, match="invalid instance name"):
            locate(main, instance=bad)
