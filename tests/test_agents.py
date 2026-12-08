"""Tests for agent definitions: the shipped ones load and hold what pandora relies on."""

import pytest

from pandora import Error, agents, config


def test_names_lists_shipped_agents():
    assert agents.names() == ("agy",)


def test_config_knows_the_shipped_agents():
    assert agents.names() == config.KNOWN_AGENTS


def test_agy():
    a = agents.load("agy")
    assert a.name == "agy"
    assert a.command == "agy"
    assert a.skip_permissions == "--dangerously-skip-permissions"
    assert a.version_source == (
        "manifest:https://antigravity-cli-auto-updater-974169037036.us-central1.run.app"
        "/manifests/linux_amd64.json"
    )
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


@pytest.mark.parametrize("name", agents.names())
def test_shipped_definitions_are_well_formed(name):
    a = agents.load(name)
    assert a.version_source.split(":", 1)[0] in agents.VERSION_KINDS
    assert all(p.startswith("/home/agent/") for p in a.volumes.values())
    assert agents.install_script(name).read_text().startswith("#!/bin/sh")


def test_unknown_agent_is_refused():
    with pytest.raises(Error, match="unknown agent 'nope'"):
        agents.load("nope")


def test_unknown_key_is_refused(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        'command = "x"\nskip_permissions = ""\nversion_source = "manifest:u"\nbogus = 1\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="unknown key bogus"):
        agents.load("x")


def test_allowlist_skips_comments_and_blanks(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        'command = "x"\nskip_permissions = ""\nversion_source = "manifest:u"\n'
    )
    (d / "allowlist").write_text("# c\n\na.example.com  # trailing\nB.example.com\n")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    assert agents.load("x").allowlist == ("a.example.com", "b.example.com")
