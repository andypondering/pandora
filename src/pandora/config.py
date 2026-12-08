"""Machine and project config: load, validate and merge.

Machine config: `config.toml` in pandora's config dir, trusted and host only.
Project config: `.pandora/config.toml`, team-shared; only allowlist and env.
merge() unions the allowlists; the project's env overrides the machine's.
A missing file gives the defaults; unknown keys are refused.
write_gitconfig() writes the container's gitconfig from the project's git identity.
project_template() is the `.pandora/config.toml` `init` writes.

Mounts paths can use env vars: host paths expand `~` and `$VAR`/`${VAR}`.
"""

import ipaddress
import os
import re
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path
from typing import Any, TypeVar

from pandora import HOST_GIT, Error, agents

KNOWN_AGENTS = agents.names()

T = TypeVar("T")

_TOP_KEYS = {"base_image", "agents", "firewall", "mounts", "env", "git"}  # + agents
_PROJECT_KEYS = {"firewall", "env"}  # never mounts, privileges or agents
_DOMAIN = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


@dataclass(frozen=True)
class AgentSettings:
    skip_permissions: bool = False


@dataclass(frozen=True)
class MachineConfig:
    base_image: str = "pandora:1"
    agents: tuple[str, ...] = ()  # the default `init` writes to a new project
    allowlist: tuple[str, ...] = ()
    mounts: Mapping[Path, Path] = field(default_factory=dict)  # host -> container, RO
    env: Mapping[str, str] = field(default_factory=dict)
    agents_settings: Mapping[str, AgentSettings] = field(default_factory=dict)
    git_name: str | None = None
    git_email: str | None = None

    def agent_settings(self, agent: str) -> AgentSettings:
        return self.agents_settings.get(agent, AgentSettings())


@dataclass(frozen=True)
class ProjectConfig:
    allowlist: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)


def config_dir(env: Mapping[str, str]) -> Path:
    """$PANDORA_CONFIG_DIR, else $XDG_CONFIG_HOME/pandora, else ~/.config/pandora."""
    if env.get("PANDORA_CONFIG_DIR"):
        return Path(env["PANDORA_CONFIG_DIR"])
    xdg = env.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path(env["HOME"]) / ".config"
    return base / "pandora"


def load_machine(directory: Path, env: Mapping[str, str]) -> MachineConfig:
    """The machine config in directory; env expands mount paths."""
    return _load(directory / "config.toml", MachineConfig, lambda d: _parse(d, env))


def load_project(directory: Path) -> ProjectConfig:
    """The project config in directory (`.pandora/`)."""
    return _load(directory / "config.toml", ProjectConfig, _parse_project)


def merge(machine: MachineConfig, project: ProjectConfig) -> MachineConfig:
    """machine with project's allowlist added and its env overriding."""
    allowlist = tuple(dict.fromkeys(machine.allowlist + project.allowlist))
    return replace(machine, allowlist=allowlist, env={**machine.env, **project.env})


def write_gitconfig(path: Path, main_worktree: Path, machine: MachineConfig) -> None:
    """Write the agent's git identity to path: user.name and user.email as host git
    resolves them in main_worktree, unless pandora's [git] overrides them."""
    name = machine.git_name or _host_git_config(main_worktree, "user.name", "name")
    email = machine.git_email or _host_git_config(main_worktree, "user.email", "email")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")  # a failed run leaves no partial gitconfig
    tmp.unlink(missing_ok=True)
    # git quotes ; # " \ in values, unlike a hand-written file
    for key, value in (("user.name", name), ("user.email", email)):
        subprocess.run(
            [*HOST_GIT, "config", "--file", str(tmp), key, value], check=True
        )
    tmp.replace(path)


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
            f"set it, or [git] {override} in pandora's config.toml"
        )
    return value


def _load(path: Path, default: Callable[[], T], parse: Callable[[dict], T]) -> T:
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


