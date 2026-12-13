"""The config files: load, validate and merge (machine, then team, then local).

Machine: `config.toml` in Pandora's config dir; every key.
Team `.pandora/config.toml` (committed) and local `.pandora/config.local.toml`
(gitignored by `init`): every key but [init], which only `init` reads.
`links` entries are "target:link" paths in the agent container; `~` is the agent's home.
`repos` entries are "HOST_PATH[:DEST]": another git repo, cloned at /workspaces/DEST.
An agent's own `mounts`, `links` and `firewall.allowlist` (`claude.mounts`) join the
top-level ones when it is installed.
"""

import csv
import io
import ipaddress
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TypeVar

from pandora import HOST_GIT, Error, agents, firewall
from pandora.project import RepoEntry, state_home

KNOWN_AGENTS = agents.names()

TEAM_FILE = Path(".pandora/config.toml")  # in the main worktree
LOCAL_FILE = Path(".pandora/config.local.toml")

T = TypeVar("T")
Kind = Literal["machine", "team", "local"]

# + agents
_PROJECT_KEYS = {
    "firewall",
    "mounts",
    "links",
    "repos",
    "env",
    "env_file",
    "git",
    "log",
}
_DOMAIN = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
# Docker's size syntax (go-units RAMInBytes): 1024-based, unit letter, optional i and b
_SIZE = re.compile(r"(\d+(?:\.\d+)?) ?([kmgtp])?i?b?", re.IGNORECASE)
LOG_MAX_SIZE, LOG_MAX_FILE = "20m", 5  # Docker's `local` log driver's defaults
AGENT_HOME = "/home/agent"


@dataclass(frozen=True)
class AgentSettings:
    skip_permissions: bool | None = None  # None: not set in this file, which means true
    args: tuple[str, ...] = ()  # put before each run's own args
    mounts: tuple[str, ...] = ()  # as Config's; only while the agent is installed
    links: tuple[tuple[str, str], ...] = ()
    allowlist: tuple[str, ...] = ()  # its firewall.allowlist


@dataclass(frozen=True)
class Config:
    init_base_image: str = (
        "pandora:1"  # what `init` writes to a new project's Dockerfile
    )
    init_agents: tuple[str, ...] = ()
    allowlist: tuple[str, ...] = ()
    denylist: tuple[str, ...] = ()  # taken out of every allowlist, agents' included
    check_hostnames: bool | None = None  # None: not set in this file, which means true
    mounts: tuple[str, ...] = ()  # `docker --mount` values, bind sources made absolute
    links: tuple[tuple[str, str], ...] = ()  # (target, link), absolute in the container
    repos: tuple[RepoEntry, ...] = ()
    env: tuple[str, ...] = ()  # `docker -e` values: KEY=VAL, or KEY for the host's
    env_file: tuple[Path, ...] = ()
    agents_settings: Mapping[str, AgentSettings] = field(default_factory=dict)
    git_name: str | None = None
    git_email: str | None = None
    log_max_size: str | None = None  # None: not set in this file; "-1": unlimited
    log_max_file: int | None = None
    log_dir: Path | None = (
        None  # None: not set in this file, which means Pandora's state dir
    )

    def log_size(self) -> int | None:
        """The activity log's file size in bytes, the default if unset; None: unlimited."""
        return size_bytes(self.log_max_size or LOG_MAX_SIZE)

    def log_files(self) -> int:
        return self.log_max_file or LOG_MAX_FILE

    def log_dir_for(self, key: str) -> Path:
        """The activity log's dir for the project with key: <log.dir>/<key>."""
        return (self.log_dir or state_home()) / key

    def agent_settings(self, agent: str) -> AgentSettings:
        """agent's settings, an unset skip_permissions made true."""
        s = self.agents_settings.get(agent, AgentSettings())
        return replace(s, skip_permissions=s.skip_permissions is not False)

    def mounts_for(self, installed: Iterable[str]) -> tuple[str, ...]:
        """The top-level mounts, then each installed agent's."""
        return self.mounts + tuple(
            m for a in installed for m in self.agent_settings(a).mounts
        )

    def allowlist_for(self, installed: Iterable[str]) -> tuple[str, ...]:
        """The top-level allowlist, then each installed agent's."""
        return self.allowlist + tuple(
            e for a in installed for e in self.agent_settings(a).allowlist
        )

    def links_for(self, installed: Iterable[str]) -> tuple[tuple[str, str], ...]:
        """The top-level links, then each installed agent's: the last one wins."""
        return self.links + tuple(
            lk for a in installed for lk in self.agent_settings(a).links
        )


