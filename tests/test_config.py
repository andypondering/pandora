"""Tests for the config files (load, validate, merge, the local file's git check) and the
gitconfig."""

import subprocess
from pathlib import Path

import pytest

from pandora import HOST_GIT, Error, config
from pandora.config import (
    LOCAL_FILE,
    TEAM_FILE,
    AgentSettings,
    Config,
    RepoEntry,
    config_dir,
    load,
    load_file,
    merge,
    write_gitconfig,
)

ENV = {"HOME": "/home/u", "DATA": "/data"}
MAIN = Path("/repo")  # the main worktree relative paths resolve from


@pytest.fixture(autouse=True)
def fake_agent(monkeypatch):
    """A test-only agent, so agent keys are tested without real agent definitions."""
    monkeypatch.setattr(config, "KNOWN_AGENTS", ("fake",))
    monkeypatch.setattr(config.agents, "config_section", lambda n: SECTION)


SECTION = (  # the fake agent's config-section.toml: its keys, under its [fake] header
    "# skip_permissions = false  # fake's own note\n"
    "# fake: your fake files\n"
    '# mounts = ["type=bind,src=/path/to/fake,dst=/mnt/fake,readonly"]\n'
    '# links = ["/mnt/fake/rc:~/.fakerc"]\n'
    '# args = ["--settings", "/mnt/fake/settings.json"]\n'
    '# firewall.allowlist = ["fake.example"]  # fake: its provider\n'
)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def load_text(tmp_path: Path, text: str, kind="machine", env=ENV) -> Config:
    return load_file(write(tmp_path, text), kind, env, MAIN)


def refused(tmp_path: Path, text: str, kind="machine", env=ENV) -> str:
    with pytest.raises(Error) as e:
        load_text(tmp_path, text, kind, env)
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


@pytest.mark.parametrize("kind", ["machine", "team", "local"])
def test_missing_file_gives_defaults(tmp_path, kind):
    assert load_file(tmp_path / "config.toml", kind, ENV, MAIN) == Config()


def test_empty_file_gives_defaults(tmp_path):
    c = load_text(tmp_path, "")
    assert c == Config()
    assert c.init_base_image == "pandora:1"
    assert c.init_agents == ()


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
    assert Config().agent_settings("fake") == AgentSettings(skip_permissions=True)


def test_agent_args(tmp_path):
    c = load_text(tmp_path, '[fake]\nargs = ["--settings", "/mnt/fake/s.json"]')
    assert c.agent_settings("fake") == AgentSettings(
        skip_permissions=True, args=("--settings", "/mnt/fake/s.json")
    )


def test_agent_mounts_and_links(tmp_path):
    """As the top-level keys: bind sources made absolute, ~ made the agent's home."""
    c = load_text(
        tmp_path,
        '[fake]\nmounts = ["type=bind,src=~/f,dst=/mnt/f,readonly"]\n'
        'links = ["/mnt/f/rc:~/.fakerc"]',
    )
    assert c.mounts == ()
    assert c.agent_settings("fake") == AgentSettings(
        skip_permissions=True,
        mounts=("type=bind,src=/home/u/f,dst=/mnt/f,readonly",),
        links=(("/mnt/f/rc", "/home/agent/.fakerc"),),
    )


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
        links=(("/top", "/home/agent/top"),),
        agents_settings={
            "fake": AgentSettings(
                mounts=("type=volume,src=f,dst=/f",), links=(("/f", "/home/agent/f"),)
            ),
            "other": AgentSettings(mounts=("type=volume,src=o,dst=/o",)),
        },
    )
    assert c.mounts_for(["fake"]) == (
        "type=volume,src=top,dst=/top",
        "type=volume,src=f,dst=/f",
    )
    assert c.links_for(["fake"]) == (
        ("/top", "/home/agent/top"),
        ("/f", "/home/agent/f"),
    )
    assert c.mounts_for([]) == ("type=volume,src=top,dst=/top",)


# values


def test_full_machine_config(tmp_path):
    c = load_text(
        tmp_path,
        """
mounts = ["type=bind,src=~/my,dst=/opt/my,readonly", "type=volume,src=v,dst=/v"]
env = ["FOO=bar", "HOST_ONLY"]
env_file = ["~/a.env"]
[init]
base_image = "pandora:1"
agents = ["fake"]
[firewall]
allowlist = ["Example.com", "pypi.org"]
[git]
name = "Agent"
email = "a@b.c"
[fake]
skip_permissions = false
""",
    )
    assert c.init_base_image == "pandora:1"
    assert c.allowlist == ("example.com", "pypi.org")
    assert c.mounts == (
        "type=bind,src=/home/u/my,dst=/opt/my,readonly",
        "type=volume,src=v,dst=/v",
    )
    assert c.env == ("FOO=bar", "HOST_ONLY")
    assert c.env_file == (Path("/home/u/a.env"),)
    assert c.git_name == "Agent"
    assert c.git_email == "a@b.c"
    assert c.init_agents == ("fake",)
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


