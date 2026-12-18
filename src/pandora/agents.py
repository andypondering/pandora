"""Agent definitions, loaded from package data in `data/agents/<name>/`.

Each definition is a dir of three files: `agent.toml` (how to run the agent), its runtime
`allowlist` and its `install.sh`.
"""

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any

from pandora import Error

_KEYS = {
    "command", "skip_permissions", "skip_permissions_after", "skip_permissions_unless",
    "env", "volumes", "auth",
}  # fmt: skip
_AUTH_KEYS = {"volume", "files", "dirs"}
_AGENT_HOME = "/home/agent/"
_DIR = Path(str(files("pandora") / "data" / "agents"))


@dataclass(frozen=True)
class AuthSpec:
    """Separable sign-in store for `<agent>.auth = "shared"`: either a dedicated volume
    key from `[volumes]`, or credential files/dirs linked into `pandora-auth-<agent>`.

    `<agent>.auth = "shared"` never shares whole config dirs because they couple hooks,
    plugins, MCP servers and project-scoped sessions across projects; sharing a whole
    config dir is an explicit `mounts` override instead (docs/explanation/agents.md,
    security.md)."""

    volume: str | None = None
    files: tuple[str, ...] = ()
    dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Agent:
    """An agent definition, as load returns it: how to run the agent, and what it needs."""

    name: str
    command: str
    skip_permissions: tuple[str, ...]  # the args that skip its approval prompts
    env: Mapping[str, str]
    # <what> -> container path; volume pandora-<key>-<name>-<what>
    volumes: Mapping[str, str]
    allowlist: tuple[str, ...]  # runtime domains, read on the host for the firewall
    auth: AuthSpec | None = None
    # subcommand -> its own skip args; when set, even empty, skip_permissions is the bare
    # command's only; None (no table): skip_permissions go before any args
    skip_permissions_after: Mapping[str, tuple[str, ...]] | None = None
    # flags the agent refuses beside its skip args: a run with one gets none
    skip_permissions_unless: tuple[str, ...] = ()

    def skip_args(
        self, args: Sequence[str], config_args: Sequence[str] = ()
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The skip args to put before a run's args, and those to put after its first arg;
        config_args (the user's, put before args) only count for skip_permissions_unless."""
        if any(_is_flag(a, f) for a in (*config_args, *args) for f in self.skip_permissions_unless):
            return (), ()
        if self.skip_permissions_after is None or not args or args[0].startswith("-"):
            return self.skip_permissions, ()
        return (), self.skip_permissions_after.get(args[0], ())


def names() -> tuple[str, ...]:
    """The shipped agents' names, sorted."""
    return tuple(sorted(d.name for d in _DIR.iterdir() if (d / "agent.toml").is_file()))


def load(name: str) -> Agent:
    """The named agent's definition; refuses an unknown agent or an invalid agent.toml."""
    d = _DIR / name
    if not (d / "agent.toml").is_file():
        raise Error(f"unknown agent {name!r} (known: {', '.join(names())})")
    data = tomllib.loads((d / "agent.toml").read_text())
    _check_keys(data)
    volumes = data.get("volumes", {})
    return Agent(
        name=name,
        command=data["command"],
        skip_permissions=_skip_args(data["skip_permissions"]),
        skip_permissions_after=_skip_after(data.get("skip_permissions_after")),
        skip_permissions_unless=_flags(data.get("skip_permissions_unless", [])),
        env=data.get("env", {}),
        volumes=volumes,
        auth=_auth(data.get("auth"), volumes),
        allowlist=parse_allowlist((d / "allowlist").read_text()),
    )


def install_script(name: str) -> Path:
    """The agent's install.sh, which `pandora-install` runs as root at image build with the
    line's version (empty for a bare name)."""
    return _DIR / name / "install.sh"


def _skip_args(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
        raise Error("agent.toml: skip_permissions must be a list of strings")
    return tuple(value)


def _skip_after(value: Any) -> dict[str, tuple[str, ...]] | None:
    def strings(v: Any) -> bool:
        return isinstance(v, list) and all(isinstance(a, str) for a in v)

    if value is None:
        return None
    if not isinstance(value, dict) or not all(strings(v) for v in value.values()):
        raise Error("agent.toml: skip_permissions_after must map subcommands to lists of strings")
    return {k: tuple(v) for k, v in value.items()}


def _flags(value: Any) -> tuple[str, ...]:
    def flag(v: Any) -> bool:
        return isinstance(v, str) and len(v) > 1 and v.startswith("-")

    if not isinstance(value, list) or not all(flag(v) for v in value):
        raise Error("agent.toml: skip_permissions_unless must list flags (-x, --xx)")
    return tuple(value)


def _is_flag(arg: str, flag: str) -> bool:
    """arg is flag, with its value attached or not: `--prompt=x`, `-px`."""
    if flag.startswith("--"):
        return arg == flag or arg.startswith(f"{flag}=")
    return arg.startswith(flag) and not arg.startswith("--")


def _check_keys(data: dict[str, Any]) -> None:
    for key in data:
        if key not in _KEYS:
            raise Error(f"agent.toml: unknown key {key}")


def _auth(value: Any, volumes: Mapping[str, str]) -> AuthSpec | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not value:
        raise Error("agent.toml: auth must be a non-empty table")
    for key in value:
        if key not in _AUTH_KEYS:
            raise Error(f"agent.toml: unknown key auth.{key}")
    if "volume" in value and ("files" in value or "dirs" in value):
        raise Error("agent.toml: auth.volume cannot be combined with files or dirs")
    if "volume" in value:
        vol = value["volume"]
        if not isinstance(vol, str) or vol not in volumes:
            raise Error(f"agent.toml: auth.volume {vol!r} is not in [volumes]")
        return AuthSpec(volume=vol)
    auth_files = _auth_paths(value["files"], "files") if "files" in value else ()
    auth_dirs = _auth_paths(value["dirs"], "dirs") if "dirs" in value else ()
    if len({PurePosixPath(p).name for p in auth_files}) != len(auth_files):
        raise Error("agent.toml: auth.files basenames must be unique")
    return AuthSpec(files=auth_files, dirs=auth_dirs)


def _auth_paths(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(p, str) for p in value):
        raise Error(f"agent.toml: auth.{key} must be a non-empty list of strings")
    for p in value:
        if not p.startswith(_AGENT_HOME) or len(p) <= len(_AGENT_HOME) or ".." in PurePosixPath(p).parts:
            raise Error(f"agent.toml: auth.{key} path {p!r} must be under {_AGENT_HOME}")
    return tuple(value)


def parse_allowlist(text: str) -> tuple[str, ...]:
    """An allowlist file's entries: one per line, `#` comments and blank lines skipped."""
    lines = (line.split("#", 1)[0].strip().lower() for line in text.splitlines())
    return tuple(line for line in lines if line)