def config_dir(env: Mapping[str, str]) -> Path:
    """$PANDORA_CONFIG_DIR, else $XDG_CONFIG_HOME/pandora, else ~/.config/pandora."""
    if env.get("PANDORA_CONFIG_DIR"):
        return Path(env["PANDORA_CONFIG_DIR"])
    xdg = env.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path(env["HOME"]) / ".config"
    return base / "pandora"


def load(root: Path, env: Mapping[str, str]) -> Config:
    """The merged config of `.pandora/` in root (a worktree); env expands paths."""
    return merge(
        load_file(config_dir(env) / "config.toml", "machine", env, root),
        load_file(root / TEAM_FILE, "team", env, root),
        load_file(root / LOCAL_FILE, "local", env, root),
    )


def load_file(
    path: Path, kind: Kind, env: Mapping[str, str], root: Path
) -> Config:
    """The config file at path, checked for its kind; relative paths in it resolve
    from root."""
    return _load(path, Config, lambda d: _parse(d, kind, env, root, path))


def merge(machine: Config, team: Config, local: Config) -> Config:
    """The three files in order: allow- and denylists unioned, lists appended, the last
    file's settings win."""
    files = (machine, team, local)
    return replace(
        machine,
        allowlist=tuple(dict.fromkeys(e for c in files for e in c.allowlist)),
        denylist=tuple(dict.fromkeys(e for c in files for e in c.denylist)),
        check_hostnames=_last(c.check_hostnames for c in files),
        mounts=tuple(m for c in files for m in c.mounts),
        links=tuple(lk for c in files for lk in c.links),  # in order: the last one wins
        repos=tuple(r for c in files for r in c.repos),
        env=tuple(e for c in files for e in c.env),  # Docker keeps a name's last value
        env_file=tuple(f for c in files for f in c.env_file),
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
    )


def _merge_agent(tables: list[AgentSettings]) -> AgentSettings:
    """Per key: the last skip_permissions set wins; lists appended."""
    return AgentSettings(
        skip_permissions=_last(t.skip_permissions for t in tables),
        args=tuple(x for t in tables for x in t.args),
        mounts=tuple(x for t in tables for x in t.mounts),
        links=tuple(x for t in tables for x in t.links),
        allowlist=tuple(dict.fromkeys(x for t in tables for x in t.allowlist)),
    )


def _last(values: Iterable[T | None]) -> T | None:
    """The last value that is set."""
    return next((v for v in reversed(list(values)) if v is not None), None)


def write_gitconfig(path: Path, main_worktree: Path, cfg: Config) -> None:
    """Write the agent's git identity to path: user.name and user.email as host git
    resolves them in main_worktree, unless Pandora's git.name/git.email override them."""
    name = cfg.git_name or _host_git_config(main_worktree, "user.name", "name")
    email = cfg.git_email or _host_git_config(main_worktree, "user.email", "email")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        path.name + ".tmp"
    )  # a failed git call leaves the old gitconfig
    tmp.unlink(missing_ok=True)
    # git quotes ; # " \ in values, unlike a hand-written file
    for key, value in (("user.name", name), ("user.email", email)):
        subprocess.run(
            [*HOST_GIT, "config", "--file", str(tmp), key, value], check=True
        )
    # in place, not a rename: a running container's single-file bind mount keeps the
    # inode it saw at start, so only a write to that inode reaches it
    path.write_bytes(tmp.read_bytes())
    tmp.unlink()


def _host_git_config(main_worktree: Path, key: str, override: str) -> str:
    """key as host git resolves it in main_worktree (repo config, includeIf, global)."""
    r = subprocess.run(
        [*HOST_GIT, "-C", str(main_worktree), "config", key],
        check=False,
        capture_output=True,
        text=True,
    )
    value = r.stdout.strip()
    if r.returncode or not value:  # an empty value fails later, at commit
        raise Error(
            f"{key} is not set in git for {main_worktree}; "
            f"set it, or git.{override} in Pandora's config.toml"
        )
    return value


def _load(path: Path, default: Callable[[], T], parse: Callable[[dict], T]) -> T:
    """The parsed file at path; the defaults when it is missing."""
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return default()
    except tomllib.TOMLDecodeError as e:
        raise Error(f"{path}: {e}") from e
    try:
        return parse(data)
    except Error as e:
        raise Error(f"{path}: {e}") from e


