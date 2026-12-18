"""The config files: load, validate and merge (system, user, project, local).

Every key works in each of the four files; `merge` combines them in that order, so a
later file's setting wins and lists append.
"""

import csv
import io
import ipaddress
import json
import os
import posixpath
import re
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any, Literal, NamedTuple, TypeVar

from pandora import HOST_GIT, Error, agents, firewall
from pandora.project import RepoEntry, state_home, validate_instance

KNOWN_AGENTS = agents.names()

PROJECT_FILE = Path(".pandora/config.toml")  # in the main worktree
LOCAL_FILE = Path(".pandora/config.local.toml")
SYSTEM_DIR = Path("/etc/pandora")
# Released with each version; the files Pandora writes name it, so editors find it
SCHEMA_URL = (
    "https://github.com/andypondering/pandora/releases/latest/download/config.schema.json"
)

T = TypeVar("T")
Owned = tuple[tuple[str | None, T], ...]  # entries, each owned by an agent or None
Layer = Literal["system", "user", "project", "local"]

# Every key: tables' subkeys, then plain top-level keys; an agent's table takes _AGENT_KEYS
_TABLES = {
    "firewall": {"allowlist", "denylist", "check_hostnames", "private_dns"},
    "git": {"name", "email"},
    "images": {"build", "dockerfile"},
    "log": {"dir", "max_size", "max_file"},
    "session": {
        "request_timeout",
        "max_connections",
        "git_push_fetch_timeout",
        "stop_grace_period",
    },
}
_PLAIN = {
    "dest",
    "instance",
    "mounts",
    "symlinks",
    "repos",
    "env",
    "env_file",
    "nested_containers",
    "ports",
    "post_start",
}
_AGENT_KEYS = {"skip_permissions", "args", "mounts", "symlinks", "firewall", "auth"}
_AGENT_FIREWALL = {"allowlist"}
AuthMode = Literal["project", "shared"]


def key_names() -> set[str]:
    """Every key written in full (`firewall.allowlist`, `<agent>.args`), for the docs."""
    agent = _AGENT_KEYS - {"firewall"} | {f"firewall.{k}" for k in _AGENT_FIREWALL}
    return (
        _PLAIN
        | {f"{t}.{k}" for t, keys in _TABLES.items() for k in keys}
        | {f"<agent>.{k}" for k in agent}
        | {"instances.<name>.<key>"}
    )


_DOMAIN = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
# Docker's size syntax (go-units RAMInBytes): 1024-based, unit letter, optional i and b
_SIZE = re.compile(r"(\d+(?:\.\d+)?) ?([kmgtp])?i?b?", re.IGNORECASE)
LOG_MAX_SIZE, LOG_MAX_FILE = "20m", 5  # Docker's `local` log driver's defaults
# the session socket's: seconds to send the request line; connections served at once
REQUEST_TIMEOUT, MAX_CONNECTIONS = 10, 32
# at the session's end: seconds a push's fetch may finish in; from SIGTERM to SIGKILL
PUSH_FETCH_TIMEOUT, STOP_GRACE_PERIOD = 10, 2
AGENT_HOME = "/home/agent"


class Port(NamedTuple):
    """A `ports` entry: the host's address and port, forwarded to the agent's port."""

    address: str
    host: int
    container: int


@dataclass(frozen=True)
class AgentSettings:
    """An agent's table (`claude.mounts`): its mounts, symlinks and firewall.allowlist
    join the top-level ones while it is installed."""

    skip_permissions: bool | None = None  # None: not set in this file, which means true
    args: tuple[str, ...] = ()  # put before each run's own args
    mounts: tuple[str, ...] = ()  # as Config's; only while the agent is installed
    symlinks: tuple[tuple[str, str], ...] = ()
    allowlist: tuple[str, ...] = ()  # its firewall.allowlist
    auth: AuthMode | None = None  # None: not set in this file, which means "project"


