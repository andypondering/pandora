"""The Docker pass-through commands' argvs: exec, cp, top, ps and the blocked log."""

from pathlib import Path

import pytest

from pandora import passthrough
from pandora.project import Project, project_key


def project() -> Project:
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


P = project()
PREFIX = ["docker", "exec", "-i", "-u", "agent", "-w", P.workspace]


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


def test_top_and_ps():
    assert passthrough.top_argv(P, ["-o", "pid,args"]) == [
        "docker", "top", P.container, "-o", "pid,args",
    ]  # fmt: skip
    assert passthrough.ps_argv(P, ["-a"]) == [
        "docker", "ps", "--filter", f"label=pandora.project={P.main_worktree}", "-a",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "follow, lines, tail",
    [(False, None, ["-n", "+1"]), (True, 20, ["-n", "20", "-f"])],
)
def test_logs(follow, lines, tail):
    assert passthrough.logs_argv(P, follow=follow, lines=lines) == [
        "docker", "exec", P.firewall, "tail", *tail, "/var/log/pandora/blocked.log",
    ]  # fmt: skip


# pandora logs


def test_show_merges_the_firewalls_log_and_keeps_the_last_lines(
    tmp_path, monkeypatch, capsys
):
    p = Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "s"
    )
    p.state_dir.mkdir()
    (p.state_dir / "activity.log").write_text(
        "2026-12-12 10:00:00 up: create firewall\n2026-12-12 10:00:03 fake: started\n"
    )
    argvs = []

    def run(argv):
        argvs.append(argv)
        return "2026-12-12 10:00:02.000001 IP 10.0.0.2.5 > 1.2.3.4.443\n"

    monkeypatch.setattr(passthrough.docker, "run", run)
    passthrough.show(p, p.state_dir, firewall=True, follow=False, lines=2)
    assert capsys.readouterr().out == (
        "firewall | 2026-12-12 10:00:02.000001 IP 10.0.0.2.5 > 1.2.3.4.443\n"
        "pandora  | 2026-12-12 10:00:03 fake: started\n"
    )
    assert argvs == [passthrough.logs_argv(p, follow=False, lines=None)]
    passthrough.show(p, p.state_dir, firewall=False, follow=False, lines=None)
    assert capsys.readouterr().out == (p.state_dir / "activity.log").read_text()