def _parse(
    data: dict[str, Any], kind: Kind, env: Mapping[str, str], root: Path, file: Path
) -> Config:
    _check_top_keys(data, kind, config_dir(env) / "config.toml")
    git = _git(_table(data, "git"))
    init = _table(data, "init")
    _check_keys(init, {"base_image", "agents"}, "init.")
    log = _table(data, "log")
    _check_keys(log, {"max_size", "max_file", "dir"}, "log.")

    def path(value: str, what: str) -> Path:
        return root / _expand(value, env, what)  # an absolute path wins

    return Config(
        init_base_image=_base_image(init.get("base_image", "pandora:1")),
        init_agents=tuple(
            _agent(a) for a in _str_list(init.get("agents", []), "init.agents")
        ),
        allowlist=_firewall_list(data, "allowlist"),
        denylist=_firewall_list(data, "denylist"),
        check_hostnames=_check_hostnames(_table(data, "firewall")),
        mounts=tuple(
            _mount(m, path) for m in _str_list(data.get("mounts", []), "mounts")
        ),
        links=tuple(_link(e) for e in _str_list(data.get("links", []), "links")),
        repos=tuple(
            _repo(e, path, file) for e in _str_list(data.get("repos", []), "repos")
        ),
        env=tuple(_env_entry(e) for e in _str_list(data.get("env", []), "env")),
        env_file=tuple(
            path(f, f"env_file {f!r}")
            for f in _str_list(data.get("env_file", []), "env_file")
        ),
        git_name=git.get("name"),
        git_email=git.get("email"),
        log_max_size=_max_size(log.get("max_size")),
        log_max_file=_max_file(log.get("max_file")),
        log_dir=None if "dir" not in log else path(_log_dir(log["dir"]), "log.dir"),
        agents_settings={
            a: _agent_settings(data, a, path) for a in KNOWN_AGENTS if data.get(a)
        },  # an empty table (the templates' bare headers) sets nothing
    )


def _check_top_keys(data: dict[str, Any], kind: Kind, machine: Path) -> None:
    allowed = _PROJECT_KEYS | set(KNOWN_AGENTS)
    for key in data:
        if key == "init" and kind == "machine":
            continue
        if key == "init":
            raise Error(
                f"[init] is read only from Pandora's machine config {machine}: it sets "
                "the base image and agents `pandora init` writes to a new project's "
                ".pandora/Dockerfile; move it there, and change this project's image "
                "and agents in its .pandora/Dockerfile"
            )
        if key not in allowed:
            raise Error(f"unknown key {key}")


def _firewall_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    firewall = _table(data, "firewall")
    _check_keys(firewall, {"allowlist", "denylist", "check_hostnames"}, "firewall.")
    entries = _str_list(firewall.get(key, []), key)
    return tuple(_firewall_entry(e, key) for e in entries)


def _check_hostnames(firewall: dict[str, Any]) -> bool | None:
    value = firewall.get("check_hostnames")
    if value is not None and not isinstance(value, bool):
        raise Error("firewall.check_hostnames must be true or false")
    return value


def _git(table: dict[str, Any]) -> dict[str, str]:
    _check_keys(table, {"name", "email"}, "git.")
    for key, value in table.items():
        if not isinstance(value, str) or not value:
            raise Error(f"git.{key} must be a non-empty string")
    return table


def _check_keys(table: dict[str, Any], allowed: set[str], prefix: str) -> None:
    for key in table:
        if key not in allowed:
            raise Error(f"unknown key {prefix}{key}")


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise Error(f"{key} must be a table")
    return value


