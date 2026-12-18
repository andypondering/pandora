"""Tests for the config files (load, validate, merge, the local file's git check) and the
gitconfig."""

import json
import re
import subprocess
import tomllib
from pathlib import Path

import jsonschema
import pytest

from pandora import HOST_GIT, Error, agents, cli, config
from pandora.project import INSTANCE_MAX_LEN
from pandora.config import (
    LOCAL_FILE,
    PROJECT_FILE,
    Port,
    AgentSettings,
    Config,
    RepoEntry,
    config_dir,
    load,
    load_file,
    load_layers,
    merge,
    system_config_dir,
    write_gitconfig,
)

ENV = {"HOME": "/home/u", "DATA": "/data"}
MAIN = Path("/repo")  # the dir relative paths resolve from


@pytest.fixture(autouse=True)
def fake_agent(monkeypatch):
    """A test-only agent, so agent keys are tested without real agent definitions."""
    monkeypatch.setattr(config, "KNOWN_AGENTS", ("fake",))


def write(tmp_path: Path, text: str) -> Path:
    """Write `text` as tmp_path/config.toml; its path."""
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def load_text(tmp_path: Path, text: str, env=ENV) -> Config:
    """Load `text` as a config file, relative paths from MAIN."""
    return load_file(write(tmp_path, text), env, MAIN)


def refused(tmp_path: Path, text: str, env=ENV) -> str:
    """The error loading `text` raises, which must name the file."""
    with pytest.raises(Error) as e:
        load_text(tmp_path, text, env)
    assert str(tmp_path / "config.toml") in str(e.value)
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
    assert load_file(tmp_path / "config.toml", ENV, MAIN) == Config()


def test_empty_file_gives_defaults(tmp_path):
    c = load_text(tmp_path, "")
    assert c == Config()


def test_log_defaults_are_dockers_local_driver():
    assert (Config().log_size(), Config().log_files()) == (20 << 20, 5)
    assert Config(log_max_size="-1").log_size() is None


def test_log_keys(tmp_path):
    c = load_text(tmp_path, '[log]\nmax_size = "1g"\nmax_file = 2')
    assert (c.log_max_size, c.log_max_file) == ("1g", 2)


@pytest.mark.parametrize(
    "value, size",
    [("512", 512), ("1k", 1024), ("20m", 20 << 20), ("1g", 1 << 30), ("1.5k", 1536),
     ("2KiB", 2048), ("3 MB", 3 << 20), ("-1", None)],
)  # fmt: skip
def test_size_bytes_reads_dockers_syntax(value, size):
    assert config.size_bytes(value) == size


def test_skip_permissions_defaults_to_true():
    assert Config().agent_settings("fake") == AgentSettings(
        skip_permissions=True, auth="project"
    )


def test_agent_args(tmp_path):
    c = load_text(tmp_path, '[fake]\nargs = ["--settings", "/mnt/fake/s.json"]')
    assert c.agent_settings("fake") == AgentSettings(
        skip_permissions=True, args=("--settings", "/mnt/fake/s.json"), auth="project"
    )


def test_agent_mounts_and_links(tmp_path):
    """As the top-level keys: bind sources made absolute, ~ made the agent's home."""
    c = load_text(
        tmp_path,
        '[fake]\nmounts = ["type=bind,src=~/f,dst=/mnt/f,readonly"]\n'
        'symlinks = ["/mnt/f/rc:~/.fakerc"]',
    )
    assert c.mounts == ()
    assert c.agent_settings("fake") == AgentSettings(
        skip_permissions=True,
        mounts=("type=bind,src=/home/u/f,dst=/mnt/f,readonly",),
        symlinks=(("/mnt/f/rc", "/home/agent/.fakerc"),),
        auth="project",
    )


def test_agent_auth_modes(tmp_path, monkeypatch):
    assert Config().agent_settings("fake").auth == "project"
    assert load_text(tmp_path, '[fake]\nauth = "project"').agent_settings("fake").auth == "project"

    def fake_load(name):
        return agents.Agent(
            name=name, command=name, skip_permissions=(), env={}, volumes={},
            allowlist=(), auth=agents.AuthSpec(files=("/home/agent/.fake/auth.json",)),
        )

    monkeypatch.setattr(agents, "load", fake_load)
    assert load_text(tmp_path, '[fake]\nauth = "shared"').agent_settings("fake").auth == "shared"


def test_agent_auth_shared_refused_without_auth_spec(tmp_path, monkeypatch):
    monkeypatch.setattr(
        agents,
        "load",
        lambda name: agents.Agent(
            name=name, command=name, skip_permissions=(), env={}, volumes={}, allowlist=(),
        ),
    )
    err = refused(tmp_path, '[fake]\nauth = "shared"')
    assert "fake" in err and "docs/reference/agents/fake.md" in err


@pytest.mark.parametrize("name", ("codex", "pi"))
def test_agent_auth_real_agents_supporting_shared(tmp_path, monkeypatch, name):
    monkeypatch.setattr(config, "KNOWN_AGENTS", agents.names())
    assert load_text(tmp_path, f'[{name}]\nauth = "project"').agent_settings(name).auth == "project"
    assert load_text(tmp_path, f'[{name}]\nauth = "shared"').agent_settings(name).auth == "shared"


@pytest.mark.parametrize("name", ("agy", "claude", "copilot", "kimi", "opencode", "qwen"))
def test_agent_auth_real_agents_refusing_shared(tmp_path, monkeypatch, name):
    monkeypatch.setattr(config, "KNOWN_AGENTS", agents.names())
    assert load_text(tmp_path, f'[{name}]\nauth = "project"').agent_settings(name).auth == "project"
    err = refused(tmp_path, f'[{name}]\nauth = "shared"')
    assert name in err and f"docs/reference/agents/{name}.md" in err


def test_agent_firewall_allowlist(tmp_path):
    """As the top-level key: entries checked and lowercased; not the top-level list."""
    c = load_text(tmp_path, '[fake]\nfirewall.allowlist = ["Fake.example", "host-gateway:11434"]')
    assert c.allowlist == ()
    assert c.agent_settings("fake").allowlist == ("fake.example", "host-gateway:11434")
    assert "bad entry" in refused(tmp_path, '[fake]\nfirewall.allowlist = ["bad entry"]')


@pytest.mark.parametrize("key", ["denylist", "check_hostnames"])
def test_agent_firewall_takes_only_the_allowlist(tmp_path, key):
    assert f"unknown key fake.firewall.{key}" in refused(
        tmp_path, f"[fake]\nfirewall.{key} = []"
    )


def test_allowlist_for_installed_agents_only_after_the_top_level():
    c = Config(
        allowlist=("top.example",),
        agents_settings={
            "fake": AgentSettings(allowlist=("fake.example",)),
            "other": AgentSettings(allowlist=("other.example",)),
        },
    )
    assert c.allowlist_for(["fake"]) == ("top.example", "fake.example")
    assert c.allowlist_for([]) == ("top.example",)


