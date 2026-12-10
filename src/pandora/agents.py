"""Agent definitions: package data in `data/agents/<name>/`.

Each holds `agent.toml`, its runtime `allowlist` and its `install.sh`;
optionally the commented snippets `init` pastes into the config templates:
- `config-env.toml`: top-level lines in the env area;
- `config-firewall.toml`: entries in the commented multi-line `allowlist = [`;
- `config-section.toml`: its `[<name>]` section.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from pandora import Error

_KEYS = {"command", "skip_permissions", "env", "volumes"}
_DIR = Path(str(files("pandora") / "data" / "agents"))


@dataclass(frozen=True)
class Agent:
    name: str
    command: str
    skip_permissions: tuple[str, ...]  # the args that skip its approval prompts
    env: Mapping[str, str]
    # <what> -> container path; volume pandora-<key>-<name>-<what>
    volumes: Mapping[str, str]
    allowlist: tuple[str, ...]  # runtime domains, read on the host for the firewall


def names() -> tuple[str, ...]:
    return tuple(sorted(d.name for d in _DIR.iterdir() if (d / "agent.toml").is_file()))


def load(name: str) -> Agent:
    d = _DIR / name
    if not (d / "agent.toml").is_file():
        raise Error(f"unknown agent {name!r} (known: {', '.join(names())})")
    data = tomllib.loads((d / "agent.toml").read_text())
    _check_keys(data)
    return Agent(
        name=name,
        command=data["command"],
        skip_permissions=_skip_args(data["skip_permissions"]),
        env=data.get("env", {}),
        volumes=data.get("volumes", {}),
        allowlist=parse_allowlist((d / "allowlist").read_text()),
    )


def install_script(name: str) -> Path:
    """Run as root at image build by `pandora-install-agent`, with the line's version
    (empty for a bare name)."""
    return _DIR / name / "install.sh"


def config_snippet(name: str, part: str) -> str:
    """The agent's commented `config-<part>.toml` for the config templates; "" when absent."""
    path = _DIR / name / f"config-{part}.toml"
    return path.read_text() if path.is_file() else ""


def _skip_args(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
        raise Error("agent.toml: skip_permissions must be a list of strings")
    return tuple(value)


def _check_keys(data: dict[str, Any]) -> None:
    for key in data:
        if key not in _KEYS:
            raise Error(f"agent.toml: unknown key {key}")


def parse_allowlist(text: str) -> tuple[str, ...]:
    """An allowlist file's entries: one per line, `#` comments and blank lines skipped."""
    lines = (line.split("#", 1)[0].strip().lower() for line in text.splitlines())
    return tuple(line for line in lines if line)
