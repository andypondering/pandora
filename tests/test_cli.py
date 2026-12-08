"""Smoke tests for the CLI skeleton and the ./pandora wrapper."""

import subprocess
import tomllib
from pathlib import Path

import pytest

from pandora import __version__
from pandora.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert __version__ == pyproject["project"]["version"]


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"pandora {__version__}"


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "usage: pandora" in capsys.readouterr().out


def test_wrapper_runs_without_install():
    result = subprocess.run(
        [str(ROOT / "pandora"), "--version"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},  # no venv on PATH: the host's python3
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"pandora {__version__}"