def test_mounts_and_links_for_installed_agents_only_after_the_top_level():
    c = Config(
        mounts=("type=volume,src=top,dst=/top",),
        symlinks=(("/top", "/home/agent/top"),),
        agents_settings={
            "fake": AgentSettings(
                mounts=("type=volume,src=f,dst=/f",),
                symlinks=(("/f", "/home/agent/f"),),
            ),
            "other": AgentSettings(mounts=("type=volume,src=o,dst=/o",)),
        },
    )
    assert c.mounts_for(["fake"]) == (
        "type=volume,src=top,dst=/top",
        "type=volume,src=f,dst=/f",
    )
    assert c.symlinks_for(["fake"]) == (
        ("/top", "/home/agent/top"),
        ("/f", "/home/agent/f"),
    )
    assert c.mounts_for([]) == ("type=volume,src=top,dst=/top",)


# values


def test_full_config(tmp_path):
    c = load_text(
        tmp_path,
        """
mounts = ["type=bind,src=~/my,dst=/opt/my,readonly", "type=volume,src=v,dst=/v"]
env = ["FOO=bar", "HOST_ONLY"]
env_file = ["~/a.env"]
[firewall]
allowlist = ["Example.com", "pypi.org"]
[git]
name = "Agent"
email = "a@b.c"
[fake]
skip_permissions = false
""",
    )
    assert c.allowlist == ("example.com", "pypi.org")
    assert c.mounts == (
        "type=bind,src=/home/u/my,dst=/opt/my,readonly",
        "type=volume,src=v,dst=/v",
    )
    assert c.env == ("FOO=bar", "HOST_ONLY")
    assert c.env_file == (Path("/home/u/a.env"),)
    assert c.git_name == "Agent"
    assert c.git_email == "a@b.c"
    assert c.agent_settings("fake").skip_permissions is False


def test_allowlist_ips(tmp_path):
    c = load_text(tmp_path, '[firewall]\nallowlist = ["1.2.3.4", "2001:DB8::1"]')
    assert c.allowlist == ("1.2.3.4", "2001:db8::1")


def test_allowlist_ranges(tmp_path):
    text = '[firewall]\nallowlist = ["203.0.113.0/24", "2001:DB8::/32", "0.0.0.0/0"]'
    c = load_text(tmp_path, text)
    assert c.allowlist == ("203.0.113.0/24", "2001:db8::/32", "0.0.0.0/0")


def test_allowlist_full_length_prefix_is_the_address(tmp_path):
    c = load_text(tmp_path, '[firewall]\nallowlist = ["1.2.3.4/32", "2001:db8::1/128"]')
    assert c.allowlist == ("1.2.3.4", "2001:db8::1")


def test_allowlist_range_with_host_bits_names_the_network(tmp_path):
    with pytest.raises(Error, match=r"'10.0.0.1/8' has host bits set: 10.0.0.0/8"):
        load_text(tmp_path, '[firewall]\nallowlist = ["10.0.0.1/8"]')


@pytest.mark.parametrize("entry", ["10.0.0.0/33", "10.0.0/8", "example.com/24"])
def test_allowlist_malformed_range(tmp_path, entry):
    with pytest.raises(Error, match="not a domain name, IP address or range"):
        load_text(tmp_path, f'[firewall]\nallowlist = ["{entry}"]')


def test_allowlist_ports_on_addresses_and_ranges(tmp_path):
    entries = ["1.2.3.4:443", "[2001:DB8::1]:11434", "10.0.0.0/8:22",
               "[2001:db8::/32]:443", "1.2.3.4/32:80"]  # fmt: skip
    c = load_text(tmp_path, f"[firewall]\nallowlist = {entries!r}".replace("'", '"'))
    assert c.allowlist == (
        "1.2.3.4:443", "[2001:db8::1]:11434", "10.0.0.0/8:22", "[2001:db8::/32]:443",
        "1.2.3.4:80",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ("github.com:443", "a port goes with an IP address or range only"),
        ("1.2.3.4:0", "port 0 is not 1-65535"),
        ("1.2.3.4:65536", "port 65536 is not 1-65535"),
        ("[1.2.3.4]:80", "not a domain name, IP address or range"),
        ("[2001:db8::1]", "not a domain name, IP address or range"),
        ("1.2.3.4:x", "not a domain name, IP address or range"),
    ],
)
def test_allowlist_bad_port(tmp_path, entry, error):
    with pytest.raises(Error, match=error):
        load_text(tmp_path, f'[firewall]\nallowlist = ["{entry}"]')


def test_allowlist_host_gateway_with_or_without_a_port(tmp_path):
    c = load_text(
        tmp_path, '[firewall]\nallowlist = ["HOST-GATEWAY", "host-gateway:11434"]'
    )
    assert c.allowlist == ("host-gateway", "host-gateway:11434")


@pytest.mark.parametrize("entry", ["host.docker.internal", "host.docker.internal:11434"])
def test_allowlist_names_host_gateway_for_the_hosts_name(tmp_path, entry):
    with pytest.raises(Error, match=f"entry '{entry}': the host's entry is host-gateway"):
        load_text(tmp_path, f'[firewall]\nallowlist = ["{entry}"]')


def test_allowlist_host_gateway_port_checked(tmp_path):
    with pytest.raises(Error, match="port 0 is not 1-65535"):
        load_text(tmp_path, '[firewall]\nallowlist = ["host-gateway:0"]')


def test_denylist_host_gateway(tmp_path):
    c = load_text(tmp_path, '[firewall]\ndenylist = ["host-gateway"]')
    assert c.denylist == ("host-gateway",)


def test_denylist_takes_no_port(tmp_path):
    with pytest.raises(
        Error, match="denylist entry '1.2.3.4:22': a denied entry takes no port"
    ):
        load_text(tmp_path, '[firewall]\ndenylist = ["1.2.3.4:22"]')


def test_denylist_ranges(tmp_path):
    c = load_text(tmp_path, '[firewall]\ndenylist = ["203.0.113.0/24"]')
    assert c.denylist == ("203.0.113.0/24",)


def test_denylist_normalized_as_the_allowlist_in_every_file(tmp_path):
    text = '[firewall]\ndenylist = ["Example.COM", "2001:DB8::1"]'
    assert load_text(tmp_path, text).denylist == ("example.com", "2001:db8::1")


def test_denylist_entry_checked(tmp_path):
    with pytest.raises(Error, match=r"denylist entry 'not a domain'"):
        load_text(tmp_path, '[firewall]\ndenylist = ["not a domain"]')


def test_private_dns_domains_normalized(tmp_path):
    c = load_text(tmp_path, '[firewall]\nprivate_dns = ["Corp.Example.COM"]')
    assert c.private_dns == ("corp.example.com",)


