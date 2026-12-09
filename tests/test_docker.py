"""Tests for the docker CLI wrapper: what a failed build reports; image IDs; owner checks."""

import os
from pathlib import Path

import pytest

from pandora import Error, docker


def test_failed_build_reports_the_end_of_its_output():
    argv = ["sh", "-c", 'for i in $(seq 100); do echo "line $i" >&2; done; exit 1']
    with pytest.raises(Error) as e:
        docker.build(argv)
    assert "line 100" in str(e.value)
    assert "line 50\n" not in str(e.value)


def fake_docker(tmp_path, monkeypatch, script: str) -> None:
    """A `docker` on PATH that runs script (sh) with docker's arguments."""
    exe = tmp_path / "docker"
    exe.write_text(f"#!/bin/sh\n{script}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_image_id(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, 'echo "$*" > "$0.args"; echo sha256:abc')
    assert docker.image_id("pandora:1") == "sha256:abc"
    assert (
        tmp_path / "docker.args"
    ).read_text() == "image inspect -f {{.Id}} pandora:1\n"


def test_image_id_refuses_a_missing_image(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, "echo 'No such image' >&2; exit 1")
    with pytest.raises(Error, match="No such image"):
        docker.image_id("nope")


def test_check_owner():
    docker.check_owner("volume", "v", {"pandora.project": "/a"}, Path("/a"))
    with pytest.raises(Error, match="volume v belongs to /b, not /a"):
        docker.check_owner("volume", "v", {"pandora.project": "/b"}, Path("/a"))
    with pytest.raises(
        Error, match="container c belongs to no Pandora project, not /a"
    ):
        docker.check_owner("container", "c", None, Path("/a"))
