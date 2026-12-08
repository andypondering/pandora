"""Agent definitions, shipped as package data in `data/agents/<name>/`.

Each holds:
- `agent.toml` (command, skip-permissions flag, version source, env, volumes)
- `allowlist` (runtime domains, read on the host for the firewall)
- `install.sh` (run as root at image build by `pandora-install-agent`).
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from pandora import Error

VERSION_KINDS = ("manifest",)  # manifest:<url>: JSON with the latest "version"
_KEYS = {"command", "skip_permissions", "version_source", "env", "volumes"}
_DIR = Path(str(files("pandora") / "data" / "agents"))


@dataclass(frozen=True)
class Agent:
    name: str
    command: str
    skip_permissions: str  # the flag that skips its approval prompts
    version_source: str
    env: Mapping[str, str]
    volumes: Mapping[
        str, str
    ]  # <what> -> container path; volume pandora-<key>-<name>-<what>
    allowlist: tuple[str, ...]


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
        skip_permissions=data["skip_permissions"],
        version_source=data["version_source"],
        env=data.get("env", {}),
        volumes=data.get("volumes", {}),
        allowlist=parse_allowlist((d / "allowlist").read_text()),
    )


def install_script(name: str) -> Path:
    return _DIR / name / "install.sh"


def _check_keys(data: dict[str, Any]) -> None:
    for key in data:
        if key not in _KEYS:
            raise Error(f"agent.toml: unknown key {key}")


def parse_allowlist(text: str) -> tuple[str, ...]:
    """An allowlist file's entries: one per line, `#` comments and blank lines skipped."""
    lines = (line.split("#", 1)[0].strip().lower() for line in text.splitlines())
    return tuple(line for line in lines if line)