@pytest.mark.parametrize("entry", ["10.0.0.0/8", "10.1.2.3", "host-gateway", "a.com:53", "x y"])
def test_private_dns_takes_only_domains(tmp_path, entry):
    with pytest.raises(Error, match=f"private_dns entry '{entry}' is not a domain name"):
        load_text(tmp_path, f'[firewall]\nprivate_dns = ["{entry}"]')


def test_private_dns_unioned_across_files():
    merged = merge([Config(private_dns=("a.com", "b.com")), Config(private_dns=("b.com",))])
    assert merged.private_dns == ("a.com", "b.com")


# mounts: only a bind's source is rewritten


def mount(tmp_path: Path, spec: str) -> str:
    """The one mount `spec` becomes once loaded."""
    (c,) = load_text(tmp_path, f"mounts = ['{spec}']").mounts  # a literal: no escapes
    return c


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("type=bind,src=$DATA/x,dst=/x", "type=bind,src=/data/x,dst=/x"),
        ("type=bind,source=${DATA}/y,dst=/y", "type=bind,source=/data/y,dst=/y"),
        ("type=bind,src=~,dst=/h", "type=bind,src=/home/u,dst=/h"),
        ("type=bind,src=rel/x,dst=/x", "type=bind,src=/repo/rel/x,dst=/x"),
        (
            "Type=Bind,Src=rel,dst=/x",
            "Type=Bind,Src=/repo/rel,dst=/x",
        ),  # Docker ignores case
        ("dst=/x,src=/abs,type=bind", "dst=/x,src=/abs,type=bind"),
        ('type=bind,"src=a,b",dst=/c', 'type=bind,"src=/repo/a,b",dst=/c'),
        ("type=volume,src=~vol,dst=/v", "type=volume,src=~vol,dst=/v"),  # not a bind
        ("src=rel,dst=/v", "src=rel,dst=/v"),  # Docker's default type is volume
        ("type=tmpfs,dst=/t", "type=tmpfs,dst=/t"),
    ],
)
def test_mount_bind_source(tmp_path, spec, expected):
    assert mount(tmp_path, spec) == expected


def test_docker_sock_mount_allowed(tmp_path):
    spec = "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock"
    assert mount(tmp_path, spec) == spec


def test_env_file_relative_to_main_worktree(tmp_path):
    c = load_text(tmp_path, 'env_file = ["a.env", "$DATA/b.env", "/c.env"]')
    assert c.env_file == (Path("/repo/a.env"), Path("/data/b.env"), Path("/c.env"))


# refusals


@pytest.mark.parametrize(
    "text, words",
    [
        ("env = [", "config.toml"),
        ("nope = 1", "nope"),
        ("[firewall]\nnope = 1", "firewall.nope"),
        ("[fake]\nnope = 1", "fake.nope"),
        ("[log]\nnope = 1", "log.nope"),
        ("[log]\ndir = 1", "log.dir"),
        ('[log]\ndir = ""', "log.dir"),
        ('[log]\ndir = "$UNSET/x"', "UNSET"),
        ("[log]\nmax_size = 20", "log.max_size"),
        ('[log]\nmax_size = "20x"', "20x"),
        ('[log]\nmax_size = "0"', "log.max_size"),
        ('[log]\nmax_size = "-2"', "-2"),
        ("[log]\nmax_file = 0", "log.max_file"),
        ("[session]\nrequest_timeout = 0", "session.request_timeout"),
        ('[session]\nmax_connections = "4"', "session.max_connections"),
        ("[session]\nmax_connections = true", "session.max_connections"),
        ("[session]\nmax_conns = 4", "session.max_conns"),
        ("[session]\ngit_push_fetch_timeout = 0", "session.git_push_fetch_timeout"),
        ('[session]\nstop_grace_period = "2"', "session.stop_grace_period"),
        ('[log]\nmax_file = "5"', "log.max_file"),
        ("[log]\nmax_file = true", "log.max_file"),
        ('base_image = "x"', "unknown key base_image"),
        ("agents = []", "unknown key agents"),
        ("[firewall]\nallowlist = [1]", "allowlist"),
        ('[firewall]\nallowlist = ["https://x.com"]', "https://x.com"),
        ('[firewall]\nallowlist = ["localhost"]', "localhost"),
        ('[firewall]\nallowlist = ["-x.com"]', "-x.com"),
        ('[firewall]\nallowlist = ["1.2.3"]', "1.2.3"),
        ('env = ["1X=a"]', "1X"),
        ('env = ["=a"]', "=a"),
        ("env = [1]", "env"),
        ('mounts = ["type=bind,src=$UNSET/x,dst=/x"]', "UNSET"),
        ('env_file = ["$UNSET/x"]', "UNSET"),
        ('env_file = "a.env"', "env_file"),
        ("[fake]\nskip_permissions = 1", "skip_permissions"),
        ("[fake]\nauth = true", "fake.auth"),
        ('[fake]\nauth = "global"', "fake.auth"),
        ("[fake]\nauth = 1", "fake.auth"),
        ('[fake]\nargs = "--x"', "fake.args"),
        ("[fake]\nargs = [1]", "fake.args"),
        ("fake = 1", "fake"),
        ("[nope]\nskip_permissions = true", "nope"),
        ("[git]\nnope = 1", "git.nope"),
        ("[firewall]\ncheck_hostnames = 1", "firewall.check_hostnames"),
        ('nested_containers = "yes"', "nested_containers must be true or false"),
        ('[images]\nbuild = "yes"', "images.build"),
        ("[images]\nnope = 1", "images.nope"),
        ("[git]\nname = 1", "git.name"),
        ('[git]\nemail = ""', "git.email"),
    ],
)
def test_refused(tmp_path, text, words):
    assert words in refused(tmp_path, text)


# symlinks: "target:link", ~ is the agent's home


def test_links(tmp_path):
    c = load_text(
        tmp_path,
        'symlinks = ["/mnt/agy/settings.json:~/.gemini/antigravity-cli/settings.json",'
        ' "/mnt/tool:/home/agent/.config/tool"]',
    )
    assert c.symlinks == (
        ("/mnt/agy/settings.json", "/home/agent/.gemini/antigravity-cli/settings.json"),
        ("/mnt/tool", "/home/agent/.config/tool"),
    )


@pytest.mark.parametrize(
    "entry", ["/a", "/a:/b:/c", ":/b", "/a:", "a:/b", "/a:b", "~x:/b", "/a:~x/b"]
)
def test_link_entry_refused(tmp_path, entry):
    assert repr(entry) in refused(tmp_path, f"symlinks = ['{entry}']")


# repos: "HOST_PATH[:DEST]", DEST relative to /workspaces


def test_repos(tmp_path):
    c = load_text(
        tmp_path,
        'repos = ["frontend", "../backend", "~/libs/shared:libs/shared",'
        ' "$DATA/tool:tools//tool/", "/abs/x:./x"]',
    )
    f = tmp_path / "config.toml"
    assert c.repos == (
        RepoEntry(MAIN / "frontend", None, f),
        RepoEntry(MAIN / "../backend", None, f),
        RepoEntry(Path("/home/u/libs/shared"), "libs/shared", f),
        RepoEntry(Path("/data/tool"), "tools/tool", f),
        RepoEntry(Path("/abs/x"), "x", f),
    )