@dataclass(frozen=True)
class Config:
    """One file's settings, or the files merged; for a setting with a default, use its
    method (`request_timeout()`), not the field."""

    allowlist: tuple[str, ...] = ()
    denylist: tuple[str, ...] = ()  # taken out of every allowlist, agents' included
    check_hostnames: bool | None = None  # None: not set in this file, which means true
    private_dns: tuple[str, ...] = ()  # domains whose answers may hold private addresses
    nested_containers: bool | None = None  # None: not set in this file, which means false
    images_build: bool | None = None  # None: not set in this file, which means pull
    images_dockerfile: Path | None = None
    mounts: tuple[str, ...] = ()  # `docker --mount` values, bind sources made absolute
    # (target, link), absolute in the container
    symlinks: tuple[tuple[str, str], ...] = ()
    repos: tuple[RepoEntry, ...] = ()
    dest: str | None = None  # the primary's clone under /workspaces; None: its dir name
    instance: str | None = None
    env: tuple[str, ...] = ()  # `docker -e` values: KEY=VAL, or KEY for the host's
    env_file: tuple[Path, ...] = ()
    ports: tuple[Port, ...] = ()
    post_start: tuple[str, ...] = ()  # shell lines, after each start Pandora makes
    agents_settings: Mapping[str, AgentSettings] = field(default_factory=dict)
    instances: Mapping[str, "Config"] = field(default_factory=dict)
    git_name: str | None = None
    git_email: str | None = None
    log_max_size: str | None = None  # None: not set in this file; "-1": unlimited
    log_max_file: int | None = None
    # None: not set in this file, which means Pandora's state dir
    log_dir: Path | None = None
    session_request_timeout: int | None = None
    session_max_connections: int | None = None
    session_push_fetch_timeout: int | None = None
    session_stop_grace_period: int | None = None
    # merge's file order of mounts and links, each owned by an agent or None (top-level);
    # None: one file's, top-level then agents'
    mount_order: Owned[str] | None = field(default=None, compare=False)
    symlink_order: Owned[tuple[str, str]] | None = field(default=None, compare=False)

    def log_size(self) -> int | None:
        """The activity log's file size in bytes, the default if unset; None: unlimited."""
        return size_bytes(self.log_max_size or LOG_MAX_SIZE)

    def log_files(self) -> int:
        """log.max_file, the default if unset."""
        return self.log_max_file or LOG_MAX_FILE

    def request_timeout(self) -> int:
        """session.request_timeout, the default if unset."""
        return self.session_request_timeout or REQUEST_TIMEOUT

    def max_connections(self) -> int:
        """session.max_connections, the default if unset."""
        return self.session_max_connections or MAX_CONNECTIONS

    def push_fetch_timeout(self) -> int:
        """session.git_push_fetch_timeout, the default if unset."""
        return self.session_push_fetch_timeout or PUSH_FETCH_TIMEOUT

    def stop_grace_period(self) -> int:
        """session.stop_grace_period, the default if unset."""
        return self.session_stop_grace_period or STOP_GRACE_PERIOD

    def log_dir_for(self, key: str) -> Path:
        """The activity log's dir for the project with key: <log.dir>/<key>."""
        return (self.log_dir or state_home()) / key

    def agent_settings(self, agent: str) -> AgentSettings:
        """agent's settings, unset skip_permissions made true and unset auth made project."""
        s = self.agents_settings.get(agent, AgentSettings())
        return replace(
            s,
            skip_permissions=s.skip_permissions is not False,
            auth=s.auth or "project",
        )

    def mounts_for(self, installed: Iterable[str]) -> tuple[str, ...]:
        """In file order, each file's top-level mounts, then its installed agents'; for a
        destination given twice, the last entry wins."""
        entries = _owned_by(self.ordered_mounts(), installed)
        dsts = [mount_dst(m) for m in entries]
        last = {d: i for i, d in enumerate(dsts) if d is not None}
        return tuple(
            m
            for i, (m, d) in enumerate(zip(entries, dsts, strict=True))
            if d is None or last[d] == i
        )

    def ordered_mounts(self) -> Owned[str]:
        """Every mount, top-level and agents', in file order, each with its owner."""
        if self.mount_order is not None:
            return self.mount_order
        return _own(self.mounts, {a: s.mounts for a, s in self.agents_settings.items()})

    def allowlist_for(self, installed: Iterable[str]) -> tuple[str, ...]:
        """The top-level allowlist, then each installed agent's."""
        return self.allowlist + tuple(
            e for a in installed for e in self.agent_settings(a).allowlist
        )

    def symlinks_for(self, installed: Iterable[str]) -> tuple[tuple[str, str], ...]:
        """As mounts_for: for a link path given twice, the last one wins."""
        return _owned_by(self.ordered_links(), installed)

    def ordered_links(self) -> Owned[tuple[str, str]]:
        """As ordered_mounts, for symlinks."""
        if self.symlink_order is not None:
            return self.symlink_order
        agents = {a: s.symlinks for a, s in self.agents_settings.items()}
        return _own(self.symlinks, agents)


def _own(top: tuple[T, ...], agents: Mapping[str, tuple[T, ...]]) -> Owned[T]:
    """top's entries owned by None, then each agent's by it."""
    return tuple((None, e) for e in top) + tuple(
        (a, e) for a, entries in agents.items() for e in entries
    )


