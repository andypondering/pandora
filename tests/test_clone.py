"""Tests for clone mode's pure parts: key check, remote settings, docker argv."""

from pathlib import Path

import pytest

from pandora import Error
from pandora.clone import (
    REPOS_FILE, check_key, check_owner, exec_argv, load_repos, primary, remote_settings, resolve_address,
    run_argv, save_repos, workspace,
)  # fmt: skip
from pandora.images import run_image
from pandora.project import Project, Repo, project_key


def project(main: str = "/home/u/code/proj") -> Project:
    """A project at host path `main`; nothing is created on disk."""
    path = Path(main)
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_volume_name():
    p = project()
    assert p.volume == f"pandora-{p.key}-repo"


def recorded(tmp_path: Path, dest: str) -> Project:
    """A project whose up recorded its primary's clone at /workspaces/<dest>."""
    p = project()
    p = Project(p.main_worktree, p.here, p.key, tmp_path / p.key)
    save_repos(p, (Repo(p.main_worktree, dest, "pandora"),))
    return p


def test_workspace_is_the_recorded_clone_else_the_dir_name(tmp_path):
    assert workspace(project()) == "/workspaces/proj"
    assert workspace(recorded(tmp_path, "old")) == "/workspaces/old"


def test_own_address_reaches_the_recorded_clone(tmp_path):
    p = recorded(tmp_path, "old")
    assert resolve_address(p.key, p) == (p, Repo(p.main_worktree, "old", "pandora"))


@pytest.mark.parametrize(
    "text", ["", "{", "null", "[]", '{"repos": "x"}', '{"repos": [{"host": "/h"}]}']
)
def test_load_repos_refuses_a_malformed_list(tmp_path, text):
    p = recorded(tmp_path, "proj")
    (p.state_dir / REPOS_FILE).write_text(text)
    with pytest.raises(Error, match="not a Pandora repo list"):
        load_repos(p)


def test_check_owner_accepts_its_own_or_no_record(tmp_path):
    check_owner(recorded(tmp_path, "proj"))
    p = project()
    check_owner(Project(p.main_worktree, p.here, p.key, tmp_path / "none"))


def test_check_owner_refuses_a_key_recorded_by_another_repo(tmp_path):
    other = recorded(tmp_path, "proj")
    p = Project(Path("/elsewhere/proj"), Path("/elsewhere/proj"), other.key, other.state_dir)
    with pytest.raises(Error, match="belongs to /home/u/code/proj, not /elsewhere/proj"):
        check_owner(p)


def test_load_repos_is_the_primary_before_the_first_up(tmp_path):
    p = recorded(tmp_path, "proj")
    (p.state_dir / REPOS_FILE).unlink()
    assert load_repos(p) == (primary(p),)


def test_check_key_accepts_own_key():
    p = project()
    check_key(p.key, p)


@pytest.mark.parametrize(
    "address",
    [
        project("/other/proj").key,  # well-formed, another project's
        "proj",
        "",
        "--help",
        "proj-" + "0" * 63,
        "PROJ-" + "0" * 64,
        "proj-" + "0" * 64 + " x",
    ],
)
def test_check_key_refuses_anything_else(address):
    with pytest.raises(Error, match="pandora::"):
        check_key(address, project())


def test_remote_settings():
    p = project()
    assert remote_settings(p, primary(p)) == [
        ("remote.pandora.url", f"pandora::{p.key}"),
        ("remote.pandora.fetch", "+refs/heads/*:refs/remotes/pandora/*"),
        ("remote.pandora.push", "+refs/heads/*:refs/remotes/origin/*"),
        ("remote.pandora.push", "+refs/tags/*:refs/tags/*"),
        ("remote.pandora.tagOpt", "--no-tags"),
    ]


def test_remote_settings_of_another_repo():
    p = project()
    back = Repo(Path("/home/u/code/backend"), "backend", "pandora-proj")
    assert remote_settings(p, back) == [
        ("remote.pandora-proj.url", f"pandora::{p.key}/backend"),
        ("remote.pandora-proj.fetch", "+refs/heads/*:refs/remotes/pandora-proj/*"),
        ("remote.pandora-proj.push", "+refs/heads/*:refs/remotes/origin/*"),
        ("remote.pandora-proj.push", "+refs/tags/*:refs/tags/*"),
        ("remote.pandora-proj.tagOpt", "--no-tags"),
    ]


@pytest.mark.parametrize("service", ["git-upload-pack", "git-receive-pack"])
def test_exec_argv(service):
    p = project()
    assert exec_argv(p, service, "proj") == [
        "docker", "exec", "-i", "-u", "agent", p.container, service, "/workspaces/proj"
    ]  # fmt: skip


def test_run_argv_is_offline_and_unprivileged():
    p = project()
    assert run_argv(p, "git-upload-pack", "proj") == [
        "docker", "run", "--rm", "-i",
        "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-u", "agent",
        "--entrypoint", "git-upload-pack",
        "-v", f"{p.volume}:/workspaces",
        run_image(p), "/workspaces/proj",
    ]  # fmt: skip


def test_run_argv_runs_the_uid_image(monkeypatch):
    monkeypatch.setattr("pandora.images.host_ids", lambda: (1001, 1001))
    p = project()
    assert p.uid_image in run_argv(p, "git-upload-pack", "proj")


@pytest.mark.parametrize("argv", [exec_argv, run_argv])
def test_argv_refuses_other_programs(argv):
    with pytest.raises(Error, match="git-upload-pack"):
        argv(project(), "sh", "proj")


def test_named_instance_repos_resolution_and_owner_check(tmp_path, monkeypatch):
    from pandora.project import state_home

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    main = Path("/home/u/code/proj")
    default = Project(main, main, project_key(main), state_home() / project_key(main))
    codex_key = project_key(main, "codex")
    codex = Project(
        main, main, codex_key, state_home() / codex_key, instance="codex"
    )
    save_repos(codex, (Repo(main, "proj", "pandora.codex"),))
    check_owner(codex)
    # Wrong instance claiming the same state dir is refused
    wrong = Project(main, main, codex_key, codex.state_dir, instance="other")
    with pytest.raises(Error, match="belongs to /home/u/code/proj \\(codex\\)"):
        check_owner(wrong)
    # git-remote-pandora running in the host repo resolves its named instance key
    assert resolve_address(codex_key, default) == (
        codex,
        Repo(main, "proj", "pandora.codex"),
    )
    # Another repo's named instance key is refused (.gitmodules protection)
    other_main = Path("/home/u/code/other")
    other = Project(other_main, other_main, project_key(other_main), tmp_path / "other")
    with pytest.raises(Error, match="is not this project's remote"):
        resolve_address(codex_key, other)