@pytest.mark.parametrize(
    "entry", ["", ":x", "a:", "a:b:c", "a:..", "a:x/../y", "a:.", "a:~/x"]
)
def test_repos_entry_refused(tmp_path, entry):
    assert repr(entry) in refused(tmp_path, f"repos = ['{entry}']")


def test_repos_absolute_dest_points_to_links(tmp_path):
    error = refused(tmp_path, "repos = ['../backend:/opt/app']")
    assert "relative to /workspaces" in error
    assert 'symlinks = ["/workspaces/backend:/opt/app"]' in error


# dest: the primary's clone path under /workspaces


def test_dest(tmp_path):
    assert load_text(tmp_path, 'dest = "old//name/"').dest == "old/name"
    assert load_text(tmp_path, "").dest is None


@pytest.mark.parametrize("dest", ["", "/abs", "~/x", "..", "a/../b", "."])
def test_dest_refused(tmp_path, dest):
    assert "dest" in refused(tmp_path, f"dest = '{dest}'")


def test_dest_must_be_a_string(tmp_path):
    assert "dest" in refused(tmp_path, "dest = 1")


def test_dest_last_file_wins():
    assert merge([Config(dest="a"), Config(dest="b"), Config()]).dest == "b"


def test_log_keys_last_file_wins():
    user = Config(log_max_size="1g", log_max_file=2, log_dir=Path("/u"))
    project = Config(log_max_size="1k", log_dir=Path("/p"))
    merged = merge([user, project, Config()])
    assert (merged.log_max_size, merged.log_max_file) == ("1k", 2)
    assert merged.log_dir == Path("/p")


@pytest.mark.parametrize(
    "value, resolved",
    [("logs", "/repo/logs"), ("~/logs", "/home/u/logs"), ("$DATA/logs", "/data/logs"),
     ("/var/log/pandora", "/var/log/pandora")],
)  # fmt: skip
def test_log_dir_resolves_as_paths_do(tmp_path, value, resolved):
    c = load_text(tmp_path, f'log.dir = "{value}"')
    assert c.log_dir == Path(resolved)
    assert c.log_dir_for("proj-1") == Path(resolved) / "proj-1"


def test_log_dir_defaults_to_pandoras_state_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert Config().log_dir_for("proj-1") == tmp_path / "pandora" / "proj-1"


@pytest.mark.parametrize("text", ["[init]\nagents = []", "init.base_image = 'x'"])
def test_init_is_an_unknown_key(tmp_path, text):
    assert "unknown key init" in refused(tmp_path, text)


# merge


def test_merge_in_order_user_project_local():
    user = Config(
        allowlist=("a.com", "b.com"),
        mounts=("m",),
        symlinks=(("/u", "/home/agent/f"),),
        repos=(RepoEntry(Path("/u"), None, Path("/mc")),),
        env=("A=m", "B=m"),
        env_file=(Path("/m.env"),),
        agents_settings={"fake": AgentSettings(skip_permissions=False)},
        git_name="Machine",
        git_email="m@x",
    )
    project = Config(allowlist=("b.com", "c.com"), denylist=("x.com",), env=("B=t",))
    local = Config(
        allowlist=("d.com",),
        denylist=("x.com", "y.com"),
        mounts=("l",),
        symlinks=(("/l", "/home/agent/f"),),
        repos=(RepoEntry(Path("/l"), "l", Path("/lc")),),
        env=("B=l",),
        env_file=(Path("/l.env"),),
        agents_settings={"fake": AgentSettings(skip_permissions=True)},
        git_name="Local",
    )
    merged = merge([user, project, local])
    assert merged == Config(
        allowlist=("a.com", "b.com", "c.com", "d.com"),
        denylist=("x.com", "y.com"),
        mounts=("m", "l"),
        # the last one wins
        symlinks=(("/u", "/home/agent/f"), ("/l", "/home/agent/f")),
        repos=(
            RepoEntry(Path("/u"), None, Path("/mc")),
            RepoEntry(Path("/l"), "l", Path("/lc")),
        ),
        env=("A=m", "B=m", "B=t", "B=l"),  # Docker keeps the last value of a name
        env_file=(Path("/m.env"), Path("/l.env")),
        agents_settings={"fake": AgentSettings(skip_permissions=True)},
        git_name="Local",
        git_email="m@x",
    )


def test_merge_agent_lists_follow_their_file():
    """Each file's top-level mounts and links, then its agents': a later file's top-level
    link beats an earlier file's agent link for the same path."""
    user = Config(
        mounts=("u",),
        symlinks=(("/u", "/home/agent/a"),),
        agents_settings={"fake": AgentSettings(
            mounts=("u-fake",), symlinks=(("/u-fake", "/home/agent/f"),),
        )},
    )  # fmt: skip
    local = Config(mounts=("l",), symlinks=(("/l", "/home/agent/f"),))
    merged = merge([user, Config(), local])
    assert merged.mounts_for(["fake"]) == ("u", "u-fake", "l")
    # the last one wins
    assert merged.symlinks_for(["fake"])[-1] == ("/l", "/home/agent/f")
    assert merged.mounts_for([]) == ("u", "l")


def test_merge_settings_last_file_wins():
    """git.* and skip_permissions: the last file that sets one wins; args append."""
    user = Config(
        git_name="Machine",
        git_email="m@x",
        agents_settings={"fake": AgentSettings(skip_permissions=False, args=("-m",))},
    )
    project = Config(
        git_name="Team",
        git_email="t@x",
        agents_settings={"fake": AgentSettings(skip_permissions=True, args=("-t",))},
    )
    local = Config(
        git_email="l@x", agents_settings={"fake": AgentSettings(args=("-l",))}
    )
    merged = merge([user, project, local])
    assert (merged.git_name, merged.git_email) == ("Team", "l@x")
    assert merged.agent_settings("fake") == AgentSettings(
        skip_permissions=True, args=("-m", "-t", "-l"), auth="project"
    )


def test_check_hostnames_unset_by_default(tmp_path):
    # None: no file sets it, which means true (containers.up)
    assert load_text(tmp_path, "").check_hostnames is None
    assert load_text(tmp_path, "firewall.check_hostnames = true").check_hostnames


@pytest.mark.parametrize(
    "files, want",
    [((False, None, None), False), ((None, False, True), True),
     ((True, False, None), False), ((None, None, None), None)],
)  # fmt: skip
def test_merge_check_hostnames_last_file_wins(files, want):
    configs = (Config(check_hostnames=v) for v in files)
    assert merge(configs).check_hostnames is want