@pytest.mark.parametrize("kind", ["machine", "team", "local"])
def test_denylist_normalized_as_the_allowlist_in_every_file(tmp_path, kind):
    text = '[firewall]\ndenylist = ["Example.COM", "2001:DB8::1"]'
    assert load_text(tmp_path, text, kind).denylist == ("example.com", "2001:db8::1")


def test_denylist_entry_checked(tmp_path):
    with pytest.raises(Error, match=r"denylist entry 'not a domain'"):
        load_text(tmp_path, '[firewall]\ndenylist = ["not a domain"]')


# mounts: only a bind's source is rewritten


def mount(tmp_path: Path, spec: str) -> str:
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
        ("init = 1", "init"),
        ("[init]\nnope = 1", "init.nope"),
        ("[init]\nbase_image = 1", "init.base_image"),
        ('[init]\nbase_image = ""', "init.base_image"),
        ('[init]\nagents = "fake"', "init.agents"),
        ('[init]\nagents = ["nope"]', "nope"),
        ("[log]\nnope = 1", "log.nope"),
        ("[log]\ndir = 1", "log.dir"),
        ('[log]\ndir = ""', "log.dir"),
        ('[log]\ndir = "$UNSET/x"', "UNSET"),
        ("[log]\nmax_size = 20", "log.max_size"),
        ('[log]\nmax_size = "20x"', "20x"),
        ('[log]\nmax_size = "0"', "log.max_size"),
        ('[log]\nmax_size = "-2"', "-2"),
        ("[log]\nmax_file = 0", "log.max_file"),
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
        ('[fake]\nargs = "--x"', "fake.args"),
        ("[fake]\nargs = [1]", "fake.args"),
        ("fake = 1", "fake"),
        ("[nope]\nskip_permissions = true", "nope"),
        ("[git]\nnope = 1", "git.nope"),
        ("[firewall]\ncheck_hostnames = 1", "firewall.check_hostnames"),
        ("[git]\nname = 1", "git.name"),
        ('[git]\nemail = ""', "git.email"),
    ],
)
def test_refused(tmp_path, text, words):
    assert words in refused(tmp_path, text)


# links: "target:link", ~ is the agent's home


def test_links(tmp_path):
    c = load_text(
        tmp_path,
        'links = ["/mnt/agy/settings.json:~/.gemini/antigravity-cli/settings.json",'
        ' "/mnt/tool:/home/agent/.config/tool"]',
    )
    assert c.links == (
        ("/mnt/agy/settings.json", "/home/agent/.gemini/antigravity-cli/settings.json"),
        ("/mnt/tool", "/home/agent/.config/tool"),
    )


@pytest.mark.parametrize(
    "entry", ["/a", "/a:/b:/c", ":/b", "/a:", "a:/b", "/a:b", "~x:/b", "/a:~x/b"]
)
def test_link_entry_refused(tmp_path, entry):
    assert repr(entry) in refused(tmp_path, f"links = ['{entry}']")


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
    assert 'links = ["/workspaces/backend:/opt/app"]' in error


@pytest.mark.parametrize("kind", ["machine", "team", "local"])
def test_repos_accepted_in_every_file(tmp_path, kind):
    assert load_text(tmp_path, 'repos = ["x"]', kind).repos[0].dest is None


# the team and local files


def test_team_values(tmp_path):
    c = load_text(
        tmp_path,
        'env = ["FOO=x"]\n[firewall]\nallowlist = ["PyPI.org", "1.2.3.4"]',
        "team",
    )
    assert c == Config(allowlist=("pypi.org", "1.2.3.4"), env=("FOO=x",))


@pytest.mark.parametrize("kind", ["team", "local"])
def test_project_files_set_log(tmp_path, kind):
    c = load_text(tmp_path, '[log]\nmax_size = "1k"\nmax_file = 1', kind)
    assert (c.log_max_size, c.log_max_file) == ("1k", 1)


def test_log_keys_last_file_wins():
    machine = Config(log_max_size="1g", log_max_file=2, log_dir=Path("/m"))
    team = Config(log_max_size="1k", log_dir=Path("/t"))
    merged = merge(machine, team, Config())
    assert (merged.log_max_size, merged.log_max_file) == ("1k", 2)
    assert merged.log_dir == Path("/t")


