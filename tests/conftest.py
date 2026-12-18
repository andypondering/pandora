"""Shared fixtures and the Docker test-group flags (README's Tests section).

Every test runs with Pandora's system config, user config and state dirs in tmp
(`pandora_dirs`, autouse); unit tests need no Docker, `-m docker` tests do.
"""

import subprocess

import pytest

from pandora import images


# Docker test groups beyond the day-to-day run; each flag implies `-m docker`.
GROUPS = {
    "--distros": "every base image distro, not only the default (Debian)",
    "--agents": "the real agent installs (downloads)",
    "--full": "both: --distros and --agents",
}


def pytest_addoption(parser) -> None:
    for flag, what in GROUPS.items():
        parser.addoption(flag, action="store_true", help=f"Docker tests on {what}")


def pytest_configure(config) -> None:
    """A group flag implies `-m docker`, unless -m was given on the command line."""
    # "not docker" is the pyproject addopts default: any other value came from the user.
    if any(config.getoption(f) for f in GROUPS) and config.option.markexpr == "not docker":
        config.option.markexpr = "docker"


def pytest_collection_modifyitems(config, items) -> None:
    """Drop the Docker tests on a non-default distro without --distros, and the `agents`
    tests without --agents (--full: neither)."""
    full = config.getoption("--full")
    distros, agents = full or config.getoption("--distros"), full or config.getoption("--agents")
    keep, drop = [], []
    for item in items:
        params = item.callspec.params if hasattr(item, "callspec") else {}
        other_distro = params.get("base", images.DEFAULT_VARIANT) != images.DEFAULT_VARIANT
        skip = item.get_closest_marker("docker") and other_distro and not distros
        skip = skip or (item.get_closest_marker("agents") and not agents)
        (drop if skip else keep).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep


@pytest.fixture(autouse=True)
def pandora_dirs(tmp_path_factory, monkeypatch) -> None:
    """No test reads the host's system or user config or writes their state dir."""
    base = tmp_path_factory.mktemp("pandora-dirs")
    monkeypatch.setenv("PANDORA_SYSTEM_CONFIG_DIR", str(base / "system"))
    monkeypatch.setenv("PANDORA_CONFIG_DIR", str(base / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(base / "state"))


@pytest.fixture
def git_calls(monkeypatch) -> list[list[str]]:
    """Every git argv run through subprocess.run while the test runs.

    Records, doesn't stub: the git commands still run.
    """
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
