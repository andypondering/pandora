"""Tests for the CLI: parsing, dispatch to up/down, errors, questions; the ./pandora wrapper."""

import contextlib
import io
import json
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from pandora import (
    Error,
    __version__,
    activity,
    agents,
    cli,
    clone,
    config,
    containers,
    docker,
    forward,
    images,
    move,
    passthrough,
    project,
    session,
)
from pandora.agents import Agent
from pandora.cli import main
from pandora.config import AgentSettings, Config
from pandora.project import RepoEntry
from pandora.clone import workspace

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
    """A stdin that says it is a terminal; its text answers the questions."""
    def isatty(self) -> bool:
        return True


class Worktree:
    """The -W checks the CLI ran (their commands); answer: check_worktree's result (no:
    it asks); note: worktree_note's."""

    def __init__(self) -> None:
        self.checks: list[str] = []
        self.answer = True
        self.note: str | None = None


@pytest.fixture(autouse=True)
def worktree(monkeypatch) -> Worktree:
    """Fake the worktree check and note for every test; set the returned Worktree's fields."""
    w = Worktree()

    def check(p, command, ask, say):
        w.checks.append(command)
        return w.answer if w.answer else ask("go on?")

    monkeypatch.setattr(containers, "check_worktree", check)
    monkeypatch.setattr(containers, "worktree_note", lambda p: w.note)
    return w


@pytest.fixture
def logged(monkeypatch) -> list[tuple[str, str]]:
    """Each activity log write: (source, message)."""
    writes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        activity, "write", lambda p, source, message: writes.append((source, message))
    )
    return writes


STANDIN = config.Config(post_start=("make dev",))  # the loaded config


@pytest.fixture
def calls(monkeypatch, logged) -> list[tuple]:
    """Each up/down call with its arguments; the config is a stand-in."""
    recorded: list[tuple] = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False, instance=None: PROJECT)
    monkeypatch.setattr(config, "load", lambda main_worktree, env, instance=None: STANDIN)

    def up(p, cfg, *, recreate, ask, say):
        recorded.append(("up", p, cfg, recreate, ask("Recreate?")))
        say("progress")

    def down(p, *, volumes, ask, say):
        recorded.append(("down", p, volumes, ask("Remove?")))

    def lifecycle(name):
        def run(p, *, say, **kw):
            recorded.append((name, p, *kw.values()))

        monkeypatch.setattr(containers, name, run)

    def reload_firewall(p, cfg, *, say):
        recorded.append(("reload_firewall", p, cfg))

    monkeypatch.setattr(containers, "up", up)
    monkeypatch.setattr(containers, "down", down)
    monkeypatch.setattr(containers, "reload_firewall", reload_firewall)
    lifecycle("start")
    lifecycle("stop")
    return recorded


@pytest.fixture
def no_tty(monkeypatch):
    """stdin is empty and no terminal: the CLI can't ask."""
    monkeypatch.setattr("sys.stdin", io.StringIO(""))


def test_up_with_flags_and_progress_on_stderr_and_logged(calls, logged, no_tty, capsys):
    assert main(["up", "--recreate", "--force"]) == 0
    assert calls == [("up", PROJECT, STANDIN, True, True)]
    out, err = capsys.readouterr()
    assert out == "" and "progress" in err
    assert logged == [("up", "progress")]


@pytest.mark.parametrize("recreate", ["--recreate", "--force-recreate"])
@pytest.mark.parametrize("force", ["--force", "-f", "--yes", "-y"])
def test_up_flag_aliases(calls, no_tty, recreate, force):
    assert main(["up", recreate, force]) == 0
    assert main(["up", "--recreate"]) == 1  # the question, with no terminal
    assert calls == [("up", PROJECT, STANDIN, True, True)]


@pytest.mark.parametrize("detach", ["-d", "--detach"])
def test_up_detach_is_accepted_and_changes_nothing(calls, no_tty, detach):
    assert main(["up", detach, "--force"]) == 0
    assert calls == [("up", PROJECT, STANDIN, False, True)]


@pytest.mark.parametrize("force", ["--force", "-f", "--yes", "-y"])
def test_down_force_aliases(calls, no_tty, force):
    assert main(["down", "-v", force]) == 0
    assert calls == [("down", PROJECT, True, True)]


@pytest.mark.parametrize("force", ["--force", "--yes", "-y"])
def test_global_force_aliases(calls, no_tty, force):
    assert main([force, "down", "-v"]) == 0
    assert calls == [("down", PROJECT, True, True)]


def test_no_global_f_since_logs_f_follows(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["-f", "down"])
    assert exc.value.code == 2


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
    def fail(cwd, worktree=False):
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
def test_start_and_stop_ask_nothing(calls, no_tty, command):
    assert main([command]) == 0
    assert calls[0][:2] == (command, PROJECT)


@pytest.mark.parametrize("command", ["start", "stop", "restart"])
def test_start_stop_restart_take_no_force(command, capsys):
    with pytest.raises(SystemExit) as exc:
        main([command, "--force"])
    assert exc.value.code == 2


@pytest.mark.parametrize("group", ["firewall", "fw"])
def test_firewall_reload(calls, no_tty, group):
    assert main([group, "reload"]) == 0
    assert calls == [("reload_firewall", PROJECT, STANDIN)]


def test_firewall_without_a_subcommand_prints_its_help(capsys):
    assert main(["fw"]) == 0
    assert "reload" in capsys.readouterr().out


def test_restart_is_stop_then_start(calls, no_tty):
    assert main(["restart"]) == 0
    assert calls == [("stop", PROJECT), ("start", PROJECT, ("make dev",))]


# the agent command

AGENT = Agent(
    name="fake", command="fake-cli", skip_permissions=("--yolo",), env={}, volumes={},
    allowlist=(),
)  # fmt: skip


class AgentRun(list):
    """The docker argvs the agent command ran as its child; exit_code is the child's;
    limits: the session's; forwarded: each forwarding's (firewall, ports, keyword names)."""

    exit_code = 0
    limits: dict = {}

    def __init__(self):
        super().__init__()
        self.forwarded: list[tuple] = []


@pytest.fixture
def agent_run(calls, monkeypatch) -> AgentRun:
    """The agent command's children, each run inside a session (recorded in calls);
    agent `fake` installed."""
    run = AgentRun()
    monkeypatch.setattr(agents, "names", lambda: ("fake",))
    monkeypatch.setattr(agents, "load", lambda name: AGENT)
    monkeypatch.setattr(config, "load", lambda main_worktree, env, instance=None: CONFIG)

    def ensure_running(p, cfg, *, say):
        calls.append(("ensure_running", p))

    monkeypatch.setattr(containers, "ensure_running", ensure_running)
    monkeypatch.setattr(
        containers, "check_installed", lambda p, name: calls.append(("installed", name))
    )

    @contextlib.contextmanager
    def serving(p, **limits):
        calls.append(("serving", p))
        run.limits = limits
        try:
            yield p.state_dir / "origin" / "1.sock"
        finally:
            calls.append(("served", p))

    @contextlib.contextmanager
    def forwarding(firewall, ports, **kwargs):
        run.forwarded.append((firewall, tuple(ports), sorted(kwargs)))
        yield

    def run_child(argv):
        calls.append(("child",))
        run.append(argv)
        return run.exit_code

    monkeypatch.setattr(session, "serving", serving)
    monkeypatch.setattr(forward, "forwarding", forwarding)
    monkeypatch.setattr(docker, "run_child", run_child)
    return run


