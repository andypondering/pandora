"""Tests for machine and project config (load, validate, merge) and the gitconfig."""

import subprocess
from pathlib import Path

import pytest

from pandora import HOST_GIT, Error, config
from pandora.config import (
    AgentSettings,
    MachineConfig,
    ProjectConfig,
    config_dir,
    load_machine,
    load_project,
    merge,
    write_gitconfig,
)

ENV = {"HOME": "/home/u", "DATA": "/data"}


@pytest.fixture(autouse=True)
def fake_agent(monkeypatch):
    """A test-only agent, so agent keys are tested without real agent definitions."""
    monkeypatch.setattr(config, "KNOWN_AGENTS", ("fake",))


def write(tmp_path: Path, text: str) -> Path:
    (tmp_path / "config.toml").write_text(text)
    return tmp_path


def load(tmp_path: Path, text: str, env=ENV) -> MachineConfig:
    return load_machine(write(tmp_path, text), env)


def refused(tmp_path: Path, text: str, env=ENV) -> str:
    with pytest.raises(Error) as e:
        load(tmp_path, text, env)
    return str(e.value)


# config_dir


def test_config_dir_default():
    assert config_dir({"HOME": "/home/u"}) == Path("/home/u/.config/pandora")


def test_config_dir_xdg():
    env = {"HOME": "/home/u", "XDG_CONFIG_HOME": "/x"}
    assert config_dir(env) == Path("/x/pandora")


def test_config_dir_relative_xdg_ignored():
    env = {"HOME": "/home/u", "XDG_CONFIG_HOME": "x"}
    assert config_dir(env) == Path("/home/u/.config/pandora")


def test_config_dir_override():
    env = {"HOME": "/home/u", "XDG_CONFIG_HOME": "/x", "PANDORA_CONFIG_DIR": "/p"}
    assert config_dir(env) == Path("/p")


# defaults


def test_missing_file_gives_defaults(tmp_path):
    assert load_machine(tmp_path, ENV) == MachineConfig()


def test_empty_file_gives_defaults(tmp_path):
    c = load(tmp_path, "")
    assert c == MachineConfig()
    assert c.base_image == "pandora:1"
    assert c.agents == ()
    assert c.agent_settings("fake") == AgentSettings(skip_permissions=False)


# values


def test_full_config(tmp_path):
    c = load(
        tmp_path,
        """
base_image = "pandora:1"
agents = ["fake"]
[firewall]
allowlist = ["Example.com", "pypi.org"]
[mounts]
"~/my" = "/opt/my"
"$DATA/x" = "/opt/x"
"${DATA}/y" = "/opt/y"
[env]
FOO = "bar"
[git]
name = "Agent"
email = "a@b.c"
[fake]
skip_permissions = true
""",
    )
    assert c.base_image == "pandora:1"
    assert c.allowlist == ("example.com", "pypi.org")
    assert c.mounts == {
        Path("/home/u/my"): Path("/opt/my"),
        Path("/data/x"): Path("/opt/x"),
        Path("/data/y"): Path("/opt/y"),
    }
    assert c.env == {"FOO": "bar"}
    assert c.git_name == "Agent"
    assert c.git_email == "a@b.c"
    assert c.agents == ("fake",)
    assert c.agent_settings("fake").skip_permissions is True


def test_allowlist_ips(tmp_path):
    c = load(tmp_path, '[firewall]\nallowlist = ["1.2.3.4", "2001:DB8::1"]')
    assert c.allowlist == ("1.2.3.4", "2001:db8::1")


# refusals


def test_bad_toml(tmp_path):
    assert "config.toml" in refused(tmp_path, "agents = [")


def test_error_names_file(tmp_path):
    assert str(tmp_path / "config.toml") in refused(tmp_path, "nope = 1")


@pytest.mark.parametrize(
    "text, words",
    [
        ("nope = 1", "nope"),
        ("[firewall]\nnope = 1", "firewall.nope"),
        ("[fake]\nnope = 1", "fake.nope"),
        ("base_image = 1", "base_image"),
        ('base_image = ""', "base_image"),
        ('agents = "fake"', "agents"),
        ('agents = ["nope"]', "nope"),
        ("[firewall]\nallowlist = [1]", "allowlist"),
        ('[firewall]\nallowlist = ["https://x.com"]', "https://x.com"),
        ('[firewall]\nallowlist = ["localhost"]', "localhost"),
        ('[firewall]\nallowlist = ["-x.com"]', "-x.com"),
        ('[firewall]\nallowlist = ["1.2.3"]', "1.2.3"),
        ('[env]\n"1X" = "a"', "1X"),
        ("[env]\nX = 1", "env.X"),
        ("[fake]\nskip_permissions = 1", "skip_permissions"),
        ("fake = 1", "fake"),
        ("[nope]\nskip_permissions = true", "nope"),
        ('[mounts]\n"rel" = "/x"', "rel"),
        ('[mounts]\n"/x" = "rel"', "rel"),
        ('[mounts]\n"/x" = 1', "/x"),
        ('[mounts]\n"$UNSET/x" = "/x"', "UNSET"),
        ("[git]\nnope = 1", "git.nope"),
        ("[git]\nname = 1", "git.name"),
        ('[git]\nemail = ""', "git.email"),
    ],
)
def test_refused(tmp_path, text, words):
    assert words in refused(tmp_path, text)


def test_docker_sock_mount_allowed(tmp_path):
    c = load(tmp_path, '[mounts]\n"/var/run/docker.sock" = "/var/run/docker.sock"')
    assert c.mounts == {Path("/var/run/docker.sock"): Path("/var/run/docker.sock")}


# project config


def load_proj(tmp_path: Path, text: str) -> ProjectConfig:
    return load_project(write(tmp_path, text))