def _owned_by(entries: Owned[T], installed: Iterable[str]) -> tuple[T, ...]:
    """The top-level entries and those of an installed agent, in order."""
    agents = set(installed)
    return tuple(e for owner, e in entries if owner is None or owner in agents)


_MOUNT_DST_KEYS = ("dst", "destination", "target")


def clean_mount_path(path: str) -> str:
    """Normalize a container mount destination, collapsing a leading `//` to `/`."""
    norm = posixpath.normpath(path)
    return "/" + norm.lstrip("/") if norm.startswith("//") else norm


def mount_dst(spec: str) -> str | None:
    """Normalized container destination (`dst`/`destination`/`target`) of a Docker
    `--mount` spec, without expanding `~`; None if absent, empty or malformed."""
    try:
        fields = next(csv.reader([spec]), ())
    except csv.Error:
        return None
    dst: str | None = None
    for field in fields:
        k, sep, v = field.partition("=")
        if sep and k.lower() in _MOUNT_DST_KEYS:
            dst = v
    return clean_mount_path(dst) if dst else None


def config_dir(env: Mapping[str, str]) -> Path:
    """$PANDORA_CONFIG_DIR, else $XDG_CONFIG_HOME/pandora, else ~/.config/pandora."""
    if env.get("PANDORA_CONFIG_DIR"):
        return Path(env["PANDORA_CONFIG_DIR"])
    xdg = env.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path(env["HOME"]) / ".config"
    return base / "pandora"


def system_config_dir(env: Mapping[str, str]) -> Path:
    """$PANDORA_SYSTEM_CONFIG_DIR, else /etc/pandora."""
    return Path(env.get("PANDORA_SYSTEM_CONFIG_DIR") or SYSTEM_DIR)


def config_files(root: Path, env: Mapping[str, str]) -> list[tuple[Layer, Path, Path]]:
    """Each layer's file and the dir its relative paths resolve from, in merge order;
    root is the worktree whose `.pandora/` applies. System and user files resolve from
    their own dir; project and local (`.pandora/config.local.toml`, gitignored by
    `init`) from root."""
    system, user = system_config_dir(env), config_dir(env)
    return [
        ("system", system / "config.toml", system),
        ("user", user / "config.toml", user),
        ("project", root / PROJECT_FILE, root),
        ("local", root / LOCAL_FILE, root),
    ]


def load_layers(
    root: Path, env: Mapping[str, str], *, instance: str | None = None
) -> list[tuple[str, Path, Config]]:
    """Each layer's file and its config, in merge order (base layers, then
    `[instances.<instance>]` overrides); a missing file's is empty."""
    raw = [(name, f, load_file(f, env, base)) for name, f, base in config_files(root, env)]
    layers: list[tuple[str, Path, Config]] = [
        (name, f, replace(c, instances={})) for name, f, c in raw
    ]
    if instance is not None:
        for name, f, c in raw:
            if instance in c.instances:
                layers.append((f"{name} [instances.{instance}]", f, c.instances[instance]))
    return layers


def load(root: Path, env: Mapping[str, str], *, instance: str | None = None) -> Config:
    """The merged config for the worktree root (and instance, if given); env expands paths."""
    return merge(c for _, _, c in load_layers(root, env, instance=instance))


def load_file(path: Path, env: Mapping[str, str], base: Path) -> Config:
    """The config file at path (missing: empty); its relative paths resolve from base."""
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return Config()
    except tomllib.TOMLDecodeError as e:
        raise Error(f"{path}: {e}") from e
    try:
        return _parse(data, env, base, path)
    except Error as e:
        raise Error(f"{path}: {e}") from e