CONFIG = config.Config(agents_settings={"fake": AgentSettings(skip_permissions=True)})


def test_agent_command_serves_with_the_configs_session_limits(agent_run, monkeypatch):
    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    cfg = config.Config(session_request_timeout=3)
    monkeypatch.setattr(config, "load", lambda main_worktree, env, instance=None: cfg)
    assert main(["fake"]) == 0
    assert agent_run.limits.pop("say") is cli._say  # the exit's wait is told
    assert agent_run.limits == {
        "request_timeout": 3, "max_connections": 32,
        "push_fetch_timeout": 10, "stop_grace_period": 2,
    }  # fmt: skip


def test_agent_command_forwards_the_configs_ports(agent_run, monkeypatch):
    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    ports = (config.Port("127.0.0.1", 3000, 3000),)
    cfg = config.Config(ports=ports, session_max_connections=4)
    monkeypatch.setattr(config, "load", lambda main_worktree, env, instance=None: cfg)
    assert main(["fake"]) == 0
    assert agent_run.forwarded == [
        (PROJECT.firewall, ports, ["log", "max_connections", "stop_grace_period"])
    ]


def test_agent_command_passes_every_word_after_the_name(agent_run, calls, monkeypatch):
    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    argv = ["fake", "--help", "-e", "x", "--", "up"]
    assert main(argv) == 0
    assert calls == [
        ("ensure_running", PROJECT), ("installed", "fake"),
        ("serving", PROJECT), ("child",), ("served", PROJECT),
    ]  # fmt: skip
    assert agent_run == [[
        "docker", "exec", "-i", "-t", "-u", "agent", "-w", workspace(PROJECT),
        PROJECT.container, "fake-cli", "--yolo", "--help", "-e", "x", "--", "up",
    ]]  # fmt: skip


def test_agent_command_exits_with_the_agents_code(agent_run, logged, monkeypatch):
    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    agent_run.exit_code = 3
    assert main(["fake"]) == 3
    assert logged == [("fake", "session_started"), ("fake", "session_ended exit=3")]


def test_agent_command_ends_the_session_when_the_child_fails(
    agent_run, calls, logged, monkeypatch
):
    def boom(argv):
        raise Error("cannot run docker")

    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    monkeypatch.setattr(docker, "run_child", boom)
    assert main(["fake"]) == 125  # Pandora's own failure, as docker's
    assert calls[-1] == ("served", PROJECT)
    assert logged[-1] == ("fake", 'session_failed error="cannot run docker"')


@pytest.mark.parametrize("argv", [["-e", "A=1", "fake"], ["--env-file", "f", "fake"]])
def test_per_run_env_is_execs_not_global(agent_run, argv):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_exec_of_an_agent_adds_its_flags_and_serves_origin(
    agent_run, calls, logged, monkeypatch
):
    monkeypatch.setattr("sys.stdin", Tty(""))
    monkeypatch.setattr(containers, "installed_names", lambda p: ["fake"])
    assert main(["exec", "-e", "A=1", "fake-cli", "x"]) == 0
    # no worktree question, no start: exec needs the running container, as docker's
    assert calls == [("serving", PROJECT), ("child",), ("served", PROJECT)]
    assert agent_run == [[
        "docker", "exec", "-i", "-t", "-u", "agent", "-w", workspace(PROJECT),
        "-e", "A=1", PROJECT.container, "fake-cli", "--yolo", "x",
    ]]  # fmt: skip
    assert logged == [("fake", "session_started"), ("fake", "session_ended exit=0")]


@pytest.mark.parametrize("installed", [[], None])  # None: the container doesn't run
def test_exec_of_an_agent_not_installed_is_plain(agent_run, monkeypatch, installed):
    def names(p):
        if installed is None:
            raise Error("container is not running")
        return installed

    monkeypatch.setattr(containers, "installed_names", names)
    assert main(["exec", "fake-cli", "x"]) == 0
    assert agent_run[0][-2:] == ["fake-cli", "x"]


def test_exec_of_any_command_serves_origin(agent_run, calls, logged, monkeypatch):
    agent_run.exit_code = 4
    assert main(["exec", "-u", "root", "id", "-u"]) == 4
    assert calls == [("serving", PROJECT), ("child",), ("served", PROJECT)]
    assert agent_run == [[
        "docker", "exec", "-i", "-u", "agent", "-w", workspace(PROJECT),
        "-u", "root", PROJECT.container, "id", "-u",
    ]]  # fmt: skip
    assert logged == [
        ("exec", 'session_started cmd="-u root id -u"'), ("exec", "session_ended exit=4")
    ]  # fmt: skip


def test_a_command_wins_over_an_agent_of_its_name(monkeypatch, calls):
    monkeypatch.setattr(agents, "names", lambda: ("stop", "fake"))
    assert cli.build_parser().parse_args(["stop"]).run is cli._stop
    assert cli.build_parser().parse_args(["fake"]).run is cli._agent


def test_no_shipped_agent_is_named_as_a_command():
    for name in agents.names():
        assert cli.build_parser().parse_args([name]).run is cli._agent


def test_ctrl_c_exits_130_without_a_traceback(monkeypatch, capsys):
    def interrupted(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_down", interrupted)
    assert main(["down"]) == 130
    assert capsys.readouterr().err == ""


# Docker pass-through, build, config


@pytest.fixture
def replaced(monkeypatch, no_tty) -> list[list[str]]:
    """The docker argv each command replaces Pandora with."""
    argvs: list[list[str]] = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False: PROJECT)
    monkeypatch.setattr(docker, "replace", argvs.append)
    return argvs


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["top"], ["docker", "top", PROJECT.container]),
        (["ps", "-a", "--format", "{{.Names}}"], ["docker", "ps", "--filter",
         f"label=pandora.project={PROJECT.main_worktree}",
         "--filter", f"name=^/{PROJECT.container}$",
         "--filter", f"name=^/{PROJECT.firewall}$", "-a", "--format", "{{.Names}}"]),
    ],
)  # fmt: skip
def test_passthrough_commands(replaced, logged, argv, expected):
    assert main(argv) == 0
    assert replaced == [expected]