def test_project_missing_file_gives_defaults(tmp_path):
    assert load_project(tmp_path) == ProjectConfig()


def test_project_values(tmp_path):
    c = load_proj(
        tmp_path, '[firewall]\nallowlist = ["PyPI.org", "1.2.3.4"]\n[env]\nFOO = "x"'
    )
    assert c == ProjectConfig(allowlist=("pypi.org", "1.2.3.4"), env={"FOO": "x"})


@pytest.mark.parametrize(
    "text, words",
    [
        ("agents = []", "agents"),
        ("base_image = 'x'", "base_image"),
        ('[mounts]\n"/x" = "/x"', "mounts"),
        ("[fake]\nskip_permissions = true", "fake"),
        ("[firewall]\nnope = 1", "firewall.nope"),
        ('[firewall]\nallowlist = ["localhost"]', "localhost"),
        ("[env]\nX = 1", "env.X"),
        ("env = [", "config.toml"),
    ],
)
def test_project_refused(tmp_path, text, words):
    with pytest.raises(Error) as e:
        load_proj(tmp_path, text)
    assert words in str(e.value)
    assert str(tmp_path / "config.toml") in str(e.value)


# merge


def test_merge_unions_allowlists_and_project_env_wins():
    machine = MachineConfig(
        allowlist=("a.com", "b.com"),
        env={"A": "m", "B": "m"},
        mounts={Path("/h"): Path("/c")},
    )
    project = ProjectConfig(allowlist=("b.com", "c.com"), env={"B": "p", "C": "p"})
    merged = merge(machine, project)
    assert merged.allowlist == ("a.com", "b.com", "c.com")
    assert merged.env == {"A": "m", "B": "p", "C": "p"}
    assert merged.mounts == machine.mounts


# gitconfig


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A repo with an isolated, empty global and system git config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "host-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    return main


def git_set(*args: str) -> None:
    subprocess.run(["git", "config", *args], check=True)


def git_get(path: Path, key: str) -> str:
    r = subprocess.run(
        ["git", "config", "--file", str(path), key],
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stdout.strip()


def test_gitconfig_from_host_identity(tmp_path, repo):
    name = 'A; B #1 "C" \\d'  # chars git must quote in a config file
    git_set("--global", "user.name", name)
    git_set("--global", "user.email", "a@b.c")
    out = tmp_path / "state" / "gitconfig"
    write_gitconfig(out, repo, MachineConfig())
    assert git_get(out, "user.name") == name
    assert git_get(out, "user.email") == "a@b.c"


def test_gitconfig_git_calls_are_hardened(tmp_path, repo, git_calls):
    git_set("--global", "user.name", "A")
    git_set("--global", "user.email", "a@b.c")
    git_calls.clear()  # only pandora's own calls
    write_gitconfig(tmp_path / "gitconfig", repo, MachineConfig())
    assert git_calls and all(c[: len(HOST_GIT)] == list(HOST_GIT) for c in git_calls)


def test_gitconfig_project_identity_wins(tmp_path, repo):
    """The identity git would use in the project: repo config and includeIf apply."""
    git_set("--global", "user.name", "Global")
    git_set("--global", "user.email", "g@x")
    git_set("--file", str(repo / ".git" / "config"), "user.email", "work@x")
    out = tmp_path / "gitconfig"
    write_gitconfig(out, repo, MachineConfig())
    assert git_get(out, "user.email") == "work@x"


def test_gitconfig_machine_override(tmp_path, repo):
    git_set("--global", "user.name", "Host")
    git_set("--global", "user.email", "h@x")
    out = tmp_path / "gitconfig"
    write_gitconfig(out, repo, MachineConfig(git_name="Host (agent)"))
    assert git_get(out, "user.name") == "Host (agent)"
    assert git_get(out, "user.email") == "h@x"


def test_gitconfig_regenerated(tmp_path, repo):
    git_set("--global", "user.name", "A")
    git_set("--global", "user.email", "a@x")
    out = tmp_path / "gitconfig"
    out.write_text("[user]\n\tname = Stale\n")
    write_gitconfig(out, repo, MachineConfig())
    assert git_get(out, "user.name") == "A"


def test_gitconfig_missing_identity_refused(tmp_path, repo):
    git_set("--global", "user.name", "A")
    out = tmp_path / "gitconfig"
    with pytest.raises(Error, match=r"user\.email.*\[git\] email"):
        write_gitconfig(out, repo, MachineConfig())
    assert not out.exists()


def test_gitconfig_empty_identity_refused(tmp_path, repo):
    git_set("--global", "user.name", "")
    git_set("--global", "user.email", "a@x")
    with pytest.raises(Error, match=r"user\.name.*\[git\] name"):
        write_gitconfig(tmp_path / "gitconfig", repo, MachineConfig())


# The project config template `init` writes


def test_project_template_allows_nothing_as_written(tmp_path):
    write(tmp_path, config.project_template())
    assert load_project(tmp_path) == ProjectConfig()


def test_project_template_github_example(tmp_path):
    lines = config.project_template().splitlines()
    start = lines.index("# allowlist = [")
    end = lines.index("# ]", start)
    lines[start : end + 1] = [
        line.removeprefix("# ") for line in lines[start : end + 1]
    ]
    lines.remove("allowlist = []")  # the example replaces the empty list
    write(tmp_path, "\n".join(lines))
    assert load_project(tmp_path).allowlist == (
        "github.com",
        "api.github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
    )


def test_project_template_env_example(tmp_path):
    text = config.project_template().replace(
        '# [env]\n# KEY = "value"', '[env]\nKEY = "value"'
    )
    write(tmp_path, text)
    assert load_project(tmp_path).env == {"KEY": "value"}