def test_nested_containers_unset_by_default(tmp_path):
    # None: no file sets it, which means false
    assert load_text(tmp_path, "").nested_containers is None
    assert load_text(tmp_path, "nested_containers = true").nested_containers is True


@pytest.mark.parametrize(
    "files, want",
    [((True, None, None), True), ((None, True, False), False), ((None, None, None), None)],
)
def test_merge_nested_containers_last_file_wins(files, want):
    configs = (Config(nested_containers=v) for v in files)
    assert merge(configs).nested_containers is want


def test_merge_agent_settings_per_key():
    """A local [agent] table keeps the user's keys it does not set; args append."""
    user = Config(
        agents_settings={
            "fake": AgentSettings(
                skip_permissions=False,
                args=("-m",),
                mounts=("m",),
                symlinks=(("/u", "/a"),),
                allowlist=("m.example",),
            )
        }
    )
    local = Config(
        agents_settings={
            "fake": AgentSettings(
                args=("-l",), mounts=("l",), symlinks=(("/l", "/a"),),
                allowlist=("l.example",),
            )
        }
    )
    merged = merge([user, Config(), local])
    assert merged.agent_settings("fake") == AgentSettings(
        skip_permissions=False,
        args=("-m", "-l"),
        mounts=("m", "l"),
        symlinks=(("/u", "/a"), ("/l", "/a")),  # the last one wins
        allowlist=("m.example", "l.example"),
        auth="project",
    )


@pytest.mark.parametrize(
    "files, want",
    [
        (("shared", None), "shared"),
        (("shared", "project"), "project"),
        (("project", "shared"), "shared"),
        ((None, None), "project"),
    ],
)
def test_merge_agent_auth_last_file_wins(files, want):
    configs = [
        Config(agents_settings={"fake": AgentSettings(auth=v)} if v else {})
        for v in files
    ]
    assert merge(configs).agent_settings("fake").auth == want


# load: all three files, and the local file's git check


@pytest.fixture
def project(tmp_path, monkeypatch) -> tuple[Path, dict[str, str]]:
    """A repo with an isolated git config, and an env whose config dir is in tmp_path."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "host-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    (main / ".pandora").mkdir()
    for d in ("system", "user"):
        (tmp_path / d).mkdir()
    return main, {
        "HOME": str(tmp_path),
        "PANDORA_SYSTEM_CONFIG_DIR": str(tmp_path / "system"),
        "PANDORA_CONFIG_DIR": str(tmp_path / "user"),
    }


def test_load_merges_the_four_files_in_order(project):
    main, env = project
    (Path(env["PANDORA_SYSTEM_CONFIG_DIR"]) / "config.toml").write_text('env = ["A=s"]')
    (Path(env["PANDORA_CONFIG_DIR"]) / "config.toml").write_text('env = ["A=u"]')
    (main / PROJECT_FILE).write_text('env = ["A=p"]')
    (main / LOCAL_FILE).write_text('env = ["A=l"]')
    assert load(main, env).env == ("A=s", "A=u", "A=p", "A=l")


def test_load_layers_names_each_file(project):
    main, env = project
    (main / LOCAL_FILE).write_text('env = ["A=l"]')
    layers = load_layers(main, env)
    assert [(name, path) for name, path, _ in layers] == [
        ("system", Path(env["PANDORA_SYSTEM_CONFIG_DIR"]) / "config.toml"),
        ("user", Path(env["PANDORA_CONFIG_DIR"]) / "config.toml"),
        ("project", main / PROJECT_FILE),
        ("local", main / LOCAL_FILE),
    ]
    assert layers[3][2] == Config(env=("A=l",))
    assert merge(c for _, _, c in layers) == load(main, env)


def test_relative_paths_resolve_from_the_system_and_user_dirs(project):
    """System and user files: from their own dir; project and local: the repo root."""
    main, env = project
    system, user = Path(env["PANDORA_SYSTEM_CONFIG_DIR"]), Path(env["PANDORA_CONFIG_DIR"])
    (system / "config.toml").write_text('env_file = ["s.env"]')
    (user / "config.toml").write_text('env_file = ["../u.env"]')
    (main / PROJECT_FILE).write_text('env_file = ["p.env"]')
    (main / LOCAL_FILE).write_text('env_file = ["l.env"]')
    assert load(main, env).env_file == (
        system / "s.env", user / "../u.env", main / "p.env", main / "l.env",
    )  # fmt: skip


def test_system_config_dir():
    assert system_config_dir({}) == Path("/etc/pandora")
    assert system_config_dir({"PANDORA_SYSTEM_CONFIG_DIR": "/s"}) == Path("/s")
    assert system_config_dir({"PANDORA_SYSTEM_CONFIG_DIR": ""}) == Path("/etc/pandora")


def test_load_without_files_gives_defaults(project):
    main, env = project
    assert load(main, env) == Config()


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
    """Run `git config` with `args` in the current dir."""
    subprocess.run(["git", "config", *args], check=True)


def git_get(path: Path, key: str) -> str:
    """`key`'s value in the git config file at `path`."""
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
    write_gitconfig(out, repo, Config())
    assert git_get(out, "user.name") == name
    assert git_get(out, "user.email") == "a@b.c"


def test_gitconfig_git_calls_are_hardened(tmp_path, repo, git_calls):
    git_set("--global", "user.name", "A")
    git_set("--global", "user.email", "a@b.c")
    git_calls.clear()  # only Pandora's own calls
    write_gitconfig(tmp_path / "gitconfig", repo, Config())
    assert git_calls and all(c[: len(HOST_GIT)] == list(HOST_GIT) for c in git_calls)


def test_gitconfig_project_identity_wins(tmp_path, repo):
    """The identity git would use in the project: repo config and includeIf apply."""
    git_set("--global", "user.name", "Global")
    git_set("--global", "user.email", "g@x")
    git_set("--file", str(repo / ".git" / "config"), "user.email", "work@x")
    out = tmp_path / "gitconfig"
    write_gitconfig(out, repo, Config())
    assert git_get(out, "user.email") == "work@x"


def test_gitconfig_machine_override(tmp_path, repo):
    git_set("--global", "user.name", "Host")
    git_set("--global", "user.email", "h@x")
    out = tmp_path / "gitconfig"
    write_gitconfig(out, repo, Config(git_name="Host (agent)"))
    assert git_get(out, "user.name") == "Host (agent)"
    assert git_get(out, "user.email") == "h@x"


def test_gitconfig_regenerated(tmp_path, repo):
    git_set("--global", "user.name", "A")
    git_set("--global", "user.email", "a@x")
    out = tmp_path / "gitconfig"
    out.write_text("[user]\n\tname = Stale\n")
    write_gitconfig(out, repo, Config())
    assert git_get(out, "user.name") == "A"