@pytest.mark.parametrize("argv", [["exec", "id"], ["cp", "a", ":b"], ["top"], ["ps"]])
def test_passthrough_commands_fail_with_125_on_pandoras_own_error(
    monkeypatch, capsys, argv
):
    def outside(cwd, worktree=False):
        raise Error("not in a git repo")

    monkeypatch.setattr(project, "locate", outside)
    assert main(argv) == 125  # docker's code for its own failure: not the command's
    assert capsys.readouterr().err == "pandora: not in a git repo\n"


def test_cp_runs_as_child_and_logs_outcome(monkeypatch, logged, no_tty):
    got: list[list[str]] = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False: PROJECT)
    monkeypatch.setattr(docker, "run_child", lambda argv: got.append(argv) or 2)
    assert main(["cp", "a", ":/tmp/a"]) == 2
    assert got == [["docker", "cp", "-a", "a", f"{PROJECT.container}:/tmp/a"]]
    assert logged == [
        ("cp", 'started args="a :/tmp/a"'),
        ("cp", 'ended args="a :/tmp/a" exit=2'),
    ]


def test_mutating_command_failure_is_logged(monkeypatch, logged, no_tty):
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False, instance=None: PROJECT)
    monkeypatch.setattr(config, "load", lambda root, env, instance=None: STANDIN)

    def boom(p, *, say, post_start=()):
        raise Error("containers missing")

    monkeypatch.setattr(containers, "start", boom)
    assert main(["start"]) == 1
    assert logged == [("start", 'failed error="containers missing"')]


@pytest.mark.parametrize(
    "argv, no_cache", [(["build"], False), (["build", "--no-cache"], True)]
)
def test_build(replaced, logged, monkeypatch, argv, no_cache):
    from pandora import images

    built: list[tuple] = []
    monkeypatch.setattr(
        config, "load", lambda root, env, instance=None: Config(images_build=True)
    )
    monkeypatch.setattr(
        images,
        "ensure_base",
        lambda p, *, build, dockerfile=None: built.append(("base", p, build, dockerfile)),
    )

    def build_project(p, *, no_cache, dockerfile=None):
        built.append(("project", no_cache, dockerfile))
        return "img-uid"

    monkeypatch.setattr(images, "build_project", build_project)
    assert main(argv) == 0
    assert built == [("base", PROJECT, True, None), ("project", no_cache, None)]
    started = "started no_cache=true" if no_cache else "started"
    assert logged == [("build", started), ("build", "built image=img-uid")]


def test_a_failed_build_is_logged(replaced, logged, monkeypatch):
    from pandora import images

    monkeypatch.setattr(images, "ensure_base", lambda p, *, build, dockerfile=None: None)

    def build_project(p, *, no_cache, dockerfile=None):
        raise Error("docker build failed")

    monkeypatch.setattr(images, "build_project", build_project)
    assert main(["build"]) == 1
    assert logged == [("build", "started"), ("build", 'failed error="docker build failed"')]


def test_config_text():
    user = config.Config(
        allowlist=("github.com",),
        mounts=("type=bind,src=/a,dst=/a",),
        env=("A=1", "HOST"),
        symlinks=(("/a/rc", "/home/agent/.rc"),),
        agents_settings={"fake": AgentSettings(
            args=("--settings", "/a b.json"), mounts=("type=bind,src=/f,dst=/f",),
        )},
    )  # fmt: skip
    backend = RepoEntry(Path("../backend"), None, Path("/p/.pandora/config.toml"))
    project_cfg = config.Config(
        allowlist=("github.com",), denylist=("x.example",), repos=(backend,)
    )
    local = config.Config(
        git_name="Me", log_max_file=3, session_max_connections=4,
        session_stop_grace_period=5, ports=(config.Port("::1", 8080, 80),),
    )  # fmt: skip
    layers: list[tuple[config.Layer, Path, config.Config]] = [
        ("user", Path("/u/config.toml"), user),
        ("project", Path("/p/.pandora/config.toml"), project_cfg),
        ("local", Path("/p/.pandora/config.local.toml"), local),
    ]
    composed = ("base.example", "github.com", "!docs.github.com")
    repos = (
        project.Repo(PROJECT.main_worktree, PROJECT.dest, "pandora"),
        project.Repo(Path("/home/u/backend"), "backend", "pandora-proj"),
    )
    cfg = config.merge(c for _, _, c in layers)
    text = cli.config_text(PROJECT, layers, cfg, (AGENT,), composed, repos)
    lines = text.splitlines()
    assert f"project: {PROJECT.main_worktree}" in lines
    assert f"agent container: {PROJECT.container}" in lines
    assert f"firewall container: {PROJECT.firewall}" in lines
    assert "installed agents: fake" in lines
    assert not any(line.startswith("init") for line in lines)
    # each setting names the file it came from, the last that sets it
    assert "fake: skip_permissions = true (default)" in lines
    assert "fake: auth = project (default)" in lines
    assert "fake: args = --settings '/a b.json' (user)" in lines
    assert "firewall.check_hostnames: true (default)" in lines
    assert "nested_containers: false (default)" in lines
    assert "images.build: false (default)" in lines
    assert "git.name: Me (local)" in lines
    assert "git.email: from host git" in lines
    assert "log.max_size: 20m (default)" in lines
    assert "log.max_file: 3 (local)" in lines
    assert "session.request_timeout: 10 (default)" in lines
    assert "session.max_connections: 4 (local)" in lines
    assert "session.git_push_fetch_timeout: 10 (default)" in lines
    assert "session.stop_grace_period: 5 (local)" in lines
    assert f"log dir: {config.Config().log_dir_for(PROJECT.key)} (default)" in lines
    i = lines.index("allowlist (base, agents', config's):")
    assert lines[i + 1 : i + 4] == [
        "  base.example",  # not from a file
        "  github.com (user, project)",
        "denylist (taken out of the allowlist):",  # the carve-out isn't listed
    ]
    i = lines.index("denylist (taken out of the allowlist):")
    assert lines[i + 1] == "  x.example (project)"
    i = lines.index("env:")
    assert lines[i + 1 : i + 3] == ["  A=1 (user)", "  HOST (user)"]
    assert "env_file: -" in lines
    i = lines.index("ports (host -> the agent's port):")
    assert lines[i + 1] == "  [::1]:8080 -> 80 (local)"
    i = lines.index("mounts (config's, installed agents'):")
    assert lines[i + 1 : i + 3] == [
        "  type=bind,src=/a,dst=/a (user)",
        "  type=bind,src=/f,dst=/f (user)",  # [fake]'s
    ]
    i = lines.index("symlinks (config's, installed agents'):")
    assert lines[i + 1] == "  /home/agent/.rc -> /a/rc (user)"
    i = lines.index(f"clones (volume {PROJECT.volume}):")
    assert lines[i + 1 : i + 3] == [
        f"  {workspace(PROJECT)}: {PROJECT.main_worktree}",
        "  /workspaces/backend: /home/u/backend (project)",
    ]


