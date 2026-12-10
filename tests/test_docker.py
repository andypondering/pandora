"""Tests for the docker CLI wrapper: build output and errors; image IDs; owner checks."""

import os
from pathlib import Path

import pytest

from pandora import Error, docker


def test_build_streams_its_output_to_stderr(capfd):
    argv = ["sh", "-c", "echo out; echo err >&2"]
    docker.build("test image", argv)
    cap = capfd.readouterr()
    assert cap.out == ""  # stdout stays for Pandora's output
    assert cap.err == "build test image\nout\nerr\n"


def test_failed_build_names_it_without_repeating_its_output(capfd):
    argv = ["sh", "-c", "echo boom >&2; exit 1"]
    with pytest.raises(Error) as e:
        docker.build("test image", argv)
    assert "boom" in capfd.readouterr().err
    assert "boom" not in str(e.value)
    assert "test image" in str(e.value)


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
