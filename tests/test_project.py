"""Tests for project identity: main worktree, project key, names, state dir."""

import re
import subprocess
from pathlib import Path

import pytest

from pandora import HOST_GIT, Error
from pandora.project import locate, project_key, state_home


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "init")
    return path


@pytest.fixture(autouse=True)
def no_outer_repo(tmp_path, monkeypatch):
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
    assert re.fullmatch(r"[0-9a-f]{64}", key.rsplit("-", 1)[1])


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
