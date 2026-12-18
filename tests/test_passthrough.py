"""The Docker pass-through commands' argvs (exec, cp, top, ps) and `pandora logs`."""

import io
import subprocess
from pathlib import Path

import pytest

from pandora import passthrough
from pandora.activity import parse_time_spec
from pandora.clone import save_repos, workspace
from pandora.project import Project, Repo, project_key


def project() -> Project:
    """A project at a fixed host path; nothing is created on disk."""
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


P = project()
# Every exec argv starts so: the agent user, in the clone.
PREFIX = ["docker", "exec", "-i", "-u", "agent", "-w", workspace(P)]


@pytest.mark.parametrize(
    "args, options, command",
    [
        (["ls", "-la"], [], ["ls", "-la"]),
        (["-u", "root", "id"], ["-u", "root"], ["id"]),  # docker keeps the last -u
        (["-e", "A=1", "--env-file", "f", "-d", "sh"], ["-e", "A=1", "--env-file", "f", "-d"], ["sh"]),
        (["--user=root", "-eA=1", "-it", "sh"], ["--user=root", "-eA=1", "-it"], ["sh"]),
        (["-w", "/tmp", "pwd", "-w", "x"], ["-w", "/tmp"], ["pwd", "-w", "x"]),
        (["--help"], ["--help"], []),
    ],
)  # fmt: skip
def test_exec_puts_the_container_between_the_options_and_the_command(
    args, options, command
):
    assert passthrough.exec_argv(P, args, tty=False) == [
        *PREFIX,
        *options,
        P.container,
        *command,
    ]


def test_split_exec_parts_the_options_from_the_command():
    assert passthrough.split_exec(["-u", "root", "id", "-u"]) == (["-u", "root"], ["id", "-u"])


def test_exec_adds_t_on_a_terminal():
    assert passthrough.exec_argv(P, ["sh"], tty=True)[:4] == [
        "docker",
        "exec",
        "-i",
        "-t",
    ]


def test_cp_in_names_the_agent_and_keeps_the_owner():
    assert passthrough.cp_argv(P, ["-L", "notes.md", ":/tmp/n.md"]) == [
        "docker", "cp", "-a", "-L", "notes.md", f"{P.container}:/tmp/n.md",
    ]  # fmt: skip


def test_cp_out():
    assert passthrough.cp_argv(P, [":/tmp/out", "."]) == [
        "docker", "cp", f"{P.container}:/tmp/out", ".",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "arg, path",
    [
        (":notes.md", "notes.md"),
        (":", ""),
        (":.", "."),
        (":../backend/x", "../backend/x"),
    ],
)
def test_cp_relative_path_is_in_the_clone(arg, path):
    assert (
        passthrough.cp_argv(P, [arg, "."])[2] == f"{P.container}:{workspace(P)}/{path}"
    )


def test_top_and_ps():
    assert passthrough.top_argv(P, ["-o", "pid,args"]) == [
        "docker", "top", P.container, "-o", "pid,args",
    ]  # fmt: skip
    assert passthrough.ps_argv(P, ["-a"]) == [
        "docker", "ps", "--filter", f"label=pandora.project={P.main_worktree}",
        "--filter", f"name=^/{P.container}$",
        "--filter", f"name=^/{P.firewall}$", "-a",
    ]  # fmt: skip
    named = Project(P.main_worktree, P.here, project_key(P.main_worktree, "codex"),
                    P.state_dir, instance="codex")  # fmt: skip
    assert passthrough.ps_argv(named, ["-a"]) == [
        "docker", "ps", "--filter", f"label=pandora.project={P.main_worktree}",
        "--filter", "label=pandora.instance=codex", "-a",
    ]  # fmt: skip


# pandora logs


@pytest.fixture
def logs(tmp_path, monkeypatch):
    """A project whose activity log, saved firewall log and live firewall have a line or
    two each; set "firewall" to None for no firewall container."""
    p = Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "s"
    )
    p.state_dir.mkdir()
    (p.state_dir / "activity.log").write_text(
        "2026-12-12 10:00:00 up: create firewall\n2026-12-12 10:00:03 fake: started\n"
    )
    (p.state_dir / "firewall.log").write_text("2026-12-12 09:00:00.000001 IP old\n")
    world = {"firewall": {"State": {"Running": True}}}
    monkeypatch.setattr(
        passthrough.docker, "inspect_container", lambda c: world["firewall"]
    )
    monkeypatch.setattr(
        passthrough.docker, "output",
        lambda c: "pandora-firewall: started\n2026-12-12 10:00:02.000001 IP new\n",
    )  # fmt: skip
    return p, world


def test_show_merges_both_logs_and_keeps_the_last_lines(logs, capsys):
    p, _ = logs
    passthrough.show(p, p.state_dir, source=None, follow=False, lines=2)
    assert capsys.readouterr().out == (
        "firewall | 2026-12-12 10:00:02.000001 IP new\n"
        "pandora  | 2026-12-12 10:00:03 fake: started\n"
    )


def test_show_pandora_is_the_activity_log(logs, capsys):
    p, _ = logs
    passthrough.show(p, p.state_dir, source="pandora", follow=False, lines=None)
    assert capsys.readouterr().out == (p.state_dir / "activity.log").read_text()


def test_show_firewall_is_the_saved_log_then_the_live_one(logs, capsys):
    p, world = logs
    passthrough.show(p, p.state_dir, source="firewall", follow=False, lines=None)
    assert capsys.readouterr().out == (
        "2026-12-12 09:00:00.000001 IP old\n"
        "pandora-firewall: started\n"
        "2026-12-12 10:00:02.000001 IP new\n"
    )
    world["firewall"] = None  # removed: the saved log only, and following ends there
    passthrough.show(p, p.state_dir, source="firewall", follow=True, lines=None)
    assert capsys.readouterr().out == "2026-12-12 09:00:00.000001 IP old\n"


