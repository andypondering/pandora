"""Shared fixtures: Pandora's config and state dirs in tmp; recording the git commands
Pandora runs on the host; the default base image."""

import subprocess

import pytest

from pandora import images


@pytest.fixture(autouse=True)
def pandora_dirs(tmp_path_factory, monkeypatch) -> None:
    """No test reads the user's machine config or writes their state dir."""
    base = tmp_path_factory.mktemp("pandora-dirs")
    monkeypatch.setenv("PANDORA_CONFIG_DIR", str(base / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(base / "state"))


@pytest.fixture
def git_calls(monkeypatch) -> list[list[str]]:
    """Every git argv run through subprocess.run while the test runs (the calls still happen)."""
    calls: list[list[str]] = []
    real_run = subprocess.run

    def recording_run(args, *a, **kw):
        if args and args[0] == "git":
            calls.append(list(args))
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", recording_run)
    return calls


@pytest.fixture(scope="session")
def default_base() -> str:
    """The default base image, built once per run with --pull (Docker tests only)."""
    return images.build_base(images.DEFAULT_VARIANT)