def merge(configs: Iterable[Config]) -> Config:
    """The files in order: allow- and denylists unioned, lists appended, the last
    file's settings win."""
    files = tuple(configs)
    return Config(
        allowlist=tuple(dict.fromkeys(e for c in files for e in c.allowlist)),
        denylist=tuple(dict.fromkeys(e for c in files for e in c.denylist)),
        check_hostnames=_last(c.check_hostnames for c in files),
        private_dns=tuple(dict.fromkeys(e for c in files for e in c.private_dns)),
        nested_containers=_last(c.nested_containers for c in files),
        images_build=_last(c.images_build for c in files),
        images_dockerfile=_last(c.images_dockerfile for c in files),
        mounts=tuple(m for c in files for m in c.mounts),
        # in order: the last one wins
        symlinks=tuple(lk for c in files for lk in c.symlinks),
        repos=tuple(r for c in files for r in c.repos),
        dest=_last(c.dest for c in files),
        instance=_last(c.instance for c in files),
        env=tuple(e for c in files for e in c.env),  # Docker keeps a name's last value
        env_file=tuple(f for c in files for f in c.env_file),
        ports=_merge_ports(p for c in files for p in c.ports),
        post_start=tuple(line for c in files for line in c.post_start),
        agents_settings={
            a: _merge_agent(
                [c.agents_settings[a] for c in files if a in c.agents_settings]
            )
            for a in dict.fromkeys(a for c in files for a in c.agents_settings)
        },
        git_name=_last(c.git_name for c in files),
        git_email=_last(c.git_email for c in files),
        log_max_size=_last(c.log_max_size for c in files),
        log_max_file=_last(c.log_max_file for c in files),
        log_dir=_last(c.log_dir for c in files),
        session_request_timeout=_last(c.session_request_timeout for c in files),
        session_max_connections=_last(c.session_max_connections for c in files),
        session_push_fetch_timeout=_last(c.session_push_fetch_timeout for c in files),
        session_stop_grace_period=_last(c.session_stop_grace_period for c in files),
        mount_order=tuple(e for c in files for e in c.ordered_mounts()),
        symlink_order=tuple(e for c in files for e in c.ordered_links()),
    )


def _merge_agent(tables: list[AgentSettings]) -> AgentSettings:
    """Per key: the last skip_permissions or auth set wins; lists appended."""
    return AgentSettings(
        skip_permissions=_last(t.skip_permissions for t in tables),
        args=tuple(x for t in tables for x in t.args),
        mounts=tuple(x for t in tables for x in t.mounts),
        symlinks=tuple(x for t in tables for x in t.symlinks),
        allowlist=tuple(dict.fromkeys(x for t in tables for x in t.allowlist)),
        auth=_last(t.auth for t in tables),
    )


def _merge_ports(ports: Iterable[Port]) -> tuple[Port, ...]:
    """In order; a later entry for the same host address and port replaces the earlier."""
    merged: dict[tuple[str, int], Port] = {}
    for p in ports:
        merged[p.address, p.host] = p
    return tuple(merged.values())


def _last(values: Iterable[T | None]) -> T | None:
    """The last value that is set."""
    return next((v for v in reversed(list(values)) if v is not None), None)


def write_gitconfig(path: Path, main_worktree: Path, cfg: Config) -> None:
    """Write the agent's git identity to path: user.name and user.email as host git
    resolves them in main_worktree, unless Pandora's git.name/git.email override them."""
    name = cfg.git_name or _host_git_config(main_worktree, "user.name", "name")
    email = cfg.git_email or _host_git_config(main_worktree, "user.email", "email")
    path.parent.mkdir(parents=True, exist_ok=True)
    # a failed git call leaves the old gitconfig
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    # git quotes ; # " \ in values, unlike a hand-written file
    for key, value in (("user.name", name), ("user.email", email)):
        subprocess.run(
            [*HOST_GIT, "config", "--file", str(tmp), key, value], check=True
        )
    # In place, not a rename, so a running agent sees an identity change at once: a
    # single-file bind mount keeps the inode it saw at start. Not a mounted dir: the
    # agent's own ~/.gitconfig would win.
    path.write_bytes(tmp.read_bytes())
    tmp.unlink()


def _host_git_config(main_worktree: Path, key: str, override: str) -> str:
    """key as host git resolves it in main_worktree (repo config, includeIf, global)."""
    r = subprocess.run(
        [*HOST_GIT, "-C", str(main_worktree), "config", key],
        check=False, capture_output=True, text=True,
    )  # fmt: skip
    value = r.stdout.strip()
    if r.returncode or not value:  # an empty value fails later, at commit
        raise Error(
            f"{key} is not set in git for {main_worktree}; "
            f"set it, or git.{override} in Pandora's config.toml"
        )
    return value


def _parse(
    data: dict[str, Any], env: Mapping[str, str], base: Path, file: Path
) -> Config:
    cfg = _parse_body(data, env, base, file, allow_instance=True)
    raw_instances = _table(data, "instances")
    instances: dict[str, Config] = {}
    for name, table in raw_instances.items():
        validate_instance(name)
        if not isinstance(table, dict):
            raise Error(f"instances.{name} must be a table")
        if table:
            instances[name] = _parse_body(
                table, env, base, file, allow_instance=False, prefix=f"instances.{name}."
            )
    return replace(cfg, instances=instances)


