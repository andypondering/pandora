"""Tests for agent definitions: the shipped ones load and hold what Pandora relies on."""

import re

import pytest

from pandora import Error, agents, config


def test_names_lists_shipped_agents():
    assert agents.names() == ("agy", "claude", "codex", "opencode")


def test_config_knows_the_shipped_agents():
    assert agents.names() == config.KNOWN_AGENTS


def test_agy():
    a = agents.load("agy")
    assert a.name == "agy"
    assert a.command == "agy"
    assert a.skip_permissions == ("--dangerously-skip-permissions",)
    assert a.env == {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    assert a.volumes == {
        "config": "/home/agent/.gemini",
        "auth": "/home/agent/.config/antigravity",
    }
    assert a.allowlist == (
        "cloudcode-pa.googleapis.com",
        "oauth2.googleapis.com",
        "www.googleapis.com",
    )


def test_claude():
    a = agents.load("claude")
    assert a.command == "claude"
    # its warning's answer lives in the user's settings, not passed by Pandora
    assert a.skip_permissions == ("--dangerously-skip-permissions",)
    assert a.env == {
        "CLAUDE_CONFIG_DIR": "/home/agent/.claude",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_UPDATES": "1",
    }
    assert a.volumes == {"config": "/home/agent/.claude"}
    assert a.allowlist == ("api.anthropic.com", "platform.claude.com")


def test_codex():
    a = agents.load("codex")
    assert a.command == "codex"
    # its own sandbox (bwrap) cannot run in the container, which is the sandbox
    assert a.skip_permissions == ("--dangerously-bypass-approvals-and-sandbox",)
    assert a.env == {}  # no env switches: the docs recommend config.toml keys
    assert a.volumes == {"config": "/home/agent/.codex"}
    assert a.allowlist == ("chatgpt.com", "auth.openai.com", "api.openai.com")


def test_opencode():
    a = agents.load("opencode")
    assert a.command == "opencode"
    # --auto belongs to the bare command and to `run`; opencode refuses it before others
    assert a.skip_permissions == ("--auto",)
    assert a.skip_permissions_after == {"run": ("--auto",)}
    assert a.env == {"OPENCODE_DISABLE_AUTOUPDATE": "1"}
    assert a.volumes == {
        "data": "/home/agent/.local/share/opencode",
        "state": "/home/agent/.local/state/opencode",
        "config": "/home/agent/.config/opencode",
    }
    assert a.allowlist == ("models.opencode.ai",)  # providers are the user's to allow


@pytest.mark.parametrize("name", agents.names())
def test_shipped_definitions_are_well_formed(name):
    a = agents.load(name)
    assert all(p.startswith("/home/agent/") for p in a.volumes.values())
    assert agents.install_script(name).read_text().startswith("#!/bin/bash")


@pytest.mark.parametrize("name", agents.names())
@pytest.mark.parametrize("part", ["env", "firewall", "section"])
def test_shipped_config_snippets_load_uncommented(tmp_path, name, part):
    """A snippet's example lines (`# key = ...`, `# [table]`, list entries `#     "x",`, a
    list's closing `# ]`) load in the machine config."""
    snippet = agents.config_snippet(name, part)
    if not snippet:
        pytest.skip(f"{name} has no config-{part}.toml")  # snippets are optional
    example = re.compile(r"# ([\w.-]+ = .*|    \".*|\])")
    lines = [m[1] for m in map(example.fullmatch, snippet.splitlines()) if m]
    assert lines, f"{name}'s config-{part}.toml has no example line"
    if (
        part == "firewall"
    ):  # entries of the template's allowlist, safe to uncomment whole
        whole = [
            line.removeprefix("#").removeprefix(" ") for line in snippet.splitlines()
        ]
        lines = ["firewall.allowlist = [", *whole, "]"]
    if part == "section":  # keys of the agent's table, as the templates put them
        lines = [f"[{name}]", *lines]
    path = tmp_path / "config.toml"
    path.write_text("\n".join(lines) + "\n")
    config.load_file(path, "machine", {"HOME": "/h"}, tmp_path)


def test_missing_config_snippet_is_empty():
    assert agents.config_snippet("no-such-agent", "env") == ""


def test_unknown_agent_is_refused():
    with pytest.raises(Error, match="unknown agent 'nope'"):
        agents.load("nope")


def test_unknown_key_is_refused(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text('command = "x"\nskip_permissions = []\nbogus = 1\n')
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="unknown key bogus"):
        agents.load("x")


@pytest.mark.parametrize("value", ['"--yolo"', "[1]"])
def test_skip_permissions_must_be_a_list_of_strings(tmp_path, monkeypatch, value):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(f'command = "x"\nskip_permissions = {value}\n')
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="skip_permissions must be a list of strings"):
        agents.load("x")


def test_skip_permissions_after_loads_per_subcommand_args(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        'command = "x"\nskip_permissions = ["--auto"]\n'
        '[skip_permissions_after]\nrun = ["--auto", "-q"]\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    assert agents.load("x").skip_permissions_after == {"run": ("--auto", "-q")}


@pytest.mark.parametrize("value", ['"--auto"', '{ run = "--auto" }', "{ run = [1] }"])
def test_skip_permissions_after_must_map_to_lists_of_strings(tmp_path, monkeypatch, value):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        f'command = "x"\nskip_permissions = []\nskip_permissions_after = {value}\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="skip_permissions_after must map"):
        agents.load("x")


def test_allowlist_skips_comments_and_blanks(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text('command = "x"\nskip_permissions = []\n')
    (d / "allowlist").write_text("# c\n\na.example.com  # trailing\nB.example.com\n")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    assert agents.load("x").allowlist == ("a.example.com", "b.example.com")


@pytest.mark.parametrize("kind", ["machine", "local"])
def test_every_mounts_links_args_example_uncommented_together_loads(tmp_path, kind):
    """Each agent's example sets its own keys, so uncommenting them all with the generic
    ones sets no key twice."""
    text = config.machine_template() if kind == "machine" else config.local_template()
    example = re.compile(r"# ((\w+\.)?(mounts|links|args) = .*)")
    lines = [m[1] if (m := example.fullmatch(ln)) else ln for ln in text.splitlines()]
    path = tmp_path / "config.toml"
    path.write_text("\n".join(lines) + "\n")
    cfg = config.load_file(path, kind, {"HOME": "/home/u"}, tmp_path)
    names = agents.names()
    assert len(cfg.mounts_for(names)) == 1 + len(
        names
    )  # the generic one, then each agent's
    assert all(cfg.agent_settings(n).links for n in names)