def test_config_text_names_the_file_that_sets_agent_auth():
    cfg = config.Config(agents_settings={"fake": config.AgentSettings(auth="shared")})
    lines = cli.config_text(
        PROJECT, [("user", Path("/u"), cfg)], cfg, (AGENT,), (), ()
    ).splitlines()
    assert "fake: auth = shared (user)" in lines


def test_config_text_names_the_file_that_sets_dest():
    layers: list[tuple[config.Layer, Path, config.Config]] = [
        ("local", Path("/p/.pandora/config.local.toml"), config.Config(dest="old")),
    ]
    repos = (project.Repo(PROJECT.main_worktree, "old", "pandora"),)
    cfg = config.Config(dest="old")
    lines = cli.config_text(PROJECT, layers, cfg, (AGENT,), (), repos).splitlines()
    i = lines.index(f"clones (volume {PROJECT.volume}):")
    assert lines[i + 1] == f"  /workspaces/old: {PROJECT.main_worktree} (local)"


def test_config_text_before_a_build():
    text = cli.config_text(PROJECT, (), config.Config(), None, (), ())
    assert (
        "installed agents: unknown (the project image is not built)"
        in text.splitlines()
    )
    assert "denylist (taken out of the allowlist): -" in text.splitlines()
    assert "private_dns (may answer with private addresses): -" in text.splitlines()


def test_config_text_lists_private_dns_apart_from_the_allowlist():
    cfg = config.Config(allowlist=("corp.example.com",), private_dns=("corp.example.com",))
    allowlist = ("corp.example.com", "~corp.example.com")
    layers: list[tuple[config.Layer, Path, config.Config]] = [("project", Path("/c"), cfg)]
    lines = cli.config_text(PROJECT, layers, cfg, None, allowlist, ()).splitlines()
    i = lines.index("allowlist (base, agents', config's):")
    assert lines[i + 1 : i + 3] == [
        "  corp.example.com (project)",
        "denylist (taken out of the allowlist): -",
    ]
    i = lines.index("private_dns (may answer with private addresses):")
    assert lines[i + 1] == "  corp.example.com (project)"


def test_config_text_log_unlimited():
    cfg = config.Config(log_max_size="-1", log_max_file=2)
    text = cli.config_text(PROJECT, [("user", Path("/u"), cfg)], cfg, None, (), ())
    assert "log.max_size: -1, unlimited (user)" in text.splitlines()


def test_config_json():
    user = config.Config(
        allowlist=("github.com",),
        mounts=("type=bind,src=/a,dst=/a",),
        env=("A=1", "HOST"),
        symlinks=(("/a/rc", "/home/agent/.rc"),),
        agents_settings={"fake": AgentSettings(
            args=("--settings", "/a b.json"), mounts=("type=bind,src=/f,dst=/f",),
            allowlist=("fake.example",), auth="shared",
        )},
    )  # fmt: skip
    backend = RepoEntry(Path("/home/u/backend"), None, Path("/p/.pandora/config.toml"))
    project_cfg = config.Config(
        denylist=("x.example",), private_dns=("corp.example",), repos=(backend,)
    )
    local = config.Config(
        git_name="Me", log_max_file=3, check_hostnames=False,
        ports=(config.Port("::1", 8080, 80), config.Port("127.0.0.1", 5173, 5173)),
    )  # fmt: skip
    layers: list[tuple[config.Layer, Path, config.Config]] = [
        ("user", Path("/u/config.toml"), user),
        ("project", Path("/p/.pandora/config.toml"), project_cfg),
        ("local", Path("/p/.pandora/config.local.toml"), local),
    ]
    composed = ("base.example", "github.com", "!docs.github.com", "~corp.example")
    repos = (
        project.Repo(PROJECT.main_worktree, PROJECT.dest, "pandora"),
        project.Repo(Path("/home/u/backend"), "backend", "pandora-proj"),
    )
    cfg = config.merge(c for _, _, c in layers)
    out = cli.config_json(PROJECT, layers, cfg, (AGENT,), composed, repos)
    assert out == {
        "project": str(PROJECT.main_worktree),
        "instance": None,
        "config_root": str(PROJECT.config_root),
        "containers": {"agent": PROJECT.container, "firewall": PROJECT.firewall},
        "image": PROJECT.image,
        "volume": PROJECT.volume,
        "clones": [
            {"path": workspace(PROJECT), "host": str(PROJECT.main_worktree)},
            {"path": "/workspaces/backend", "host": "/home/u/backend"},
        ],
        "installed_agents": ["fake"],
        "allowlist": ["base.example", "github.com"],
        "files": [
            {"layer": "user", "path": "/u/config.toml"},
            {"layer": "project", "path": "/p/.pandora/config.toml"},
            {"layer": "local", "path": "/p/.pandora/config.local.toml"},
        ],
        "config": {
            "firewall": {
                "allowlist": ["github.com"],
                "denylist": ["x.example"],
                "check_hostnames": False,
                "private_dns": ["corp.example"],
            },
            "mounts": ["type=bind,src=/a,dst=/a"],
            "symlinks": ["/a/rc:/home/agent/.rc"],
            "repos": ["/home/u/backend"],
            "dest": PROJECT.dest,
            "instance": None,
            "env": ["A=1", "HOST"],
            "env_file": [],
            "nested_containers": False,
            "ports": ["[::1]:8080:80", "127.0.0.1:5173:5173"],
            "post_start": [],
            "images": {
                "build": False,
                "dockerfile": "/p/.pandora/Dockerfile",
            },
            "git": {"name": "Me", "email": None},
            "log": {
                "dir": str(project.state_home()),
                "max_size": "20m",
                "max_file": 3,
            },
            "session": {
                "request_timeout": 10,
                "max_connections": 32,
                "git_push_fetch_timeout": 10,
                "stop_grace_period": 2,
            },
            "fake": {
                "skip_permissions": True,
                "auth": "shared",
                "args": ["--settings", "/a b.json"],
                "mounts": ["type=bind,src=/f,dst=/f"],
                "symlinks": [],
                "firewall": {"allowlist": ["fake.example"]},
            },
        },
    }


def test_config_json_before_a_build():
    out = cli.config_json(PROJECT, (), config.Config(), None, (), ())
    assert out["installed_agents"] is None
    assert set(agents.names()) <= set(out["config"])  # every agent's table


def test_config_json_repos_entry_keeps_its_dest():
    entry = RepoEntry(Path("/home/u/shared"), "libs/shared", Path("/c"))
    cfg = config.Config(repos=(entry,))
    out = cli.config_json(PROJECT, (), cfg, (), (), ())
    assert out["config"]["repos"] == ["/home/u/shared:libs/shared"]


def _without_nulls(d: dict) -> dict:
    return {
        k: _without_nulls(v) if isinstance(v, dict) else v
        for k, v in d.items()
        if v is not None
    }