@pytest.mark.parametrize(
    "value, resolved",
    [("logs", "/repo/logs"), ("~/logs", "/home/u/logs"), ("$DATA/logs", "/data/logs"),
     ("/var/log/pandora", "/var/log/pandora")],
)  # fmt: skip
def test_log_dir_resolves_as_paths_do(tmp_path, value, resolved):
    c = load_text(tmp_path, f'log.dir = "{value}"', "team")
    assert c.log_dir == Path(resolved)
    assert c.log_dir_for("proj-1") == Path(resolved) / "proj-1"


def test_log_dir_defaults_to_pandoras_state_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert Config().log_dir_for("proj-1") == tmp_path / "pandora" / "proj-1"


@pytest.mark.parametrize("kind", ["team", "local"])
@pytest.mark.parametrize("text", ["[init]\nagents = []", "init.base_image = 'x'"])
def test_only_the_machine_config_sets_init(tmp_path, kind, text):
    msg = refused(tmp_path, text, kind)
    assert "[init] is read only from Pandora's machine config" in msg
    assert str(config.config_dir(ENV) / "config.toml") in msg
    assert ".pandora/Dockerfile" in msg  # where an existing project's choice lives


@pytest.mark.parametrize("kind", ["team", "local"])
def test_unknown_key_refused_in_project_files(tmp_path, kind):
    assert "nope" in refused(tmp_path, "nope = 1", kind)


@pytest.mark.parametrize("kind", ["team", "local"])
def test_project_files_take_every_project_key(tmp_path, kind):
    c = load_text(
        tmp_path,
        """
mounts = ["type=bind,src=x,dst=/x,readonly"]
env = ["HOST_ONLY"]
env_file = ["a.env"]
links = ["/x/f:~/f"]
[firewall]
allowlist = ["a.com"]
check_hostnames = false
[git]
name = "Me"
[fake]
skip_permissions = false
""",
        kind,
    )
    assert c.mounts == ("type=bind,src=/repo/x,dst=/x,readonly",)
    assert c.env == ("HOST_ONLY",)
    assert c.env_file == (Path("/repo/a.env"),)
    assert c.links == (("/x/f", "/home/agent/f"),)
    assert c.allowlist == ("a.com",)
    assert c.check_hostnames is False
    assert c.git_name == "Me"
    assert c.agent_settings("fake").skip_permissions is False


# merge


def test_merge_in_order_machine_team_local():
    machine = Config(
        init_base_image="img",
        init_agents=("fake",),
        allowlist=("a.com", "b.com"),
        mounts=("m",),
        links=(("/m", "/home/agent/f"),),
        repos=(RepoEntry(Path("/m"), None, Path("/mc")),),
        env=("A=m", "B=m"),
        env_file=(Path("/m.env"),),
        agents_settings={"fake": AgentSettings(skip_permissions=False)},
        git_name="Machine",
        git_email="m@x",
    )
    team = Config(allowlist=("b.com", "c.com"), denylist=("x.com",), env=("B=t",))
    local = Config(
        allowlist=("d.com",),
        denylist=("x.com", "y.com"),
        mounts=("l",),
        links=(("/l", "/home/agent/f"),),
        repos=(RepoEntry(Path("/l"), "l", Path("/lc")),),
        env=("B=l",),
        env_file=(Path("/l.env"),),
        agents_settings={"fake": AgentSettings(skip_permissions=True)},
        git_name="Local",
    )
    merged = merge(machine, team, local)
    assert merged == Config(
        init_base_image="img",
        init_agents=("fake",),
        allowlist=("a.com", "b.com", "c.com", "d.com"),
        denylist=("x.com", "y.com"),
        mounts=("m", "l"),
        links=(("/m", "/home/agent/f"), ("/l", "/home/agent/f")),  # the last one wins
        repos=(
            RepoEntry(Path("/m"), None, Path("/mc")),
            RepoEntry(Path("/l"), "l", Path("/lc")),
        ),
        env=("A=m", "B=m", "B=t", "B=l"),  # Docker keeps the last value of a name
        env_file=(Path("/m.env"), Path("/l.env")),
        agents_settings={"fake": AgentSettings(skip_permissions=True)},
        git_name="Local",
        git_email="m@x",
    )