def test_gitconfig_rewritten_in_place(tmp_path, repo):
    """Same inode: a running container's single-file bind mount sees the new identity."""
    git_set("--global", "user.name", "A")
    git_set("--global", "user.email", "a@x")
    out = tmp_path / "gitconfig"
    write_gitconfig(out, repo, Config())
    inode = out.stat().st_ino
    write_gitconfig(out, repo, Config(git_name="B"))
    assert out.stat().st_ino == inode
    assert git_get(out, "user.name") == "B"


def test_gitconfig_missing_identity_refused(tmp_path, repo):
    git_set("--global", "user.name", "A")
    out = tmp_path / "gitconfig"
    with pytest.raises(Error, match=r"user\.email.*git\.email"):
        write_gitconfig(out, repo, Config())
    assert not out.exists()


def test_gitconfig_empty_identity_refused(tmp_path, repo):
    git_set("--global", "user.name", "")
    git_set("--global", "user.email", "a@x")
    with pytest.raises(Error, match=r"user\.name.*git\.name"):
        write_gitconfig(tmp_path / "gitconfig", repo, Config())


# The files `init` writes


def header(system: str, user: str) -> str:
    """The header `init` writes at the top of a config file, naming these system and user
    config paths."""
    return f"""#:schema {config.SCHEMA_URL}
# Pandora configuration. Keys and examples: docs/reference/config.md in Pandora's repo
#
# Pandora reads four files, in this order:
#   {system}
#   {user}
#   <repo>/.pandora/config.toml
#   <repo>/.pandora/config.local.toml
# A setting in a later file wins; lists from every file are combined.
"""


def test_user_template_names_the_resolved_files(monkeypatch):
    env = {**ENV, "PANDORA_SYSTEM_CONFIG_DIR": "/s", "PANDORA_CONFIG_DIR": "/u"}
    text = config.user_template(env)
    assert text.startswith(header("/s/config.toml", "/u/config.toml") + "\n")


def test_user_template_loads_with_the_log_dir_written_out(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / 'st "q"'))  # quoted as TOML
    text = config.user_template(ENV)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "moved"))
    c = load_text(tmp_path, text)
    assert c == Config(log_dir=tmp_path / 'st "q"' / "pandora")  # frozen at init
    assert c.log_dir_for("k") == tmp_path / 'st "q"' / "pandora" / "k"


def test_project_template_names_the_default_files():
    """Committed: the default paths, not this host's."""
    text = config.project_template()
    assert text.startswith(
        header("/etc/pandora/config.toml", "~/.config/pandora/config.toml") + "\n"
    )


def test_project_template_allows_nothing_as_written(tmp_path):
    assert load_text(tmp_path, config.project_template()) == Config()


def test_project_template_github_example(tmp_path):
    lines = config.project_template().splitlines()
    start = lines.index("# firewall.allowlist = [")
    end = lines.index("# ]", start)
    lines[start : end + 1] = [
        line.removeprefix("# ") for line in lines[start : end + 1]
    ]
    lines.remove("firewall.allowlist = []")  # the example replaces the empty list
    assert load_text(tmp_path, "\n".join(lines)).allowlist == (
        "github.com",  # covers api. and codeload.
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
    )


def test_images_build_unset_by_default(tmp_path):
    # None: no file sets it, which means pull
    assert load_text(tmp_path, "").images_build is None
    assert load_text(tmp_path, "[images]\nbuild = true").images_build is True


@pytest.mark.parametrize(
    "files, want",
    [((True, None, None), True), ((None, True, False), False), ((None, None, None), None)],
)
def test_merge_images_build_last_file_wins(files, want):
    configs = (Config(images_build=v) for v in files)
    assert merge(configs).images_build is want


def test_an_empty_agent_table_sets_nothing(tmp_path):
    assert load_text(tmp_path, "[fake]\n") == Config()


# docs/reference/config.md


def test_docs_key_table_lists_every_key():
    """config.md's quick reference names each key the parser accepts, once."""
    text = (Path(__file__).parents[1] / "docs" / "reference" / "config.md").read_text()
    table = text.split("## Quick reference", 1)[1].split("\n## ", 1)[0]
    keys = [m[1] for m in re.finditer(r"^\| `([^`]+)` \|", table, re.MULTILINE)]
    assert sorted(keys) == sorted(config.key_names())


def test_session_limits_and_their_defaults(tmp_path):
    c = load_text(tmp_path, "[session]\nrequest_timeout = 3\nmax_connections = 4")
    assert (c.request_timeout(), c.max_connections()) == (3, 4)
    assert (Config().request_timeout(), Config().max_connections()) == (10, 32)
    merged = merge([c, Config(session_max_connections=8)])  # the last file wins
    assert (merged.request_timeout(), merged.max_connections()) == (3, 8)


def test_session_end_limits_and_their_defaults(tmp_path):
    c = load_text(tmp_path, "[session]\ngit_push_fetch_timeout = 30\nstop_grace_period = 5")
    assert (c.push_fetch_timeout(), c.stop_grace_period()) == (30, 5)
    assert (Config().push_fetch_timeout(), Config().stop_grace_period()) == (10, 2)
    merged = merge([c, Config(session_stop_grace_period=1)])  # the last file wins
    assert (merged.push_fetch_timeout(), merged.stop_grace_period()) == (30, 1)


@pytest.mark.parametrize(
    "entry, want",
    [
        ("3000", Port("127.0.0.1", 3000, 3000)),  # loopback unless an address is given
        ("8080:80", Port("127.0.0.1", 8080, 80)),
        ("0.0.0.0:5173:5173", Port("0.0.0.0", 5173, 5173)),
        ("[::1]:3000:3001", Port("::1", 3000, 3001)),
        ("3000/tcp", Port("127.0.0.1", 3000, 3000)),  # Docker's protocol suffix
    ],
)
def test_ports_entries(tmp_path, entry, want):
    assert load_text(tmp_path, f'ports = ["{entry}"]').ports == (want,)


@pytest.mark.parametrize(
    "entry, message",
    [
        ("3000/udp", "TCP only"),
        ("3000-3005", "not"),
        ("0", "1-65535"),
        ("70000", "1-65535"),
        ("8080:0", "1-65535"),
        ("localhost:3000:3000", "an IP address"),
        ("::1:3000:3000", "not"),  # IPv6 needs brackets
        ("[127.0.0.1]:3000:3000", "not"),
        ("1:2:3:4", "not"),
        ("", "not"),
    ],
)
def test_ports_bad_entries(tmp_path, entry, message):
    with pytest.raises(Error, match=f"ports entry {re.escape(repr(entry))}.*{message}"):
        load_text(tmp_path, f'ports = ["{entry}"]')


def test_merge_ports_appended_a_host_port_last_wins():
    user = Config(ports=(Port("127.0.0.1", 3000, 3000), Port("127.0.0.1", 8080, 80)))
    local = Config(ports=(Port("127.0.0.1", 3000, 4000), Port("::1", 3000, 3000)))
    assert merge([user, local]).ports == (
        Port("127.0.0.1", 3000, 4000),
        Port("127.0.0.1", 8080, 80),
        Port("::1", 3000, 3000),
    )