def _str_list(value: Any, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Error(f"{key} must be a list of strings")
    return value


def _base_image(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise Error("init.base_image must be a non-empty string")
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


def _max_size(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise Error('log.max_size must be a string such as "20m"')
    if size_bytes(value) == 0:
        raise Error('log.max_size must be more than 0 ("-1": unlimited)')
    return value


def _log_dir(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise Error("log.dir must be a non-empty string")
    return value


def _max_file(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Error("log.max_file must be a whole number, at least 1")
    return value


def _agent(name: str) -> str:
    if name not in KNOWN_AGENTS:
        raise Error(
            f"unknown agent {name!r} in agents (known: {', '.join(KNOWN_AGENTS)})"
        )
    return name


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


def _env_entry(entry: str) -> str:
    """A `docker -e` value: KEY=VAL, or a bare KEY (the host's value)."""
    name = entry.partition("=")[0]
    if not _ENV_NAME.fullmatch(name):
        raise Error(f"env entry {entry!r}: {name!r} is not a valid variable name")
    return entry


def _link(entry: str) -> tuple[str, str]:
    """A links entry "target:link" as (target, link), `~/` made the agent's home."""
    parts = entry.split(":")
    if len(parts) != 2:
        raise Error(f"links entry {entry!r} is not target:link")
    target, link = (_container_path(p, entry) for p in parts)
    return target, link


def _repo(entry: str, path: Callable[[str, str], Path], file: Path) -> RepoEntry:
    """A repos entry "HOST_PATH[:DEST]", as Docker's -v; the host path from root."""
    parts = entry.split(":")
    if len(parts) > 2 or not all(parts):
        raise Error(f"repos entry {entry!r} is not HOST_PATH or HOST_PATH:DEST")
    host = path(parts[0], f"repos entry {entry!r}")
    dest = _dest(parts[1], entry) if len(parts) == 2 else None
    return RepoEntry(host, dest, file)


def _dest(dest: str, entry: str) -> str:
    """DEST normalized; refused if it leaves /workspaces or is /workspaces itself."""
    if dest.startswith(("/", "~")):
        name = PurePosixPath(entry.partition(":")[0]).name
        raise Error(
            f"repos entry {entry!r}: DEST must be relative to /workspaces; for a fixed "
            f'path, link it: links = ["/workspaces/{name}:{dest}"]'
        )
    norm = PurePosixPath(dest)
    if ".." in norm.parts or str(norm) == ".":
        raise Error(f"repos entry {entry!r}: DEST must be a path inside /workspaces")
    return str(norm)


def _container_path(path: str, entry: str) -> str:
    if path == "~" or path.startswith("~/"):
        return AGENT_HOME + path[1:]
    if not path.startswith("/"):
        raise Error(f"links entry {entry!r}: {path!r} is not absolute or ~/...")
    return path


def _agent_settings(
    data: dict[str, Any], agent: str, path: Callable[[str, str], Path]
) -> AgentSettings:
    table = _table(data, agent)
    _check_keys(
        table, {"skip_permissions", "args", "mounts", "links", "firewall"}, f"{agent}."
    )
    fw = _table(table, "firewall")
    _check_keys(fw, {"allowlist"}, f"{agent}.firewall.")
    skip = table.get("skip_permissions")
    if skip is not None and not isinstance(skip, bool):
        raise Error(f"{agent}.skip_permissions must be true or false")
    return AgentSettings(
        skip_permissions=skip,
        args=tuple(_str_list(table.get("args", []), f"{agent}.args")),
        mounts=tuple(
            _mount(m, path)
            for m in _str_list(table.get("mounts", []), f"{agent}.mounts")
        ),
        links=tuple(
            _link(e) for e in _str_list(table.get("links", []), f"{agent}.links")
        ),
        allowlist=tuple(
            _firewall_entry(e, "allowlist")
            for e in _str_list(fw.get("allowlist", []), f"{agent}.firewall.allowlist")
        ),
    )


def _mount(spec: str, path: Callable[[str, str], Path]) -> str:
    """spec with a bind's source made a path; the rest is Docker's to check."""
    fields = next(
        csv.reader([spec])
    )  # Docker's --mount is CSV, as encoding/csv reads it
    pairs = [f.partition("=") for f in fields]
    if not any(k.lower() == "type" and v.lower() == "bind" for k, _, v in pairs):
        return spec
    out = [
        f"{k}={path(v, f'mount {spec!r}')}" if k.lower() in ("src", "source") else f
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


def machine_template() -> str:
    """The machine config `init` writes when missing: the valid agents and the log dir set,
    the rest commented."""
    valid = ", ".join(f'"{a}"' for a in KNOWN_AGENTS)
    # written out, so the user sees the path and a later state home leaves it where it is
    log_dir = f"log.dir = {json.dumps(str(state_home()), ensure_ascii=False)}"  # a TOML string
    return _template("machine.toml").format(valid=valid, body=_user_body(log_dir))


def local_template() -> str:
    """The `.pandora/config.local.toml` `init` writes: every key commented out."""
    return _template("local.toml").format(
        body=_user_body('# log.dir = "~/logs/pandora"')
    )


def _user_body(log_dir: str) -> str:
    """The keys the machine and local files share, commented, with each agent's snippets;
    log_dir is the file's log.dir line."""
    # headers uncommented: uncommenting a key under one is enough; an empty table is no-op
    sections = "".join(
        f"\n[{a}]\n{agents.config_section(a)}" for a in KNOWN_AGENTS
    )
    body = _template("body.toml").format(
        agent_sections=sections,
        log_dir=log_dir,
    )
    return body.rstrip("\n")  # the including template ends the file


def _template(name: str) -> str:
    return (files("pandora") / "data" / "user" / name).read_text()


def project_template() -> str:
    """The `.pandora/config.toml` `init` writes: allows nothing, a GitHub example commented out."""
    return (files("pandora") / "data" / "project" / "config.toml").read_text()