def test_merge_settings_last_file_wins():
    """git.* and skip_permissions: the last file that sets one wins; args append."""
    machine = Config(
        git_name="Machine",
        git_email="m@x",
        agents_settings={"fake": AgentSettings(skip_permissions=False, args=("-m",))},
    )
    team = Config(
        git_name="Team",
        git_email="t@x",
        agents_settings={"fake": AgentSettings(skip_permissions=True, args=("-t",))},
    )
    local = Config(
        git_email="l@x", agents_settings={"fake": AgentSettings(args=("-l",))}
    )
    merged = merge(machine, team, local)
    assert (merged.git_name, merged.git_email) == ("Team", "l@x")
    assert merged.agent_settings("fake") == AgentSettings(
        skip_permissions=True, args=("-m", "-t", "-l")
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
    assert merge(*configs).check_hostnames is want


def test_merge_agent_settings_per_key():
    """A local [agent] table keeps the machine's keys it does not set; args append."""
    machine = Config(
        agents_settings={
            "fake": AgentSettings(
                skip_permissions=False,
                args=("-m",),
                mounts=("m",),
                links=(("/m", "/a"),),
                allowlist=("m.example",),
            )
        }
    )
    local = Config(
        agents_settings={
            "fake": AgentSettings(
                args=("-l",), mounts=("l",), links=(("/l", "/a"),),
                allowlist=("l.example",),
            )
        }
    )
    merged = merge(machine, Config(), local)
    assert merged.agent_settings("fake") == AgentSettings(
        skip_permissions=False,
        args=("-m", "-l"),
        mounts=("m", "l"),
        links=(("/m", "/a"), ("/l", "/a")),  # the last one wins
        allowlist=("m.example", "l.example"),
    )


# load: all three files, and the local file's git check


@pytest.fixture
def project(tmp_path, monkeypatch) -> tuple[Path, dict[str, str]]:
    """A repo with an isolated git config, and an env whose config dir is in tmp_path."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "host-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    main = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    (main / ".pandora").mkdir()
    machine = tmp_path / "machine"
    machine.mkdir()
    return main, {"HOME": str(tmp_path), "PANDORA_CONFIG_DIR": str(machine)}


def test_load_merges_the_three_files(project):
    main, env = project
    (Path(env["PANDORA_CONFIG_DIR"]) / "config.toml").write_text('env = ["A=m"]')
    (main / TEAM_FILE).write_text('env = ["A=t"]')
    (main / LOCAL_FILE).write_text('env = ["A=l"]')
    assert load(main, env).env == ("A=m", "A=t", "A=l")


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


# The project config template `init` writes


def load_team(tmp_path: Path, text: str) -> Config:
    return load_file(write(tmp_path, text), "team", ENV, MAIN)


def test_project_template_allows_nothing_as_written(tmp_path):
    assert load_team(tmp_path, config.project_template()) == Config()


def test_project_template_github_example(tmp_path):
    lines = config.project_template().splitlines()
    start = lines.index("# firewall.allowlist = [")
    end = lines.index("# ]", start)
    lines[start : end + 1] = [
        line.removeprefix("# ") for line in lines[start : end + 1]
    ]
    lines.remove("firewall.allowlist = []")  # the example replaces the empty list
    assert load_team(tmp_path, "\n".join(lines)).allowlist == (
        "github.com",  # covers api. and codeload.
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
    )


def test_project_template_env_example(tmp_path):
    text = config.project_template().replace(
        '# env = ["KEY=value"]', 'env = ["KEY=value"]'
    )
    assert load_team(tmp_path, text).env == ("KEY=value",)


# The machine and local templates `init` writes


def test_project_template_check_hostnames_example(tmp_path):
    text = uncomment(config.project_template(), "firewall.check_hostnames = false")
    assert load_team(tmp_path, text).check_hostnames is False


def uncomment(text: str, line: str) -> str:
    assert f"# {line}\n" in text
    return text.replace(f"# {line}\n", f"{line}\n")


def test_machine_template_loads_as_defaults_with_the_log_dir_written_out(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / 'st "q"'))  # quoted as TOML
    text = config.machine_template()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "moved"))
    c = load_text(tmp_path, text)
    assert c == Config(log_dir=tmp_path / 'st "q"' / "pandora")  # frozen at init
    assert c.log_dir_for("k") == tmp_path / 'st "q"' / "pandora" / "k"


def test_local_template_comments_the_log_dir_out():
    assert '\n# log.dir = "~/logs/pandora"\n' in config.local_template()


@pytest.mark.parametrize("kind", ["machine", "local"])
def test_template_log_examples_are_the_defaults(tmp_path, kind):
    text = config.machine_template() if kind == "machine" else config.local_template()
    for line in ('log.max_size = "20m"', "log.max_file = 5"):
        text = uncomment(text, line)
    c = load_text(tmp_path, text, kind)
    assert (c.log_size(), c.log_files()) == (Config().log_size(), Config().log_files())


def test_machine_template_lists_valid_agents():
    assert '# init.agents = ["fake"]\ninit.agents = []\n' in config.machine_template()


def test_local_template_loads_as_empty(tmp_path):
    assert load_text(tmp_path, config.local_template(), "local") == Config()


def test_local_template_has_no_machine_only_key():
    assert "base_image" not in config.local_template()
    assert "agents =" not in config.local_template()
    assert "[init]" not in config.local_template()


@pytest.mark.parametrize("kind", ["machine", "local"])
def test_user_template_examples_load(tmp_path, kind):
    text = config.machine_template() if kind == "machine" else config.local_template()
    for line in (
        'mounts = ["type=bind,src=~/x,dst=/opt/x,readonly"]',
        'env = ["KEY=value", "KEY"]',
        'env_file = ["~/.config/pandora/agent.env"]',
        'links = ["/opt/x/settings.json:~/.config/x/settings.json"]',
        "skip_permissions = false  # fake's own note",
    ):
        text = uncomment(text, line)
    cfg = load_text(tmp_path, text, kind)
    assert cfg.mounts == ("type=bind,src=/home/u/x,dst=/opt/x,readonly",)
    assert cfg.env == ("KEY=value", "KEY")
    assert cfg.env_file == (Path("/home/u/.config/pandora/agent.env"),)
    assert cfg.links == (
        ("/opt/x/settings.json", "/home/agent/.config/x/settings.json"),
    )
    assert cfg.agent_settings("fake") == AgentSettings(skip_permissions=False)


@pytest.mark.parametrize("kind", ["machine", "local"])
def test_user_template_agent_files_example_loads(tmp_path, kind):
    """An agent's mounts + links + args example, uncommented with the generic ones and the
    agent's section: each key is set once, so any combination loads."""
    text = config.machine_template() if kind == "machine" else config.local_template()
    for line in (
        'mounts = ["type=bind,src=~/x,dst=/opt/x,readonly"]',
        'links = ["/opt/x/settings.json:~/.config/x/settings.json"]',
        'mounts = ["type=bind,src=/path/to/fake,dst=/mnt/fake,readonly"]',
        'links = ["/mnt/fake/rc:~/.fakerc"]',
        'args = ["--settings", "/mnt/fake/settings.json"]',
        "skip_permissions = false  # fake's own note",
    ):
        text = uncomment(text, line)
    cfg = load_text(tmp_path, text, kind)
    assert cfg.mounts_for(["fake"]) == (
        "type=bind,src=/home/u/x,dst=/opt/x,readonly",
        "type=bind,src=/path/to/fake,dst=/mnt/fake,readonly",
    )
    assert cfg.links_for(["fake"]) == (
        ("/opt/x/settings.json", "/home/agent/.config/x/settings.json"),
        ("/mnt/fake/rc", "/home/agent/.fakerc"),
    )
    assert cfg.agent_settings("fake").args == ("--settings", "/mnt/fake/settings.json")


@pytest.mark.parametrize("kind", ["machine", "local"])
def test_user_template_firewall_and_git_examples_load(tmp_path, kind):
    text = config.machine_template() if kind == "machine" else config.local_template()
    for line in ("firewall.allowlist = [", '    "example.com",', "]",
                 'git.name = "Your Name (agent)"', 'git.email = "you@example.com"'):  # fmt: skip
        text = uncomment(text, line)
    text = uncomment(text, "firewall.check_hostnames = false")
    cfg = load_text(tmp_path, text, kind)
    assert cfg.allowlist == ("example.com",)
    assert cfg.check_hostnames is False
    assert (cfg.git_name, cfg.git_email) == ("Your Name (agent)", "you@example.com")


def test_user_template_agent_allowlist_example_loads_with_the_top_level_one(tmp_path):
    text = config.local_template()
    for line in ("firewall.allowlist = [", '    "example.com",', "]",
                 'firewall.allowlist = ["fake.example"]  # fake: its provider'):  # fmt: skip
        text = uncomment(text, line)
    cfg = load_text(tmp_path, text, "local")
    assert cfg.allowlist_for([]) == ("example.com",)
    assert cfg.allowlist_for(["fake"]) == ("example.com", "fake.example")


@pytest.mark.parametrize("template", ["machine_template", "local_template"])
def test_user_templates_paste_agent_sections(template):
    text = getattr(config, template)()
    # the header stays uncommented, after every top-level key: uncommenting a key is enough
    assert text.endswith("\n[fake]\n" + SECTION)
    assert text.index("# git.email") < text.index("\n[fake]\n")


def test_an_empty_agent_table_sets_nothing(tmp_path):
    assert load_text(tmp_path, "[fake]\n") == Config()