def test_post_start_lines(tmp_path):
    cfg = load_text(tmp_path, 'post_start = ["uv sync", "[ -d node_modules ] || npm ci"]')
    assert cfg.post_start == ("uv sync", "[ -d node_modules ] || npm ci")


def test_post_start_refuses_a_non_list(tmp_path):
    assert "post_start must be a list of strings" in refused(tmp_path, 'post_start = "x"')


def test_merge_post_start_appended_in_file_order():
    files = [Config(post_start=("a",)), Config(), Config(post_start=("b", "c"))]
    assert merge(files).post_start == ("a", "b", "c")


def test_instance_and_images_dockerfile_parse_and_merge(tmp_path):
    cfg = load_text(
        tmp_path, 'instance = "codex"\nimages.dockerfile = ".pandora/Dockerfile.codex"\n'
    )
    assert cfg.instance == "codex"
    assert cfg.images_dockerfile == MAIN / ".pandora" / "Dockerfile.codex"
    assert merge([cfg, Config(instance="other")]).instance == "other"
    assert (
        merge([cfg, Config(images_dockerfile=MAIN / "Df")]).images_dockerfile
        == MAIN / "Df"
    )


def test_instance_and_images_dockerfile_validation(tmp_path):
    assert "instance must be a string" in refused(tmp_path, "instance = 1")
    assert "invalid instance name" in refused(tmp_path, 'instance = "a.b"')
    assert "images.dockerfile must be a non-empty string" in refused(
        tmp_path, 'images.dockerfile = ""'
    )
    assert "images.dockerfile must be a non-empty string" in refused(
        tmp_path, "images.dockerfile = 1"
    )


def test_instances_tables_parse_and_validate_eagerly(tmp_path):
    cfg = load_text(
        tmp_path,
        """
        [instances.codex]
        dest = "codex-ws"
        env = ["A=1"]
        images.build = true
        images.dockerfile = ".pandora/Dockerfile.codex"
        firewall.allowlist = ["api.openai.com"]
        git.name = "Codex"
        log.max_file = 9
        session.request_timeout = 20

        [instances.codex.fake]
        args = ["--model", "o3"]
        skip_permissions = false

        [instances.empty]
        """,
    )
    assert set(cfg.instances) == {"codex"}  # empty table sets nothing
    codex = cfg.instances["codex"]
    assert codex.dest == "codex-ws"
    assert codex.env == ("A=1",)
    assert codex.images_build is True
    assert codex.images_dockerfile == MAIN / ".pandora/Dockerfile.codex"
    assert codex.allowlist == ("api.openai.com",)
    assert codex.git_name == "Codex"
    assert codex.log_max_file == 9
    assert codex.session_request_timeout == 20
    assert codex.agents_settings["fake"].args == ("--model", "o3")
    assert codex.agents_settings["fake"].skip_permissions is False

    assert "invalid instance name" in refused(tmp_path, '[instances."Bad.Name"]\nenv = ["A=1"]')
    assert "instances.codex must be a table" in refused(tmp_path, "instances.codex = 1")
    assert "cannot be set inside an instance table" in refused(
        tmp_path, '[instances.codex]\ninstance = "other"'
    )
    assert "cannot be set inside an instance table" in refused(
        tmp_path, '[instances.codex.instances.sub]\nenv = ["A=1"]'
    )
    assert "unknown key instances.codex.bogus" in refused(
        tmp_path, "[instances.codex]\nbogus = 1"
    )


def test_load_layers_merges_instance_overrides_after_all_base_layers(project):
    main, env = project
    user = Path(env["PANDORA_CONFIG_DIR"])
    (user / "config.toml").write_text(
        'firewall.allowlist = ["user.example"]\n'
        '[instances.codex]\n'
        'git.name = "User Codex"\n'
        'firewall.allowlist = ["api.openai.com"]\n'
        'env = ["FROM=user-inst"]\n'
    )
    (main / PROJECT_FILE).write_text(
        'git.name = "Project Base"\n'
        'firewall.denylist = ["blocked.example"]\n'
        'env = ["FROM=proj-base"]\n'
        '[instances.codex]\n'
        'firewall.allowlist = ["blocked.example", "extra.example"]\n'
    )
    (main / LOCAL_FILE).write_text(
        '[instances.codex]\n'
        'env = ["FROM=local-inst"]\n'
    )

    layers = load_layers(main, env, instance="codex")
    assert [name for name, _, _ in layers] == [
        "system",
        "user",
        "project",
        "local",
        "user [instances.codex]",
        "project [instances.codex]",
        "local [instances.codex]",
    ]
    merged = load(main, env, instance="codex")
    assert merged.git_name == "User Codex"  # user instance override beats project base
    assert merged.env == ("FROM=proj-base", "FROM=user-inst", "FROM=local-inst")
    assert merged.allowlist == ("user.example", "api.openai.com", "blocked.example", "extra.example")
    assert merged.denylist == ("blocked.example",)
    # Base load without instance ignores [instances.codex]
    base = load(main, env)
    assert base.git_name == "Project Base"
    assert base.env == ("FROM=proj-base",)
    assert base.allowlist == ("user.example",)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/home/agent/.gemini", "/home/agent/.gemini"),
        ("/home/agent/.gemini/", "/home/agent/.gemini"),
        ("//home/agent/.gemini/", "/home/agent/.gemini"),
        ("/home/agent/./.gemini/../.gemini/", "/home/agent/.gemini"),
        ("//", "/"),
        ("/", "/"),
    ],
)
def test_clean_mount_path(raw, expected):
    assert config.clean_mount_path(raw) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("type=volume,src=v,dst=/home/agent/.gemini", "/home/agent/.gemini"),
        ("type=volume,src=v,destination=/home/agent/.gemini/", "/home/agent/.gemini"),
        ("type=bind,src=/h,target=//home/agent/./.gemini/", "/home/agent/.gemini"),
        ("type=tmpfs,DST=/home/agent/.gemini/", "/home/agent/.gemini"),
        ("type=tmpfs,Target=/home/agent/.claude/", "/home/agent/.claude"),
        ('type=bind,"src=/a,b","dst=/opt/a,b/"', "/opt/a,b"),
        ("type=volume,src=v,dst=~/.gemini", "~/.gemini"),
        ("type=volume,src=v,dst=/a,dst=/b/", "/b"),
        ("type=volume,src=v", None),
        ("type=volume,src=v,dst=", None),
        ("", None),
        ("type=volume,src=v,dst=a\nb", None),
    ],
)
def test_mount_dst(spec, expected):
    assert config.mount_dst(spec) == expected


