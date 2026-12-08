"""Tests for the `-uid` image: when pandora builds it, its build argv, which image runs."""

from pathlib import Path

import pytest

from pandora import images
from pandora.images import run_image, uid_build_argv
from pandora.project import Project, project_key


def project(main: str = "/home/u/code/proj") -> Project:
    path = Path(main)
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_uid_image_name():
    p = project()
    assert p.uid_image == f"pandora-{p.key}-uid"


def test_uid_build_argv():
    p = project()
    assert uid_build_argv(p, (1001, 1002)) == [
        "docker", "build", "-q", "-t", p.uid_image,
        "--build-arg", f"BASE_IMAGE={p.image}",
        "--build-arg", "NEW_UID=1001",
        "--build-arg", "NEW_GID=1002",
        "-",
    ]  # fmt: skip


@pytest.mark.parametrize("ids", [(1000, 1000), (0, 0), (0, 1000)])
def test_no_uid_build_when_ids_match_or_root(ids):
    assert uid_build_argv(project(), ids) is None


@pytest.mark.parametrize("ids", [(1000, 1001), (1001, 1000)])
def test_uid_build_when_either_id_differs(ids):
    assert uid_build_argv(project(), ids) is not None


@pytest.mark.parametrize(
    ("ids", "uid"), [((1000, 1000), False), ((0, 0), False), ((1001, 1001), True)]
)
def test_run_image(ids, uid):
    p = project()
    assert run_image(p, ids) == (p.uid_image if uid else p.image)


def test_run_image_defaults_to_host_ids(monkeypatch):
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    p = project()
    assert run_image(p) == p.uid_image


def test_uid_dockerfile_ships_as_package_data():
    text = images.uid_dockerfile()
    assert text.startswith("#")
    assert "ARG BASE_IMAGE" in text
    assert "/workspaces" in text