def test_config_toml_reads_back_as_the_json_config():
    user = config.Config(
        allowlist=("github.com",), env=('Q="x" \\ \x7f é',), git_name="Me",
        agents_settings={"fake": AgentSettings(args=("--x",), allowlist=("f.example",))},
    )  # fmt: skip
    layers = [("user", Path("/u/config.toml"), user)]
    text = cli.config_toml(PROJECT, user, (AGENT,))
    keys = cli.config_json(PROJECT, layers, user, (AGENT,), (), ())["config"]
    assert tomllib.loads(text) == _without_nulls(keys)
    lines = text.splitlines()
    assert "firewall.allowlist = [\"github.com\"]" in lines
    assert "# git.email: host git's user.email" in lines
    assert "# instance: none (default instance)" in lines
    assert lines[lines.index("[fake]") + 1 :][-1] == 'firewall.allowlist = ["f.example"]'


def test_config_toml_lists_every_agent_before_a_build():
    tables = [ln for ln in cli.config_toml(PROJECT, config.Config(), None).splitlines()
              if ln.startswith("[")]  # fmt: skip
    assert tables == [f"[{n}]" for n in agents.names()]


def test_config_format_toml_prints_toml(monkeypatch, capsys):
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False, instance=None: PROJECT)
    monkeypatch.setattr(clone, "check_owner", lambda p: None)
    monkeypatch.setattr(containers, "worktree_note", lambda p: None)
    monkeypatch.setattr(config, "load_layers", lambda root, env, instance=None: [])
    monkeypatch.setattr(docker, "inspect_image", lambda image: None)
    monkeypatch.setattr(project, "resolve_repos", lambda p, repos, dest: ())
    assert main(["config", "--format", "toml"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"#:schema {config.SCHEMA_URL}\n")
    assert tomllib.loads(out)["dest"] == PROJECT.dest


def _defaults(monkeypatch, capsys, *args: str) -> str:
    def no_project(*a, **kw):
        raise Error("not in a repo")

    monkeypatch.setattr(project, "locate", no_project)
    monkeypatch.setattr(config, "load_layers", no_project)
    assert main(["-W", "config", "--defaults", *args]) == 0
    return capsys.readouterr().out


def _documented_defaults() -> dict[str, str]:
    text = (Path(__file__).parents[1] / "docs" / "reference" / "config.md").read_text()
    table = text.split("## Quick reference", 1)[1].split("\n## ", 1)[0]
    rows = re.finditer(r"^\| `([^`]+)` \| [^|]+ \| ([^|]+) \|", table, re.MULTILINE)
    return {m[1]: m[2].strip() for m in rows}


def test_config_defaults_toml_has_every_key_with_the_documented_default(
    monkeypatch, capsys
):
    out = _defaults(monkeypatch, capsys, "--format", "toml")
    lines = out.splitlines()
    assert lines[0] == f"#:schema {config.SCHEMA_URL}"
    assert lines[1].startswith("# Pandora's defaults.")
    assert lines[-1] == (
        "# [instances.<name>]: any key above except instance and instances; "
        "unset keys fall back to the values above"
    )
    shown = {}
    for k, v in tomllib.loads(out).items():
        if k in agents.names():
            k = "<agent>"
        for name, value in cli._flat({k: v}):
            shown[name] = f"`{cli._toml_value(value)}`"
    for line in lines:
        if m := re.fullmatch(r"# ([a-z_.]+): (.+)", line):
            shown[m[1]] = m[2]
    assert set(tomllib.loads(out)) >= set(agents.names())
    documented = _documented_defaults()
    del documented["instances.<name>.<key>"]
    assert {k: v.replace("`", "") for k, v in shown.items()} == {
        k: v.replace("`", "") for k, v in documented.items()
    }


def test_config_defaults_toml_says_what_each_agent_adds(monkeypatch, capsys):
    lines = _defaults(monkeypatch, capsys, "--format", "toml").splitlines()
    claude = lines[lines.index("[claude]") :]
    claude = claude[: claude.index("")]
    assert "# claude adds: domains api.anthropic.com platform.claude.com" in claude
    assert "# claude adds: volumes at /home/agent/.claude" in claude
    assert (
        '# codex adds with auth = "shared": links /home/agent/.codex/auth.json'
        " to a sign-in store shared across projects"
    ) in lines


def test_config_defaults_text(monkeypatch, capsys):
    lines = _defaults(monkeypatch, capsys).splitlines()
    assert "firewall.allowlist: -" in lines
    assert "firewall.check_hostnames: true" in lines
    assert "log.max_size: 20m" in lines
    assert "git.name: host git's user.name" in lines
    assert "claude.auth: project" in lines
    assert "claude adds: volumes at /home/agent/.claude" in lines
    assert lines[-1].startswith("instances.<name>: any key above except")


def test_config_defaults_json(monkeypatch, capsys):
    out = json.loads(_defaults(monkeypatch, capsys, "--format", "json"))
    assert out["instance"] is None and out["git"] == {"name": None, "email": None}
    assert out["log"]["max_file"] == 5
    assert out["claude"]["skip_permissions"] is True
    assert set(agents.names()) <= set(out)


def test_config_format_json_prints_indented_json(monkeypatch, capsys):
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False, instance=None: PROJECT)
    monkeypatch.setattr(clone, "check_owner", lambda p: None)
    monkeypatch.setattr(containers, "worktree_note", lambda p: None)
    monkeypatch.setattr(config, "load_layers", lambda root, env, instance=None: [])
    monkeypatch.setattr(docker, "inspect_image", lambda image: None)
    monkeypatch.setattr(project, "resolve_repos", lambda p, repos, dest: ())
    assert main(["config", "--format", "json"]) == 0
    out = capsys.readouterr().out
    assert out.startswith('{\n  "project": ')
    assert json.loads(out)["installed_agents"] is None


# init


@pytest.fixture
def fresh(tmp_path, monkeypatch) -> tuple[Path, dict[str, str]]:
    """A new repo with an isolated git config, and an env with no user config yet."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "host-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    return main, {"HOME": str(tmp_path), "PANDORA_CONFIG_DIR": str(tmp_path / "m")}


def run_init(main: Path, env: dict[str, str]) -> list[str]:
    """Run init's file writing for the repo `main`: what it said."""
    said: list[str] = []
    cli.init_files(main, env, said.append)
    return said


def test_init_writes_every_file(fresh):
    main, env = fresh
    user = Path(env["PANDORA_CONFIG_DIR"]) / "config.toml"
    said = run_init(main, env)
    assert user.read_text() == config.user_template(env)
    pandora = main / ".pandora"
    dockerfile = (pandora / "Dockerfile").read_text()
    assert dockerfile.startswith(f"FROM {images.DEFAULT_TAG}\n")
    assert "\nRUN " not in dockerfile  # every agent line commented
    assert (pandora / "config.toml").read_text() == config.project_template()
    assert not (pandora / "config.local.toml").exists()  # yours to create
    assert (pandora / ".gitignore").read_text() == "config.local.toml\n"
    assert said == [
        f"wrote your Pandora user config {user}",
        f"wrote {pandora / 'Dockerfile'} (uncomment an agent's line, then pandora up)",
        *(f"wrote {pandora / n}"
          for n in ("config.toml", ".gitignore")),
    ]  # fmt: skip