def test_mounts_for_dedup_last_wins_across_layers_and_agents():
    user = Config(
        mounts=(
            "type=volume,src=u-top,dst=/home/agent/.gemini/",
            "u-malformed",
        ),
        agents_settings={
            "fake": AgentSettings(mounts=("type=volume,src=u-fake,target=/home/agent/.gemini",)),
            "other": AgentSettings(mounts=("type=volume,src=other,destination=/home/agent/.gemini",)),
        },
    )
    local = Config(
        mounts=("type=bind,src=/h/g,destination=/home/agent/.gemini",),
    )
    merged = merge([user, local])
    # Installed ["fake"]: local's destination=/home/agent/.gemini overrides earlier ones;
    # malformed entry without dst stays untouched in order.
    assert merged.mounts_for(["fake"]) == (
        "u-malformed",
        "type=bind,src=/h/g,destination=/home/agent/.gemini",
    )
    # Without local, within user, fake's agent mount overrides user's top-level mount.
    assert user.mounts_for(["fake"]) == (
        "u-malformed",
        "type=volume,src=u-fake,target=/home/agent/.gemini",
    )
    # Uninstalled agent ("other") must not clobber top-level mount.
    assert user.mounts_for([]) == (
        "type=volume,src=u-top,dst=/home/agent/.gemini/",
        "u-malformed",
    )


def test_mounts_for_dedup_with_instance_override(project):
    main, env = project
    user = Path(env["PANDORA_CONFIG_DIR"])
    (user / "config.toml").write_text(
        'mounts = ["type=volume,src=shared-fake,dst=/home/agent/.fake"]\n'
    )
    (main / LOCAL_FILE).write_text(
        '[instances.isolated]\n'
        'mounts = ["type=tmpfs,target=/home/agent/.fake/"]\n'
    )
    base_cfg = load(main, env)
    assert base_cfg.mounts_for(["fake"]) == (
        "type=volume,src=shared-fake,dst=/home/agent/.fake",
    )
    inst_cfg = load(main, env, instance="isolated")
    assert inst_cfg.mounts_for(["fake"]) == (
        "type=tmpfs,target=/home/agent/.fake/",
    )


# the JSON schema

DOCS = Path(__file__).parents[1] / "docs" / "reference" / "config.md"
SCHEMA = json.loads((Path(__file__).parents[1] / "config.schema.json").read_text())
_SCHEMA_TYPES = {
    "string": {"type": "string"},
    "path": {"type": "string"},
    "size": {"type": "string"},
    "bool": {"type": "boolean"},
    "int": {"type": "integer", "minimum": 1},
    "string[]": {"type": "array", "items": {"type": "string"}},
    "path[]": {"type": "array", "items": {"type": "string"}},
}


def _schema_keys() -> dict[str, dict]:
    """Every key's schema, named as key_names() names it."""
    keys = {}

    def walk(props: dict, prefix: str) -> None:
        for name, sub in props.items():
            if sub.get("type") == "object" and "properties" in sub:
                walk(sub["properties"], f"{prefix}{name}.")
            else:
                keys[prefix + name] = sub

    agent = SCHEMA["definitions"]["agent"]
    walk({k: v for k, v in SCHEMA["properties"].items() if k not in agents.names()}, "")
    walk(agent["properties"], "<agent>.")
    keys["instances.<name>.<key>"] = keys.pop("instances")
    return keys


def _documented_types() -> dict[str, str]:
    table = DOCS.read_text().split("## Quick reference", 1)[1].split("\n## ", 1)[0]
    rows = re.finditer(r"^\| `([^`]+)` \| ([^|]+) \|", table, re.MULTILINE)
    return {m[1]: m[2].strip() for m in rows}


def _validate(data: dict) -> list[str]:
    return [e.message for e in jsonschema.Draft7Validator(SCHEMA).iter_errors(data)]


def test_schema_is_valid_draft_07():
    jsonschema.Draft7Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "http://json-schema.org/draft-07/schema#"
    assert SCHEMA["$id"] == config.SCHEMA_URL


def test_schema_has_every_key_and_agent():
    assert set(_schema_keys()) == config.key_names()
    ref = {"$ref": "#/definitions/agent"}
    agent_tables = {k for k, v in SCHEMA["properties"].items() if v == ref}
    assert agent_tables == set(agents.names())


def test_schema_types_are_the_documented_types():
    keys = _schema_keys()
    documented = _documented_types()
    assert documented.pop("instances.<name>.<key>") == "table"
    for name, type_ in documented.items():
        shape = {k: v for k, v in keys[name].items() if k in ("type", "items", "minimum")}
        assert shape == _SCHEMA_TYPES[type_], name
    assert keys["<agent>.auth"]["enum"] == ["project", "shared"]


def test_schema_defaults_are_pandoras_defaults():
    defaults = json.loads(cli.config_defaults("json"))
    flat = dict(cli._flat({k: v for k, v in defaults.items() if k not in agents.names()}))
    flat |= {f"<agent>.{k}": v for k, v in cli._flat(defaults["claude"])}
    keys = _schema_keys()
    for name, value in flat.items():
        assert keys[name].get("default") == value, name


def test_schema_descriptions_link_to_a_config_md_heading():
    def slug(heading: str) -> str:  # GitHub's anchor rule
        return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")

    headings = re.findall(r"^#+ (.+)$", DOCS.read_text(), re.MULTILINE)
    anchors = {slug(h) for h in headings}
    for name, sub in _schema_keys().items():
        desc = sub["description"]
        m = re.search(r"docs/reference/config\.md#([\w-]+)\)?$", desc)
        assert m and m[1] in anchors, (name, desc)


def test_schema_instance_names_follow_the_instance_rule():
    (pattern,) = SCHEMA["properties"]["instances"]["patternProperties"]
    for name in ["a", "dev-2", "x_y", "a" * INSTANCE_MAX_LEN]:
        assert re.search(pattern, name), name
    for name in ["", "-a", "A", "a.b", "a" * (INSTANCE_MAX_LEN + 1)]:
        assert not re.search(pattern, name), name


def test_schema_accepts_what_pandora_writes(monkeypatch):
    monkeypatch.setattr(config, "state_home", lambda: Path("/home/u/.local/state/pandora"))
    for text in [
        config.user_template(ENV),
        config.project_template(),
        cli.config_defaults("toml"),
    ]:
        assert text.splitlines()[0] == f"#:schema {config.SCHEMA_URL}"
        assert _validate(tomllib.loads(text)) == []


def test_schema_accepts_instance_overrides():
    data = {"instance": "dev", "instances": {"dev": {"dest": "d", "claude": {"args": ["-c"]}}}}
    assert _validate(data) == []


@pytest.mark.parametrize(
    "data",
    [
        {"unknown": 1},
        {"cluade": {}},
        {"claude": {"auth": "everyone"}},
        {"claude": {"firewall": {"denylist": []}}},
        {"firewall": {"allowlist": "github.com"}},
        {"log": {"max_file": 0}},
        {"instances": {"dev": {"instance": "x"}}},
        {"instances": {"dev": {"instances": {}}}},
        {"instances": {"Dev": {}}},
    ],
)
def test_schema_rejects_what_pandora_rejects(data):
    assert _validate(data) != []
