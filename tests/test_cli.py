"""Tests for the CLI: parsing, dispatch to up/down, errors, questions; the ./pandora wrapper."""

import io
import subprocess
import tomllib
from pathlib import Path

import pytest

from pandora import Error, __version__, cli, config, containers, project
from pandora.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert __version__ == pyproject["project"]["version"]


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"pandora {__version__}"


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "usage: pandora" in capsys.readouterr().out


def test_wrapper_runs_without_install():
    result = subprocess.run(
        [str(ROOT / "pandora"), "--version"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},  # no venv on PATH: the host's python3
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"pandora {__version__}"


# up and down, wired to fakes


PROJECT = project.Project(
    main_worktree=Path("/p"), here=Path("/p"), key="p-1", state_dir=Path("/s")
)


class Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def calls(monkeypatch) -> list[tuple]:
    """Each up/down call with its arguments; the config is a stand-in."""
    recorded: list[tuple] = []
    monkeypatch.setattr(project, "locate", lambda cwd: PROJECT)
    monkeypatch.setattr(config, "load", lambda main_worktree, env: "CONFIG")

    def up(p, cfg, *, recreate, ask, say):
        recorded.append(("up", p, cfg, recreate, ask("Recreate?")))
        say("progress")

    def down(p, *, volumes, ask, say):
        recorded.append(("down", p, volumes, ask("Remove?")))

    def lifecycle(name):
        def run(p, *, ask, say):
            recorded.append((name, p, ask(f"{name}?")))

        monkeypatch.setattr(containers, name, run)

    monkeypatch.setattr(containers, "up", up)
    monkeypatch.setattr(containers, "down", down)
    lifecycle("start")
    lifecycle("stop")
    return recorded


@pytest.fixture
def no_tty(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))


def test_up_with_flags_and_progress_on_stderr(calls, no_tty, capsys):
    assert main(["up", "--recreate", "--force"]) == 0
    assert calls == [("up", PROJECT, "CONFIG", True, True)]
    out, err = capsys.readouterr()
    assert out == "" and "progress" in err


def test_down_with_volumes(calls, no_tty):
    assert main(["down", "-v", "--force"]) == 0
    assert main(["down", "--volumes", "--force"]) == 0
    assert main(["down"]) == 1  # the question, with no terminal
    assert calls == [("down", PROJECT, True, True)] * 2


def test_no_terminal_refuses_the_question_naming_force(calls, no_tty, capsys):
    assert main(["up"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("pandora: ") and "Recreate?" in err and "--force" in err
    assert calls == []


@pytest.mark.parametrize("answer, yes", [("y\n", True), ("YES\n", True), ("\n", False),
                                         ("n\n", False), ("", False)])  # fmt: skip
def test_question_on_a_terminal(calls, monkeypatch, capsys, answer, yes):
    monkeypatch.setattr("sys.stdin", Tty(answer))
    assert main(["up"]) == 0
    assert calls[0][-1] is yes
    assert "Recreate? [y/N] " in capsys.readouterr().err


def test_multiline_question_puts_the_prompt_on_its_own_line():
    stderr = io.StringIO()
    ask = cli.asker(force=False, stdin=Tty("y\n"), stderr=stderr)
    assert ask("Stop these?\n  a\n  b\n")
    assert stderr.getvalue() == "Stop these?\n  a\n  b\n[y/N] "


def test_error_prints_pandora_message_and_exits_1(calls, monkeypatch, capsys):
    def fail(cwd):
        raise Error("not in a git repo")

    monkeypatch.setattr(project, "locate", fail)
    assert main(["up"]) == 1
    assert capsys.readouterr().err == "pandora: not in a git repo\n"


@pytest.mark.parametrize("argv", [["up", "-v"], ["down", "--recreate"], ["nope"]])
def test_unknown_arguments_are_argparse_errors(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("command", ["start", "stop"])
def test_start_and_stop(calls, no_tty, command):
    assert main([command, "--force"]) == 0
    assert calls == [(command, PROJECT, True)]


def test_restart_is_stop_then_start(calls, no_tty):
    assert main(["restart", "--force"]) == 0
    assert calls == [("stop", PROJECT, True), ("start", PROJECT, True)]
