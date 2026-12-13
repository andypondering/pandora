"""Tests for agent definitions: the shipped ones load and hold what Pandora relies on."""

import pytest

from pandora import Error, agents, config


def test_names_lists_shipped_agents():
    assert agents.names() == (
        "agy", "claude", "codex", "copilot", "kimi", "opencode", "pi", "qwen",
    )  # fmt: skip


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
        "daily-cloudcode-pa.googleapis.com",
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


def test_copilot():
    a = agents.load("copilot")
    assert a.command == "copilot"
    # --yolo is taken before any subcommand; folder trust is still asked once per project
    assert a.skip_permissions == ("--yolo",)
    assert a.env == {
        "COPILOT_AUTO_UPDATE": "false",
        "COPILOT_CLI_DIST_DIR": "/usr/local/lib/copilot/pkg",
        "COPILOT_TELEMETRY_DISABLED": "true",
    }
    assert a.volumes == {"config": "/home/agent/.copilot"}
    # telemetry.*.githubcopilot.com and copilot-telemetry.githubusercontent.com stay out
    assert a.allowlist == (
        "github.com",
        "api.githubcopilot.com",
        "api.individual.githubcopilot.com",
        "api.business.githubcopilot.com",
        "api.enterprise.githubcopilot.com",
    )


def test_kimi():
    a = agents.load("kimi")
    assert a.command == "kimi"
    assert a.skip_permissions == ("--auto",)
    # kimi refuses --auto beside a prompt; a prompt run never asks anyway
    assert a.skip_permissions_unless == ("-p", "--prompt")
    assert a.skip_args(["-p", "hi"]) == ((), ())
    assert a.env == {"KIMI_DISABLE_TELEMETRY": "1"}
    assert a.volumes == {"config": "/home/agent/.kimi-code"}
    assert a.allowlist == ("auth.kimi.com", "auth.kimi.ai", "api.kimi.com", "api.kimi.ai")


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


def test_pi():
    a = agents.load("pi")
    assert a.command == "pi"
    # pi has no approval prompts; its project-trust question stays (--approve would skip it)
    assert a.skip_permissions == ()
    assert a.env == {"PI_SKIP_VERSION_CHECK": "1"}
    assert a.volumes == {"config": "/home/agent/.pi/agent"}
    assert a.allowlist == ("pi.dev",)  # providers are the user's to allow


def test_qwen():
    a = agents.load("qwen")
    assert a.command == "qwen"
    # --yolo belongs to the bare command; before a subcommand qwen reads both as a prompt
    assert a.skip_permissions == ("--yolo",)
    assert a.skip_permissions_after == {}
    assert a.env == {
        "QWEN_USAGE_STATISTICS_ENABLED": "0",
        "QWEN_CODE_MODELS_DEV_REFRESH": "off",
        "QWEN_CODE_SUPPRESS_YOLO_WARNING": "1",
    }
    assert a.volumes == {"config": "/home/agent/.qwen"}
    assert a.allowlist == ("auth.qwen.ai", "chat.qwen.ai", "api.qwen.ai")


@pytest.mark.parametrize("name", agents.names())
def test_shipped_definitions_are_well_formed(name):
    a = agents.load(name)
    assert all(p.startswith("/home/agent/") for p in a.volumes.values())
    assert agents.install_script(name).read_text().startswith("#!/bin/bash")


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


@pytest.mark.parametrize(
    ("table", "args", "expected"),
    [
        ("", ["mcp", "list"], (("--yolo",), ())),  # no table: always before the args
        ("[skip_permissions_after]\n", [], (("--yolo",), ())),
        ("[skip_permissions_after]\n", ["-p", "hi"], (("--yolo",), ())),
        (
            "[skip_permissions_after]\n",
            ["mcp", "list"],
            ((), ()),
        ),  # empty: bare command only
    ],
)
def test_empty_skip_permissions_after_means_the_bare_command_only(
    tmp_path, monkeypatch, table, args, expected
):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        f'command = "x"\nskip_permissions = ["--yolo"]\n{table}'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    assert agents.load("x").skip_args(args) == expected


@pytest.mark.parametrize("value", ['"--auto"', '{ run = "--auto" }', "{ run = [1] }"])
def test_skip_permissions_after_must_map_to_lists_of_strings(
    tmp_path, monkeypatch, value
):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        f'command = "x"\nskip_permissions = []\nskip_permissions_after = {value}\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="skip_permissions_after must map"):
        agents.load("x")


@pytest.mark.parametrize(
    ("config_args", "args", "skipped"),
    [
        ((), ["-p", "hi"], True),
        ((), ["-phi"], True),
        ((), ["--prompt", "hi"], True),
        ((), ["--prompt=hi"], True),
        ((), ["-c", "-p", "hi"], True),
        (("-p",), ["hi"], True),  # the user's configured args count too
        ((), [], False),
        ((), ["--plan"], False),
        ((), ["--prompts"], False),
    ],
)
def test_skip_permissions_unless_drops_the_skip_args_for_a_listed_flag(
    tmp_path, monkeypatch, config_args, args, skipped
):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        'command = "x"\nskip_permissions = ["--auto"]\n'
        'skip_permissions_unless = ["-p", "--prompt"]\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    expected = ((), ()) if skipped else (("--auto",), ())
    assert agents.load("x").skip_args(args, config_args) == expected


@pytest.mark.parametrize("value", ['"-p"', "[1]", '["p"]', '["-"]'])
def test_skip_permissions_unless_must_list_flags(tmp_path, monkeypatch, value):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text(
        f'command = "x"\nskip_permissions = []\nskip_permissions_unless = {value}\n'
    )
    (d / "allowlist").write_text("")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    with pytest.raises(Error, match="skip_permissions_unless must list flags"):
        agents.load("x")


def test_allowlist_skips_comments_and_blanks(tmp_path, monkeypatch):
    d = tmp_path / "x"
    d.mkdir()
    (d / "agent.toml").write_text('command = "x"\nskip_permissions = []\n')
    (d / "allowlist").write_text("# c\n\na.example.com  # trailing\nB.example.com\n")
    monkeypatch.setattr(agents, "_DIR", tmp_path)
    assert agents.load("x").allowlist == ("a.example.com", "b.example.com")