def _parse_body(
    data: dict[str, Any],
    env: Mapping[str, str],
    base: Path,
    file: Path,
    *,
    allow_instance: bool,
    prefix: str = "",
) -> Config:
    _check_top_keys(data, allow_instance=allow_instance, prefix=prefix)
    git = _git(_table(data, "git", prefix), prefix)
    log = _table(data, "log", prefix)
    _check_keys(log, _TABLES["log"], f"{prefix}log.")
    sess = _table(data, "session", prefix)
    _check_keys(sess, _TABLES["session"], f"{prefix}session.")
    imgs = _table(data, "images", prefix)
    _check_keys(imgs, _TABLES["images"], f"{prefix}images.")
    fw = _table(data, "firewall", prefix)
    _check_keys(fw, _TABLES["firewall"], f"{prefix}firewall.")

    def path(value: str, what: str) -> Path:
        return base / _expand(value, env, what)  # an absolute path wins

    return Config(
        allowlist=_firewall_list(fw, "allowlist", prefix),
        denylist=_firewall_list(fw, "denylist", prefix),
        check_hostnames=_bool(fw, "check_hostnames", f"{prefix}firewall."),
        private_dns=_private_dns(fw, prefix),
        nested_containers=_bool(data, "nested_containers", prefix),
        images_build=_bool(imgs, "build", f"{prefix}images."),
        images_dockerfile=(
            None
            if "dockerfile" not in imgs
            else path(_nonempty_str(imgs["dockerfile"], f"{prefix}images.dockerfile"),
                      f"{prefix}images.dockerfile")
        ),
        mounts=tuple(
            _mount(m, path, prefix)
            for m in _str_list(data.get("mounts", []), f"{prefix}mounts")
        ),
        symlinks=tuple(
            _link(e, prefix)
            for e in _str_list(data.get("symlinks", []), f"{prefix}symlinks")
        ),
        repos=tuple(
            _repo(e, path, file, prefix)
            for e in _str_list(data.get("repos", []), f"{prefix}repos")
        ),
        dest=None if "dest" not in data else _primary_dest(data["dest"], prefix),
        instance=None if "instance" not in data else _instance_value(data["instance"]),
        env=tuple(_env_entry(e, prefix) for e in _str_list(data.get("env", []), f"{prefix}env")),
        env_file=tuple(
            path(f, f"{prefix}env_file {f!r}")
            for f in _str_list(data.get("env_file", []), f"{prefix}env_file")
        ),
        ports=tuple(
            _port(e, prefix) for e in _str_list(data.get("ports", []), f"{prefix}ports")
        ),
        post_start=tuple(_str_list(data.get("post_start", []), f"{prefix}post_start")),
        git_name=git.get("name"),
        git_email=git.get("email"),
        log_max_size=_max_size(log.get("max_size"), prefix),
        log_max_file=_positive(log.get("max_file"), f"{prefix}log.max_file"),
        session_request_timeout=_positive(
            sess.get("request_timeout"), f"{prefix}session.request_timeout"
        ),
        session_max_connections=_positive(
            sess.get("max_connections"), f"{prefix}session.max_connections"
        ),
        session_push_fetch_timeout=_positive(
            sess.get("git_push_fetch_timeout"), f"{prefix}session.git_push_fetch_timeout"
        ),
        session_stop_grace_period=_positive(
            sess.get("stop_grace_period"), f"{prefix}session.stop_grace_period"
        ),
        log_dir=(
            None
            if "dir" not in log
            else path(_log_dir(log["dir"], prefix), f"{prefix}log.dir")
        ),
        agents_settings={
            a: _agent_settings(data, a, path, prefix) for a in KNOWN_AGENTS if data.get(a)
        },  # an empty table (the templates' bare headers) sets nothing
    )


def _check_top_keys(data: dict[str, Any], *, allow_instance: bool, prefix: str = "") -> None:
    allowed = set(_TABLES) | _PLAIN | set(KNOWN_AGENTS)
    if allow_instance:
        allowed |= {"instances"}
    else:
        allowed -= {"instance"}
    for key in data:
        if key not in allowed:
            if not allow_instance and key in ("instance", "instances"):
                raise Error(f"{prefix}{key} cannot be set inside an instance table")
            raise Error(f"unknown key {prefix}{key}")


def _instance_value(value: Any) -> str:
    if not isinstance(value, str):
        raise Error("instance must be a string")
    return validate_instance(value)


