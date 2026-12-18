"""Tests for the docker CLI wrapper: build output and errors; image IDs; owner checks."""

import os
import signal
import threading
import time
from pathlib import Path

import pytest

from pandora import Error, docker


def test_build_streams_its_output_to_stderr(capfd):
    argv = ["bash", "-c", "echo out; echo err >&2"]
    docker.build("test image", argv)
    cap = capfd.readouterr()
    assert cap.out == ""  # stdout stays for Pandora's output
    assert cap.err == "build test image\nout\nerr\n"


def test_failed_build_names_it_without_repeating_its_output(capfd):
    argv = ["bash", "-c", "echo boom >&2; exit 1"]
    with pytest.raises(Error) as e:
        docker.build("test image", argv)
    assert "boom" in capfd.readouterr().err
    assert "boom" not in str(e.value)
    assert "test image" in str(e.value)


def fake_docker(tmp_path, monkeypatch, script: str) -> None:
    """A `docker` on PATH that runs `script` (bash) with docker's arguments."""
    exe = tmp_path / "docker"
    exe.write_text(f"#!/bin/bash\n{script}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_pull_streams_its_output_to_stderr(tmp_path, monkeypatch, capfd):
    fake_docker(tmp_path, monkeypatch, 'echo "$*"; echo err >&2')
    docker.pull("ghcr.io/o/img:1")
    cap = capfd.readouterr()
    assert cap.out == ""
    assert cap.err == "pull ghcr.io/o/img:1\npull ghcr.io/o/img:1\nerr\n"


def test_failed_pull_names_the_image_and_points_at_images_build(tmp_path, monkeypatch, capfd):
    fake_docker(tmp_path, monkeypatch, "echo 'toomanyrequests' >&2; exit 1")
    with pytest.raises(Error) as e:
        docker.pull("ghcr.io/o/img:1")
    assert "toomanyrequests" in capfd.readouterr().err  # docker's cause, shown once
    assert "ghcr.io/o/img:1" in str(e.value) and "images.build" in str(e.value)


def test_tag(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, 'echo "$*" > "$0.args"')
    docker.tag("a:1", "a:2")
    assert (tmp_path / "docker.args").read_text() == "tag a:1 a:2\n"


def test_replace_without_the_program_is_an_error(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(Error, match="cannot run docker"):
        docker.replace(["docker", "ps"])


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


def test_exec_in_escapes_the_containers_stderr(tmp_path, monkeypatch):
    """A hook's stderr in the clone can't drive the user's terminal."""
    fake_docker(tmp_path, monkeypatch, r"printf 'bad\033[31m\n' >&2; exit 1")
    with pytest.raises(Error) as e:
        docker.exec_in("c", ["git", "status"])
    assert str(e.value).endswith(r"failed: bad\x1b[31m")


def test_check_owner():
    docker.check_owner("volume", "v", {"pandora.project": "/a"}, Path("/a"))
    docker.check_owner(
        "volume",
        "v",
        {"pandora.project": "/a", "pandora.instance": "codex"},
        Path("/a"),
        "codex",
    )
    with pytest.raises(Error, match="belongs to instance default of /a, not codex"):
        docker.check_owner("volume", "v", {"pandora.project": "/a"}, Path("/a"), "codex")
    with pytest.raises(Error, match="belongs to instance codex of /a, not default"):
        docker.check_owner(
            "volume",
            "v",
            {"pandora.project": "/a", "pandora.instance": "codex"},
            Path("/a"),
        )
    with pytest.raises(Error, match="volume v belongs to /b, not /a"):
        docker.check_owner("volume", "v", {"pandora.project": "/b"}, Path("/a"))
    with pytest.raises(
        Error, match="container c belongs to no Pandora project, not /a"
    ):
        docker.check_owner("container", "c", None, Path("/a"))


def test_project_volumes_and_instances_filter_by_instance(monkeypatch):
    def fake_run(argv):
        if argv[1:3] == ["volume", "ls"] and "{{.Name}}" in argv[-1]:
            return "v-def\t\nv-codex\tcodex\n"
        if argv[1:3] == ["ps", "-a"]:
            return "\ncodex\n"
        if argv[1:3] == ["volume", "ls"]:
            return "review\n"
        return ""

    monkeypatch.setattr(docker, "run", fake_run)
    assert docker.project_volumes(Path("/a")) == ["v-def"]
    assert docker.project_volumes(Path("/a"), "codex") == ["v-codex"]
    assert docker.project_instances(Path("/a")) == {None, "codex", "review"}


def test_check_auth_owner():
    docker.check_auth_owner("pandora-auth-codex", {docker.AUTH_LABEL: "codex"}, "codex")
    with pytest.raises(Error, match="belongs to agy, not codex"):
        docker.check_auth_owner("pandora-auth-codex", {docker.AUTH_LABEL: "agy"}, "codex")
    with pytest.raises(Error, match="no Pandora shared auth, not codex"):
        docker.check_auth_owner("pandora-auth-codex", None, "codex")


def test_owned_auth_volume(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, "echo 'No such volume' >&2; exit 1")
    assert docker.owned_auth_volume("pandora-auth-codex", "codex") is None

    fake_docker(
        tmp_path,
        monkeypatch,
        'echo \'[{"Name": "pandora-auth-codex", "Labels": {"pandora.auth": "codex"}}]\'',
    )
    assert docker.owned_auth_volume("pandora-auth-codex", "codex") == {
        "Name": "pandora-auth-codex",
        "Labels": {"pandora.auth": "codex"},
    }

    fake_docker(tmp_path, monkeypatch, 'echo \'[{"Name": "pandora-auth-codex", "Labels": {}}]\'')
    with pytest.raises(Error, match="no Pandora shared auth, not codex"):
        docker.owned_auth_volume("pandora-auth-codex", "codex")


def test_create_auth_volume(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, 'echo "$*" > "$0.args"')
    docker.create_auth_volume("pandora-auth-codex", "codex")
    assert (
        tmp_path / "docker.args"
    ).read_text() == "volume create --label pandora.auth=codex pandora-auth-codex\n"


def test_run_child_passes_its_exit_code():
    assert docker.run_child(["sh", "-c", "exit 3"]) == 3


def test_run_child_reports_a_signal_death_as_shells_do():
    assert docker.run_child(["sh", "-c", "kill -TERM $$"]) == 128 + signal.SIGTERM


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_run_child_forwards_signals_sent_to_pandora(tmp_path, sig):
    ready = tmp_path / "ready"
    script = (
        f"trap 'exit 7' {sig.name[3:]}; touch {ready}; while :; do sleep 0.05; done"
    )

    def send_when_ready():
        for _ in range(200):
            if ready.exists():
                os.kill(os.getpid(), sig)
                return
            time.sleep(0.02)

    before = signal.getsignal(sig)
    threading.Thread(target=send_when_ready, daemon=True).start()
    # the child's trap, not Pandora's death
    assert docker.run_child(["sh", "-c", script]) == 7
    assert signal.getsignal(sig) == before  # restored


def test_run_child_names_a_missing_command():
    with pytest.raises(Error, match="no-such-docker"):
        docker.run_child(["no-such-docker", "exec"])


def test_read_file_untars_what_docker_cp_writes(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "applied.json").write_text('{"a": 1}\n')
    # docker cp CONTAINER:PATH - writes a tar of the one file
    fake_docker(
        tmp_path, monkeypatch, f'echo "$*" > "$0.args"; tar -C {src} -cf - applied.json'
    )
    assert docker.read_file("fw", "/etc/pandora/applied.json") == '{"a": 1}\n'
    assert (
        tmp_path / "docker.args"
    ).read_text() == "cp fw:/etc/pandora/applied.json -\n"


def test_read_file_without_the_file_is_none(tmp_path, monkeypatch):
    fake_docker(tmp_path, monkeypatch, "echo 'Could not find the file' >&2; exit 1")
    assert docker.read_file("fw", "/etc/pandora/applied.json") is None