def test_show_firewall_escapes_the_live_log(logs, capsys, monkeypatch):
    p, _ = logs
    monkeypatch.setattr(passthrough.docker, "output", lambda c: "x\x1b]0;t\x07\ry\n")
    passthrough.show(p, p.state_dir, source="firewall", follow=False, lines=1)
    assert capsys.readouterr().out == r"x\x1b]0;t\x07\ry" + "\n"


def test_show_filters_since_until_blocked_no_prefix_and_json(tmp_path, monkeypatch, capsys):
    p = Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "s"
    )
    p.state_dir.mkdir()
    (p.state_dir / "activity.log").write_text(
        "2026-12-18 07:00:00 claude: session_started\n"
        "2026-12-18 07:00:03 claude: session_ended exit=1\n"
    )
    (p.state_dir / "firewall.log").write_text(
        "2026-12-18 06:59:59 dns: allowed host=old.com qtype=A\n"
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A\n"
        "2026-12-18 07:00:02 dns: allowed host=github.com qtype=A\n"
        "2026-12-18 07:00:10 dns: blocked host=late.com qtype=A\n"
    )
    monkeypatch.setattr(passthrough.docker, "inspect_container", lambda c: None)

    since = parse_time_spec("2026-12-18T07:00:00Z")
    until = parse_time_spec("2026-12-18T07:00:05Z")

    passthrough.show(
        p, p.state_dir, source=None, follow=False, lines=None,
        since=since, until=until, no_log_prefix=True, blocked=True,
    )  # fmt: skip
    assert capsys.readouterr().out == (
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A\n"
        "2026-12-18 07:00:03 claude: session_ended exit=1\n"
    )

    passthrough.show(
        p, p.state_dir, source=None, follow=False, lines=None,
        since=since, until=until, fmt="json",
    )  # fmt: skip
    out_lines = capsys.readouterr().out.splitlines()
    assert len(out_lines) == 4
    assert '"component":"dns","event":"blocked"' in out_lines[1]
    assert '"component":"claude","event":"session_ended","exit":1,"verdict":"failed"' in out_lines[3]

    passthrough.show(
        p, p.state_dir, source=None, follow=False, lines=None,
        since=since, until=until, summary=True,
    )  # fmt: skip
    summary = capsys.readouterr().out
    assert "Blocked:\n     1  evil.com (dns: 1)" in summary
    assert "Allowed:\n     1  github.com (dns: 1)" in summary
    assert "Sessions:\n  claude: 1 started, 1 ended, 1 failed" in summary


def test_show_follow_has_no_gap_on_activity_and_dedups_firewall_overlap(
    tmp_path, monkeypatch, capsys
):
    p = Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "s"
    )
    p.state_dir.mkdir()
    act = p.state_dir / "activity.log"
    act.write_text("2026-12-18 07:00:00 claude: session_started\n")

    monkeypatch.setattr(
        passthrough.docker, "inspect_container", lambda c: {"State": {"Running": True}}
    )
    monkeypatch.setattr(passthrough.time, "time", lambda: 1797577202.0)  # 2026-12-18T07:00:02Z

    def fake_output(c):
        # Written concurrently right after snapshot opens activity.log / during output():
        with act.open("a") as f:
            f.write("2026-12-18 07:00:02 claude: session_ended exit=0\n")
        return (
            "2026-12-18 07:00:00 firewall: started\n"
            "2026-12-18 07:00:01 dns: allowed host=github.com qtype=A\n"
        )

    monkeypatch.setattr(passthrough.docker, "output", fake_output)

    seen_argv: list[list[str]] = []

    class FakeProc:
        def __init__(self, argv, **kw):
            seen_argv.append(argv)
            self.stdout = io.BytesIO(
                b"2026-12-18 07:00:01 dns: allowed host=github.com qtype=A\n"
                b"2026-12-18 07:00:02 dns: blocked host=evil.com qtype=A\n"
                b"2026-12-18 07:00:05 dns: blocked host=after-until.com qtype=A\n"
            )
            self._done = False

        def poll(self):
            return 0 if self._done else None

        def kill(self):
            self._done = True

    def fake_popen(argv, **kw):
        return FakeProc(argv, **kw)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    until = parse_time_spec("2026-12-18T07:00:03Z")
    passthrough.show(
        p, p.state_dir, source=None, follow=True, lines=None, until=until
    )
    assert seen_argv == [["docker", "logs", "-f", "--since", "1797577201", p.firewall]]
    assert capsys.readouterr().out == (
        "firewall | 2026-12-18 07:00:00 firewall: started\n"
        "pandora  | 2026-12-18 07:00:00 claude: session_started\n"
        "firewall | 2026-12-18 07:00:01 dns: allowed host=github.com qtype=A\n"
        "pandora  | 2026-12-18 07:00:02 claude: session_ended exit=0\n"
        "firewall | 2026-12-18 07:00:02 dns: blocked host=evil.com qtype=A\n"
    )


def test_exec_and_cp_go_to_the_recorded_clone(tmp_path):
    p = Project(P.main_worktree, P.here, P.key, tmp_path)
    save_repos(p, (Repo(p.main_worktree, "old", "pandora"),))
    assert passthrough.exec_argv(p, ["sh"], tty=False)[5:7] == ["-w", "/workspaces/old"]
    assert passthrough.cp_argv(p, [":x", "."])[2] == f"{p.container}:/workspaces/old/x"