def _nonempty_str(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value:
        raise Error(f"{key} must be a non-empty string")
    return value


def _firewall_list(
    firewall: dict[str, Any], key: str, prefix: str = ""
) -> tuple[str, ...]:
    entries = _str_list(firewall.get(key, []), f"{prefix}{key}")
    return tuple(_firewall_entry(e, key) for e in entries)


def _private_dns(firewall: dict[str, Any], prefix: str = "") -> tuple[str, ...]:
    entries = _str_list(firewall.get("private_dns", []), f"{prefix}private_dns")
    return tuple(_private_dns_entry(e) for e in entries)


def _private_dns_entry(value: str) -> str:
    domain = value.lower()
    # an all-digit last label: an IPv4 address, as in _firewall_entry
    if not _DOMAIN.fullmatch(domain) or domain.rsplit(".", 1)[1].isdigit():
        raise Error(f"private_dns entry {value!r} is not a domain name")
    return domain


def _bool(table: dict[str, Any], key: str, prefix: str = "") -> bool | None:
    value = table.get(key)
    if value is not None and not isinstance(value, bool):
        raise Error(f"{prefix}{key} must be true or false")
    return value


def _git(table: dict[str, Any], prefix: str = "") -> dict[str, str]:
    _check_keys(table, _TABLES["git"], f"{prefix}git.")
    for key, value in table.items():
        if not isinstance(value, str) or not value:
            raise Error(f"{prefix}git.{key} must be a non-empty string")
    return table


def _check_keys(table: dict[str, Any], allowed: set[str], prefix: str) -> None:
    for key in table:
        if key not in allowed:
            raise Error(f"unknown key {prefix}{key}")


def _table(data: dict[str, Any], key: str, prefix: str = "") -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise Error(f"{prefix}{key} must be a table")
    return value


def _str_list(value: Any, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Error(f"{key} must be a list of strings")
    return value


def size_bytes(value: str) -> int | None:
    """A size in Docker's syntax (`20m`) in bytes; None for "-1", unlimited."""
    if value == "-1":
        return None
    m = _SIZE.fullmatch(value)
    if m is None:
        raise Error(f'log.max_size {value!r} is not a size such as "20m", or "-1"')
    power = "kmgtp".find(m[2].lower()) + 1 if m[2] else 0
    return int(float(m[1]) * 1024**power)


def _max_size(value: Any, prefix: str = "") -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise Error(f'{prefix}log.max_size must be a string such as "20m"')
    if size_bytes(value) == 0:
        raise Error(f'{prefix}log.max_size must be more than 0 ("-1": unlimited)')
    return value


def _log_dir(value: Any, prefix: str = "") -> str:
    if not isinstance(value, str) or not value:
        raise Error(f"{prefix}log.dir must be a non-empty string")
    return value


def _positive(value: Any, key: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Error(f"{key} must be a whole number, at least 1")
    return value


def _firewall_entry(value: str, key: str) -> str:
    """A domain name, IP address or range, normalized (lowercase, canonical IP form; a
    full-length prefix is its address), or host-gateway; an allowed address, range or
    host-gateway may carry a port."""
    host, port = firewall.split_port(value)
    if port is not None:
        return _firewall_ported(value, host, port, key)
    if value.lower() == firewall.HOST_GATEWAY:
        return firewall.HOST_GATEWAY
    if value.lower() == firewall.HOST_NAME:
        raise _host_name_entry(value, key)
    if "/" in value:
        return _firewall_range(value, key)
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    domain = value.lower()
    # No real TLD is all digits: such a name is a malformed IPv4 address (e.g. 1.2.3).
    if not _DOMAIN.fullmatch(domain) or domain.rsplit(".", 1)[1].isdigit():
        raise Error(f"{key} entry {value!r} is {_NOT_AN_ENTRY}")
    return domain


_NOT_AN_ENTRY = "not a domain name, IP address or range"


def _firewall_ported(value: str, host: str, port: int, key: str) -> str:
    if key == "denylist":
        raise Error(f"{key} entry {value!r}: a denied entry takes no port")
    if not 1 <= port <= 65535:
        raise Error(f"{key} entry {value!r}: port {port} is not 1-65535")
    if host.lower() == firewall.HOST_NAME:
        raise _host_name_entry(value, key)
    if host.lower() == firewall.HOST_GATEWAY:
        return f"{firewall.HOST_GATEWAY}:{port}"
    entry = _firewall_entry(host, key)
    if not firewall.is_net(entry):
        raise Error(
            f"{key} entry {value!r}: a port goes with an IP address or range only"
        )
    if value.startswith("[") != (":" in entry):  # brackets for IPv6 only
        raise Error(f"{key} entry {value!r} is {_NOT_AN_ENTRY}")
    return firewall.with_port(entry, port)


def _host_name_entry(value: str, key: str) -> Error:
    return Error(
        f"{key} entry {value!r}: the host's entry is {firewall.HOST_GATEWAY} "
        f"(the agent dials it as {firewall.HOST_NAME})"
    )


def _firewall_range(value: str, key: str) -> str:
    try:
        net = ipaddress.ip_network(value, strict=False)
    except ValueError:
        raise Error(f"{key} entry {value!r} is {_NOT_AN_ENTRY}") from None
    if net.network_address != ipaddress.ip_address(value.split("/", 1)[0]):
        raise Error(f"{key} entry {value!r} has host bits set: {net}?")
    if net.prefixlen == net.max_prefixlen:
        return str(net.network_address)
    return str(net)


def _port(entry: str, prefix: str = "") -> Port:
    """A `ports` entry: Docker's `-p` syntax, TCP only, no ranges; bare: 127.0.0.1."""
    spec, _, proto = entry.partition("/")
    if proto not in ("", "tcp"):
        raise Error(f"{prefix}ports entry {entry!r}: TCP only")
    m = _PORT.fullmatch(spec)
    if not m:
        raise Error(f"{prefix}ports entry {entry!r} is not [IP:]HOST:CONTAINER or PORT")
    address = m["v6"] or m["v4"] or LOOPBACK
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        raise Error(f"{prefix}ports entry {entry!r}: the host side takes an IP address") from None
    if bool(m["v6"]) != (ip.version == 6):  # brackets for IPv6 only
        raise Error(f"{prefix}ports entry {entry!r} is not [IP:]HOST:CONTAINER or PORT")
    host = int(m["host"])
    container = int(m["container"] or host)
    for port in (host, container):
        if not 1 <= port <= 65535:
            raise Error(f"{prefix}ports entry {entry!r}: port {port} is not 1-65535")
    return Port(str(ip), host, container)


LOOPBACK = "127.0.0.1"  # a `ports` entry's host address unless it names one
# [IPv6]:HOST:CONTAINER, IP:HOST:CONTAINER, HOST:CONTAINER, PORT; the IP checked after
_PORT = re.compile(
    r"(?:\[(?P<v6>[^\]]+)\]:|(?P<v4>[^:\[\]]+):(?=\d+:))?(?P<host>\d+)(?::(?P<container>\d+))?"
)


def _env_entry(entry: str, prefix: str = "") -> str:
    """A `docker -e` value: KEY=VAL, or a bare KEY (the host's value)."""
    name = entry.partition("=")[0]
    if not _ENV_NAME.fullmatch(name):
        raise Error(f"{prefix}env entry {entry!r}: {name!r} is not a valid variable name")
    return entry


def _link(entry: str, prefix: str = "") -> tuple[str, str]:
    """A symlinks entry "target:link" as (target, link), `~/` made the agent's home."""
    parts = entry.split(":")
    if len(parts) != 2:
        raise Error(f"{prefix}symlinks entry {entry!r} is not target:link")
    target, link = (_container_path(p, entry, prefix) for p in parts)
    return target, link


def _repo(
    entry: str, path: Callable[[str, str], Path], file: Path, prefix: str = ""
) -> RepoEntry:
    """A repos entry "HOST_PATH[:DEST]", as Docker's -v: another git repo, cloned at
    /workspaces/DEST; the host path from the file's base dir."""
    parts = entry.split(":")
    if len(parts) > 2 or not all(parts):
        raise Error(f"{prefix}repos entry {entry!r} is not HOST_PATH or HOST_PATH:DEST")
    host = path(parts[0], f"{prefix}repos entry {entry!r}")
    dest = _dest(parts[1], entry) if len(parts) == 2 else None
    return RepoEntry(host, dest, file)


def _dest(dest: str, entry: str) -> str:
    name = PurePosixPath(entry.partition(":")[0]).name
    return _workspaces_path(dest, f"repos entry {entry!r}: DEST", name)


def _primary_dest(value: Any, prefix: str = "") -> str:
    if not isinstance(value, str) or not value:
        raise Error(f"{prefix}dest must be a path inside /workspaces, not {value!r}")
    return _workspaces_path(value, f"{prefix}dest", "<dir>")


def _workspaces_path(dest: str, what: str, name: str) -> str:
    """dest normalized; refused if it leaves /workspaces or is /workspaces itself."""
    if dest.startswith(("/", "~")):
        raise Error(
            f"{what} must be relative to /workspaces; for a fixed "
            f'path, link it: symlinks = ["/workspaces/{name}:{dest}"]'
        )
    norm = PurePosixPath(dest)
    if ".." in norm.parts or str(norm) == ".":
        raise Error(f"{what} must be a path inside /workspaces")
    return str(norm)


def _container_path(path: str, entry: str, prefix: str = "") -> str:
    if path == "~" or path.startswith("~/"):
        return AGENT_HOME + path[1:]
    if not path.startswith("/"):
        raise Error(f"{prefix}symlinks entry {entry!r}: {path!r} is not absolute or ~/...")
    return path


def _agent_settings(
    data: dict[str, Any], agent: str, path: Callable[[str, str], Path], prefix: str = ""
) -> AgentSettings:
    table = _table(data, agent, prefix)
    _check_keys(table, _AGENT_KEYS, f"{prefix}{agent}.")
    fw = _table(table, "firewall", f"{prefix}{agent}.")
    _check_keys(fw, _AGENT_FIREWALL, f"{prefix}{agent}.firewall.")
    return AgentSettings(
        skip_permissions=_bool(table, "skip_permissions", f"{prefix}{agent}."),
        args=tuple(_str_list(table.get("args", []), f"{prefix}{agent}.args")),
        mounts=tuple(
            _mount(m, path, f"{prefix}{agent}.")
            for m in _str_list(table.get("mounts", []), f"{prefix}{agent}.mounts")
        ),
        symlinks=tuple(
            _link(e, f"{prefix}{agent}.")
            for e in _str_list(table.get("symlinks", []), f"{prefix}{agent}.symlinks")
        ),
        # not `<agent>.allowlist`: shorter, but a second name to learn
        allowlist=tuple(
            _firewall_entry(e, "allowlist")
            for e in _str_list(fw.get("allowlist", []), f"{prefix}{agent}.firewall.allowlist")
        ),
        auth=_auth_mode(table.get("auth"), f"{prefix}{agent}", agent),
    )


def _auth_mode(value: Any, label: str, agent: str) -> AuthMode | None:
    if value is None:
        return None
    if value == "project":
        return "project"
    if value != "shared":
        raise Error(f'{label}.auth must be "project" or "shared"')
    if agents.load(agent).auth is None:
        raise Error(
            f'{label}.auth = "shared" is not supported for {agent} '
            f"(see docs/reference/agents/{agent}.md)"
        )
    return "shared"


def _mount(spec: str, path: Callable[[str, str], Path], prefix: str = "") -> str:
    """spec with a bind's source made a path; the rest is Docker's to check."""
    # Docker's --mount is CSV, as encoding/csv reads it
    fields = next(csv.reader([spec]))
    pairs = [f.partition("=") for f in fields]
    if not any(k.lower() == "type" and v.lower() == "bind" for k, _, v in pairs):
        return spec
    out = [
        f"{k}={path(v, f'{prefix}mount {spec!r}')}" if k.lower() in ("src", "source") else f
        for f, (k, _, v) in zip(fields, pairs, strict=True)
    ]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(out)  # quotes a field with a comma
    return buf.getvalue()


def _expand(value: str, env: Mapping[str, str], what: str) -> str:
    """value with ~ and $VAR/${VAR} expanded from env."""

    def var(m: re.Match[str]) -> str:
        name = m[1] or m[2]
        if name not in env:
            raise Error(f"{what}: ${name} is not set")
        return env[name]

    expanded = _VAR.sub(var, value)
    if expanded == "~" or expanded.startswith("~/"):
        expanded = env["HOME"] + expanded[1:]
    return expanded


def user_template(env: Mapping[str, str]) -> str:
    """The user config `init` writes when missing: the header and the log dir."""
    # written out, so the user sees the path and a later state home leaves it where it is
    log_dir = f"log.dir = {json.dumps(str(state_home()), ensure_ascii=False)}"  # a TOML string
    system, user = (d / "config.toml" for d in (system_config_dir(env), config_dir(env)))
    return _data("user", "user.toml").format(
        header=_header(str(system), str(user)), log_dir=log_dir
    )


def project_template() -> str:
    """The `.pandora/config.toml` `init` writes: the header, allows nothing, a GitHub
    example commented out."""
    # committed: the default paths, not this host's
    header = _header(str(SYSTEM_DIR / "config.toml"), "~/.config/pandora/config.toml")
    return _data("project", "config.toml").format(header=header)


def _header(system: str, user: str) -> str:
    """The files' opening comment, naming the four files."""
    return _data("user", "header.toml").format(schema=SCHEMA_URL, system=system, user=user)


def _data(*parts: str) -> str:
    return files("pandora").joinpath("data", *parts).read_text()