def _parse(data: dict[str, Any], env: Mapping[str, str]) -> MachineConfig:
    _check_keys(data, _TOP_KEYS | set(KNOWN_AGENTS), "")
    git = _git(_table(data, "git"))
    return MachineConfig(
        base_image=_base_image(data.get("base_image", "pandora:1")),
        agents=tuple(_agent(a) for a in _str_list(data.get("agents", []), "agents")),
        allowlist=_allowlist(data),
        mounts=_mounts(_table(data, "mounts"), env),
        env=_env(_table(data, "env")),
        git_name=git.get("name"),
        git_email=git.get("email"),
        agents_settings={
            a: _agent_settings(data, a) for a in KNOWN_AGENTS if a in data
        },
    )


def _parse_project(data: dict[str, Any]) -> ProjectConfig:
    _check_keys(data, _PROJECT_KEYS, "")
    return ProjectConfig(allowlist=_allowlist(data), env=_env(_table(data, "env")))


def _allowlist(data: dict[str, Any]) -> tuple[str, ...]:
    firewall = _table(data, "firewall")
    _check_keys(firewall, {"allowlist"}, "firewall.")
    entries = _str_list(firewall.get("allowlist", []), "allowlist")
    return tuple(_allow_entry(e) for e in entries)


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
        raise Error("base_image must be a non-empty string")
    return value


def _agent(name: str) -> str:
    if name not in KNOWN_AGENTS:
        raise Error(
            f"unknown agent {name!r} in agents (known: {', '.join(KNOWN_AGENTS)})"
        )
    return name


def _allow_entry(value: str) -> str:
    """A domain name or an IP address, normalized (lowercase, canonical IP form)."""
    # TODO: accept CIDR ranges (e.g. 10.0.0.0/8)
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    domain = value.lower()
    # No real TLD is all digits: such a name is a malformed IPv4 address (e.g. 1.2.3).
    if not _DOMAIN.fullmatch(domain) or domain.rsplit(".", 1)[1].isdigit():
        raise Error(f"allowlist entry {value!r} is not a domain name or IP address")
    return domain


def _env(table: dict[str, Any]) -> dict[str, str]:
    for key, value in table.items():
        if not _ENV_NAME.fullmatch(key):
            raise Error(f"env name {key!r} is not a valid variable name")
        if not isinstance(value, str):
            raise Error(f"env.{key} must be a string")
    return dict(table)


def _agent_settings(data: dict[str, Any], agent: str) -> AgentSettings:
    table = _table(data, agent)
    _check_keys(table, {"skip_permissions"}, f"{agent}.")
    skip = table.get("skip_permissions", False)
    if not isinstance(skip, bool):
        raise Error(f"{agent}.skip_permissions must be true or false")
    return AgentSettings(skip_permissions=skip)


def _mounts(table: dict[str, Any], env: Mapping[str, str]) -> dict[Path, Path]:
    mounts = {}
    for host, target in table.items():
        if not isinstance(target, str) or not os.path.isabs(target):
            raise Error(
                f"mount {host!r}: container path {target!r} must be an absolute path"
            )
        path = _expand(host, env)
        mounts[path] = Path(target)
    return mounts


def _expand(host: str, env: Mapping[str, str]) -> Path:
    """host with ~ and $VAR/${VAR} expanded from env; must end up absolute."""

    def var(m: re.Match[str]) -> str:
        name = m[1] or m[2]
        if name not in env:
            raise Error(f"mount {host!r}: ${name} is not set")
        return env[name]

    expanded = _VAR.sub(var, host)
    if expanded == "~" or expanded.startswith("~/"):
        expanded = env["HOME"] + expanded[1:]
    if not os.path.isabs(expanded):
        raise Error(
            f"mount {host!r}: host path must be absolute (or start with ~ or $VAR)"
        )
    return Path(expanded)


def project_template() -> str:
    """The `.pandora/config.toml` `init` writes: allows nothing, a GitHub example commented out."""
    return (files("pandora") / "data" / "project" / "config.toml").read_text()
