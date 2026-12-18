"""Tests for git-remote-pandora's side of git's remote-helper protocol."""

import io

from pathlib import Path

import pytest

from pandora import Error, activity, docker
from pandora.project import Project, Repo
from pandora.remote import main, serve


def talk(lines: bytes) -> tuple[str | None, bytes]:
    """Feed `lines` to the helper as git would: the service it connects to, and its replies."""
    out = io.BytesIO()
    return serve(io.BytesIO(lines), out), out.getvalue()


def test_capabilities_then_connect():
    service, out = talk(b"capabilities\nconnect git-upload-pack\n")
    assert service == "git-upload-pack"
    assert out == b"connect\n\n\n"  # capability list, blank end, then connect's ok


def test_connect_receive_pack():
    assert talk(b"connect git-receive-pack\n")[0] == "git-receive-pack"


def test_eof_or_blank_line_ends_without_service():
    assert talk(b"")[0] is None
    assert talk(b"capabilities\n\n")[0] is None


def test_option_is_unsupported():
    service, out = talk(b"option verbosity 1\nconnect git-upload-pack\n")
    assert service == "git-upload-pack"
    assert out.startswith(b"unsupported\n")


@pytest.mark.parametrize(
    "lines", [b"connect sh\n", b"connect git-upload-pack x\n", b"list\n"]
)
def test_refuses_other_commands(lines):
    with pytest.raises(Error):
        talk(lines)


@pytest.mark.parametrize("argv", [[], ["pandora"], ["pandora", "x", "y"]])
def test_main_refuses_other_than_two_arguments(argv, capsys):
    assert main(argv) == 1
    assert "usage: git-remote-pandora" in capsys.readouterr().err


def test_main_runs_transport_as_child_and_logs_outcome(monkeypatch, tmp_path, capsys):
    from pandora import remote

    p = Project(tmp_path, tmp_path, "k", tmp_path / "state")
    repo = Repo(tmp_path, "proj", "pandora")
    logged: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(remote, "locate", lambda cwd: p)
    monkeypatch.setattr(remote, "check_owner", lambda here: None)
    monkeypatch.setattr(remote, "resolve_address", lambda addr, here: (p, repo))
    monkeypatch.setattr(remote, "transport", lambda proj: lambda proj_, svc, dst: ["fake-tr", svc, dst])
    monkeypatch.setattr(remote, "serve", lambda stdin, stdout: "git-upload-pack")
    monkeypatch.setattr(docker, "run_child", lambda argv: 7)
    monkeypatch.setattr(
        activity, "write_event", lambda proj, src, ev, **kw: logged.append((src, ev, kw))
    )
    assert main(["pandora", "pandora::k"]) == 7
    out, err = capsys.readouterr()
    assert out == "" and err == ""
    assert logged == [
        ("git_fetch", "started", {"repo": "proj", "remote": "pandora"}),
        ("git_fetch", "ended", {"repo": "proj", "remote": "pandora", "exit": 7}),
    ]


def test_main_logs_transport_failure_and_exits_1(monkeypatch, tmp_path, capsys):
    from pandora import remote

    p = Project(tmp_path, tmp_path, "k", tmp_path / "state")
    repo = Repo(tmp_path, "proj", "pandora")
    logged: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(remote, "locate", lambda cwd: p)
    monkeypatch.setattr(remote, "check_owner", lambda here: None)
    monkeypatch.setattr(remote, "resolve_address", lambda addr, here: (p, repo))
    monkeypatch.setattr(remote, "transport", lambda proj: lambda proj_, svc, dst: ["missing"])
    monkeypatch.setattr(remote, "serve", lambda stdin, stdout: "git-receive-pack")

    def boom(argv):
        raise Error("cannot run missing")

    monkeypatch.setattr(docker, "run_child", boom)
    monkeypatch.setattr(
        activity, "write_event", lambda proj, src, ev, **kw: logged.append((src, ev, kw))
    )
    assert main(["pandora", "pandora::k"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "git-remote-pandora: cannot run missing" in err
    assert logged == [
        ("git_push", "started", {"repo": "proj", "remote": "pandora"}),
        ("git_push", "failed", {"repo": "proj", "remote": "pandora", "error": "cannot run missing"}),
    ]


def test_main_resolves_named_instance_for_primary_remote(monkeypatch, tmp_path, capsys):
    from pandora import remote

    here = Project(tmp_path, tmp_path, "k", tmp_path / "state")
    inst = Project(tmp_path, tmp_path, "k-codex", tmp_path / "state-codex", instance="codex")
    repo = Repo(tmp_path, "proj", "pandora.codex")
    checked: list[Project] = []
    monkeypatch.setattr(remote, "locate", lambda cwd: here)
    monkeypatch.setattr(remote, "check_owner", checked.append)
    monkeypatch.setattr(remote, "resolve_address", lambda addr, h: (inst, repo))
    monkeypatch.setattr(remote, "transport", lambda proj: lambda proj_, svc, dst: ["tr"])
    monkeypatch.setattr(remote, "serve", lambda stdin, stdout: "git-upload-pack")
    monkeypatch.setattr(docker, "run_child", lambda argv: 0)
    monkeypatch.setattr(activity, "write_event", lambda *a, **kw: None)

    assert main(["pandora.codex", "pandora::k-codex"]) == 0
    assert checked == [here, inst]