def test_init_result_loads(fresh):
    main, env = fresh
    run_init(main, env)
    # the local file is gitignored; the user file holds the log dir, written out
    assert config.load(main, env) == config.Config(log_dir=project.state_home())


def test_init_ignores_the_user_config(fresh):
    main, env = fresh
    user = Path(env["PANDORA_CONFIG_DIR"])
    user.mkdir()
    (user / "config.toml").write_text("nope = 1")  # init no longer reads it
    said = run_init(main, env)
    assert (main / ".pandora" / "Dockerfile").exists()
    assert not any("user config" in s for s in said)  # an existing one goes unnamed


def test_init_skips_existing_files(fresh):
    main, env = fresh
    (main / ".pandora").mkdir()
    (main / ".pandora" / "Dockerfile").write_text("FROM mine\n")
    said = run_init(main, env)
    assert (main / ".pandora" / "Dockerfile").read_text() == "FROM mine\n"
    assert f"skipped {main / '.pandora' / 'Dockerfile'} (exists)" in said


def test_init_command(monkeypatch, capsys):
    got = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False: PROJECT)
    monkeypatch.setattr(cli, "init_files", lambda main, env, say: got.append(main))
    assert main(["init"]) == 0
    assert got == [PROJECT.main_worktree]


ROWS = [
    containers.Listed("a", "running(2)", "/r/a", "/r/wt"),
    containers.Listed("project-with-a-long-name", "volumes(1)", "/s/x", instance="codex"),
]


def test_ls_table_aligns_as_compose():
    # compose's tabwriter: columns at least 20 wide, 3 spaces after the widest cell
    assert cli.ls_text(ROWS, quiet=False, fmt="table") == (
        "NAME                       INSTANCE            STATUS              DIRECTORY\n"
        "a                          -                   running(2)          /r/a (config from /r/wt)\n"
        "project-with-a-long-name   codex               volumes(1)          /s/x\n"
    )


def test_ls_json_and_quiet():
    assert cli.ls_text(ROWS[:1], quiet=False, fmt="json") == (
        '[{"Name":"a","Instance":null,"Status":"running(2)","Directory":"/r/a","Worktree":"/r/wt"}]\n'
    )
    assert '"Instance":"codex"' in cli.ls_text(ROWS[1:], quiet=False, fmt="json")
    assert '"Worktree":""' in cli.ls_text(ROWS[1:], quiet=False, fmt="json")
    assert cli.ls_text([], quiet=False, fmt="json") == "[]\n"
    assert cli.ls_text(ROWS, quiet=True, fmt="json") == "/r/a\n/s/x\n"


def test_ls_command(monkeypatch, capsys):
    got = {}

    def list_projects(*, all):
        got["all"] = all
        return ROWS[:1]

    monkeypatch.setattr(containers, "list_projects", list_projects)
    monkeypatch.setattr(
        project, "locate", lambda cwd, worktree=False: pytest.fail("needs no project")
    )
    assert main(["ls", "-a", "-q"]) == 0
    assert got == {"all": True}
    assert capsys.readouterr().out == "/r/a\n"


@pytest.fixture
def shown(monkeypatch, no_tty) -> list[tuple]:
    """Each passthrough.show call: (log dir, source, follow, lines, opts); the firewall
    running unless set; the config's log.dir /logs."""
    calls: list[tuple] = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False: PROJECT)
    monkeypatch.setattr(
        passthrough, "show",
        lambda p, log_dir, *, source, follow, lines, **opts: calls.append(
            (log_dir, source, follow, lines, opts)
        ),
    )  # fmt: skip
    monkeypatch.setattr(
        config, "load", lambda main_worktree, env, instance=None: config.Config(log_dir=Path("/logs"))
    )
    monkeypatch.setattr(
        docker, "inspect_container", lambda name: {"State": {"Running": True}}
    )
    return calls


@pytest.mark.parametrize(
    "argv, shows",
    [
        (["logs", "-f", "-n", "5"], (None, True, 5)),
        (["logs", "pandora"], ("pandora", False, None)),
        (["logs", "firewall", "-f"], ("firewall", True, None)),
        (["fw", "logs", "--tail", "5"], ("firewall", False, 5)),
        (["logs", "--tail", "all"], (None, False, None)),
        (["firewall", "logs"], ("firewall", False, None)),
    ],
)
def test_logs(shown, capsys, argv, shows):
    assert main(argv) == 0
    assert shown == [
        (
            Path("/logs") / PROJECT.key, *shows,
            {"since": None, "until": None, "no_log_prefix": False,
             "blocked": False, "summary": False, "fmt": "text"},
        )
    ]  # fmt: skip
    assert capsys.readouterr().err == ""


def test_logs_passes_filter_and_output_flags(shown, monkeypatch):
    monkeypatch.setattr("time.time", lambda: 1700000000.0)
    assert main([
        "logs", "--since", "10m", "--until", "1700000000",
        "--no-log-prefix", "--blocked", "--format", "json",
    ]) == 0  # fmt: skip
    assert shown == [
        (
            Path("/logs") / PROJECT.key, None, False, None,
            {"since": 1700000000.0 - 600, "until": 1700000000.0,
             "no_log_prefix": True, "blocked": True, "summary": False, "fmt": "json"},
        )
    ]  # fmt: skip
    assert main(["fw", "logs", "--summary", "--blocked"]) == 0
    assert shown[-1][4]["summary"] is True and shown[-1][1] == "firewall"


@pytest.mark.parametrize(
    "argv, msg",
    [
        (["logs", "--follow", "--summary"], "cannot combine --follow with --summary"),
        (["logs", "--summary", "--format", "json"], "cannot combine --summary with --format json"),
        (["logs", "--since", "10m", "--until", "20m"], "--since must not be after --until"),
        (["logs", "--since", "bad"], "invalid time"),
    ],
)
def test_logs_rejects_invalid_flag_combinations(shown, capsys, argv, msg):
    assert main(argv) == 1
    assert msg in capsys.readouterr().err
    assert shown == []


def test_logs_has_no_timestamps_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["logs", "-t"])
    assert exc.value.code == 2


@pytest.mark.parametrize("state", [None, {"State": {"Running": False}}])
@pytest.mark.parametrize("source", [[], ["firewall"]])
def test_logs_without_a_running_firewall_says_so(
    shown, monkeypatch, capsys, state, source
):
    monkeypatch.setattr(docker, "inspect_container", lambda name: state)
    assert main(["logs", *source]) == 0
    assert shown[0][:4] == (Path("/logs") / PROJECT.key, (source or [None])[0], False, None)
    assert "the firewall is not running" in capsys.readouterr().err


def test_logs_pandora_needs_no_firewall(shown, monkeypatch, capsys):
    monkeypatch.setattr(docker, "inspect_container", lambda name: None)
    assert main(["logs", "pandora"]) == 0
    assert capsys.readouterr().err == ""


# -W and the global --force


@pytest.fixture
def located(calls, monkeypatch) -> list[bool]:
    """Each locate call's worktree argument."""
    got: list[bool] = []

    def locate(cwd, worktree=False):
        got.append(worktree)
        return PROJECT

    monkeypatch.setattr(project, "locate", locate)
    return got


@pytest.mark.parametrize(
    "argv", [["-W", "up", "--force"], ["--worktree", "fw", "reload"], ["-W", "stop"]]
)
def test_w_locates_with_the_worktree(located, no_tty, argv):
    assert main(argv) == 0
    assert located == [True]


def test_a_key_of_another_repo_is_refused(calls, monkeypatch, tmp_path, capsys):
    other = project.Project(Path("/q"), Path("/q"), PROJECT.key, tmp_path)
    clone.save_repos(other, (clone.primary(other),))
    mine = project.Project(PROJECT.main_worktree, PROJECT.here, PROJECT.key, tmp_path)
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False: mine)
    assert main(["stop"]) == 1
    assert "belongs to /q, not /p" in capsys.readouterr().err
    assert calls == []


def test_without_w_locates_the_main_worktree(located, no_tty):
    assert main(["stop"]) == 0
    assert located == [False]


@pytest.mark.parametrize(
    "argv",
    [["--force", "up"], ["up", "--force"], ["--force", "down", "-v"],
     ["-W", "--force", "up"]],
)  # fmt: skip
def test_global_force_answers_as_the_commands_own(calls, no_tty, argv):
    assert main(argv) == 0
    assert calls[0][-1] is True


def test_up_without_force_still_asks(calls, no_tty):
    assert main(["up"]) == 1  # the question, with no terminal


def test_agent_command_checks_the_worktree_first(agent_run, calls, worktree, no_tty):
    assert main(["--force", "fake"]) == 0
    assert worktree.checks == ["fake"]
    worktree.answer = False
    assert main(["fake"]) == 125  # no terminal: the question is refused
    assert len(agent_run) == 1


def test_agent_command_stops_on_no(agent_run, calls, worktree, monkeypatch):
    worktree.answer = False
    monkeypatch.setattr(containers, "check_worktree", lambda p, c, ask, say: False)
    assert main(["fake"]) == 125
    assert agent_run == [] and calls == []


def test_fw_reload_checks_the_worktree_first(calls, worktree, monkeypatch):
    monkeypatch.setattr(containers, "check_worktree", lambda p, c, ask, say: c == "x")
    assert main(["fw", "reload"]) == 1
    assert calls == []


def test_fw_reload_names_itself_in_the_check(calls, worktree, no_tty):
    assert main(["fw", "reload"]) == 0
    assert worktree.checks == ["fw reload"]


def test_build_notes_the_containers_worktree(
    replaced, logged, worktree, monkeypatch, capsys
):
    from pandora import images

    monkeypatch.setattr(images, "ensure_base", lambda p, *, build, dockerfile=None: None)
    monkeypatch.setattr(images, "build_project", lambda p, *, no_cache, dockerfile=None: "img")
    worktree.note = "The containers run with the config of worktree /wt, not ..."
    assert main(["build"]) == 0
    assert worktree.note in capsys.readouterr().err


def test_config_text_says_where_the_config_comes_from():
    wt = project.Project(main_worktree=Path("/p"), here=Path("/wt"), key="p-1",
                         state_dir=Path("/s"), worktree=True)  # fmt: skip
    lines = cli.config_text(wt, (), config.Config(), (), (), ()).splitlines()
    assert lines[:2] == ["project: /p", "config from: /wt"]
    lines = cli.config_text(PROJECT, (), config.Config(), (), (), ()).splitlines()
    assert lines[1] == "config from: /p"


# repair: carry the project from its old path, or move its clone to the config's dest


@pytest.fixture
def relocations(monkeypatch, logged) -> list[tuple]:
    """repair's checks and relocations, recorded; a move is pending until one ran or while
    old and new differ."""
    done: list[tuple] = []
    monkeypatch.setattr(project, "locate", lambda cwd, worktree=False, instance=None: PROJECT)
    monkeypatch.setattr(config, "load", lambda root, env, instance=None: config.Config())
    monkeypatch.setattr(clone, "moved_from", lambda p: None)
    monkeypatch.setattr(clone, "moved_instances", lambda mw: [])
    monkeypatch.setattr(move, "instances_of", lambda mw: [None])
    monkeypatch.setattr(move, "pending", lambda old, new, cfg: old != new or done == [])
    monkeypatch.setattr(
        move, "check", lambda old, new, *, force: done.append(("check", old, force))
    )

    def relocate(old, new, cfg, *, say):
        done.append(("relocate", old.main_worktree, new, cfg))
        say("moved")

    monkeypatch.setattr(move, "relocate", relocate)
    return done


def test_repair_from_the_old_path_given(relocations, logged):
    assert main(["repair", "/old/p", "--force"]) == 0
    old = move.project_at(Path("/old/p"))
    assert relocations == [
        ("check", old, True), ("relocate", Path("/old/p"), PROJECT, config.Config())
    ]
    assert logged == [("repair", "moved")]  # after the move: the log dir moved with it


def test_repair_from_the_pandora_remote(relocations, monkeypatch):
    old = move.project_at(Path("/old/p"))
    monkeypatch.setattr(clone, "moved_instances", lambda mw: [old])
    assert main(["repair"]) == 0
    assert relocations[0] == ("check", old, False)


def test_repair_with_nothing_to_do(relocations, capsys):
    relocations.append(("done",))  # pending: no
    assert main(["repair"]) == 0
    assert "nothing to repair" in capsys.readouterr().err
    assert relocations == [("done",)]


def test_move_checks_moves_the_repo_then_relocates(relocations, monkeypatch, logged):
    monkeypatch.setattr(move, "move_repo", lambda a, b: relocations.append(("mv", a, b)))
    assert main(["mv", "/new/p"]) == 0
    new = move.project_at(Path("/new/p"))
    assert relocations[:2] == [("check", PROJECT, False), ("mv", Path("/p"), Path("/new/p"))]
    assert relocations[-1] == ("relocate", Path("/p"), new, config.Config())
    assert logged == [("move", "moved")]


def test_move_failing_after_the_mv_names_repair(relocations, monkeypatch, capsys):
    monkeypatch.setattr(move, "move_repo", lambda a, b: None)

    def fail(old, new, cfg, *, say):
        raise Error("copy failed")

    monkeypatch.setattr(move, "relocate", fail)
    assert main(["move", "/new/p", "--force"]) == 1
    assert "pandora repair" in capsys.readouterr().err


# named instances


def test_instance_selection_precedence(monkeypatch, capsys):
    got: list[str | None] = []

    def locate(cwd, worktree=False, instance=None):
        got.append(instance)
        return project.Project(
            Path("/p"), Path("/p"), project.project_key(Path("/p"), instance),
            Path("/s"), instance=instance,
        )

    monkeypatch.setattr(project, "locate", locate)
    monkeypatch.setattr(clone, "check_owner", lambda p: None)
    monkeypatch.setattr(containers, "stop", lambda p, *, say: None)
    monkeypatch.setattr(
        config,
        "load",
        lambda root, env, instance=None: Config(instance="from-cfg"),
    )

    # Config sets instance when CLI and env are unset
    assert main(["stop"]) == 0
    assert got == [None, "from-cfg"]
    got.clear()

    # Env overrides config
    monkeypatch.setenv("PANDORA_INSTANCE", "from-env")
    assert main(["stop"]) == 0
    assert got == ["from-env"]
    got.clear()

    # CLI --instance overrides env and config
    assert main(["--instance", "from-cli", "stop"]) == 0
    assert got == ["from-cli"]

    assert main(["--instance", "Bad.Name", "stop"]) == 1
    assert "invalid instance name" in capsys.readouterr().err


def test_config_text_and_json_with_instance_override():
    inst = project.Project(
        Path("/p"), Path("/p"), "p-codex-1", Path("/s"), instance="codex"
    )
    df = Path("/p/.pandora/Dockerfile.codex")
    base_repo = RepoEntry(Path("/home/u/lib"), None, Path("/p/.pandora/config.toml"))
    inst_repo = RepoEntry(Path("/home/u/extra"), None, Path("/p/.pandora/config.toml"))
    base_cfg = Config(allowlist=("github.com",), repos=(base_repo,))
    inst_cfg = Config(
        images_dockerfile=df, allowlist=("api.openai.com",), repos=(inst_repo,)
    )
    layers = [
        ("project", Path("/p/.pandora/config.toml"), base_cfg),
        ("project [instances.codex]", Path("/p/.pandora/config.toml"), inst_cfg),
    ]
    cfg = config.merge(c for _, _, c in layers)
    repos = (
        project.Repo(inst.main_worktree, inst.dest, inst.primary_remote),
        project.Repo(Path("/home/u/lib"), "lib", "pandora-p.codex"),
        project.Repo(Path("/home/u/extra"), "extra", "pandora-p.codex"),
    )
    text = cli.config_text(inst, layers, cfg, (AGENT,), ("github.com", "api.openai.com"), repos)
    lines = text.splitlines()
    assert lines[:2] == ["project: /p", "instance: codex"]
    assert f"images.dockerfile: {df} (project [instances.codex])" in lines
    assert "  /workspaces/lib: /home/u/lib (project)" in lines
    assert "  /workspaces/extra: /home/u/extra (project [instances.codex])" in lines

    out = cli.config_json(inst, layers, cfg, (AGENT,), ("github.com", "api.openai.com"), repos)
    assert out["instance"] == "codex"
    assert out["files"] == [{"layer": "project", "path": "/p/.pandora/config.toml"}]
    assert out["config"]["images"]["dockerfile"] == str(df)


def test_build_passes_custom_dockerfile_from_instance_override(replaced, logged, monkeypatch):
    from pandora import images

    df = Path("/p/.pandora/Dockerfile.codex")
    seen: list[tuple[str, Path | None]] = []
    monkeypatch.setattr(config, "load", lambda root, env, instance=None: Config(images_dockerfile=df))
    monkeypatch.setattr(
        images, "ensure_base", lambda p, *, build, dockerfile=None: seen.append(("base", dockerfile))
    )
    monkeypatch.setattr(
        images, "build_project", lambda p, *, no_cache, dockerfile=None: seen.append(("proj", dockerfile)) or "img"
    )
    assert main(["build"]) == 0
    assert seen == [("base", df), ("proj", df)]


def test_move_and_repair_across_multiple_instances(monkeypatch, capsys, logged):
    old_def = PROJECT
    old_codex = project.Project(Path("/p"), Path("/p"), "p-codex", Path("/s-c"), instance="codex")
    new_def = move.project_at(Path("/new/p"))
    new_codex = move.project_at(Path("/new/p"), "codex")
    events: list[tuple] = []

    def locate(cwd, worktree=False, instance=None):
        return old_codex if instance == "codex" else old_def

    monkeypatch.setattr(project, "locate", locate)
    monkeypatch.setattr(config, "load", lambda root, env, instance=None: Config())
    monkeypatch.setattr(move, "instances_of", lambda mw: [None, "codex"])
    monkeypatch.setattr(move, "pending", lambda o, n, cfg: True)
    monkeypatch.setattr(move, "check", lambda o, n, *, force: events.append(("check", o.instance, force)))
    monkeypatch.setattr(move, "move_repo", lambda a, b: events.append(("mv", a, b)))
    monkeypatch.setattr(move, "relocate", lambda o, n, cfg, *, say: events.append(("relocate", o.instance, n.key)))

    # move refuses explicit --instance
    assert main(["--instance", "codex", "move", "/new/p"]) == 1
    assert "without --instance" in capsys.readouterr().err

    assert main(["move", "/new/p", "--force"]) == 0
    assert events == [
        ("check", None, True),
        ("check", "codex", True),
        ("mv", Path("/p"), Path("/new/p")),
        ("relocate", None, new_def.key),
        ("relocate", "codex", new_codex.key),
    ]

    # repair without --instance repairs all moved instances
    events.clear()
    monkeypatch.setattr(clone, "moved_instances", lambda mw: [old_def, old_codex])
    assert main(["repair"]) == 0
    assert events == [
        ("check", None, False),
        ("check", "codex", False),
        ("relocate", None, old_def.key),
        ("relocate", "codex", old_codex.key),
    ]

    # repair with --instance targets only that instance
    events.clear()
    monkeypatch.setattr(clone, "moved_from", lambda p: old_codex)
    assert main(["--instance", "codex", "repair", "--force"]) == 0
    assert events == [("check", "codex", True), ("relocate", "codex", old_codex.key)]


def test_config_text_shows_only_winning_mount_and_layer():
    inst = project.Project(
        Path("/p"), Path("/p"), "p-codex-1", Path("/s"), instance="codex"
    )
    user_mount = "type=volume,src=shared-codex,dst=/home/agent/.codex/"
    inst_mount = "type=tmpfs,target=/home/agent/.codex"
    layers = [
        ("user", Path("/u/config.toml"), Config(mounts=(user_mount,))),
        ("local [instances.codex]", Path("/p/.pandora/config.local.toml"), Config(mounts=(inst_mount,))),
    ]
    cfg = config.merge(c for _, _, c in layers)
    repos = (project.Repo(inst.main_worktree, inst.dest, inst.primary_remote),)
    text = cli.config_text(inst, layers, cfg, (AGENT,), (), repos)
    lines = text.splitlines()
    assert f"  {inst_mount} (local [instances.codex])" in lines
    assert not any(user_mount in line for line in lines)
