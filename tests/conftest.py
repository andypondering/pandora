"""Shared fixtures: Pandora's config and state dirs in tmp; recording the git commands
Pandora runs on the host; the default base image. --all-variants: Docker tests on every base
variant, not only the default one."""

import subprocess

import pytest

from pandora import images


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--all-variants", action="store_true",
        help="Docker tests on every base image variant (slow), not only the default one",
    )  # fmt: skip


def pytest_collection_modifyitems(config, items) -> None:
    """Without --all-variants, drop the Docker tests on a non-default base variant."""
    if config.getoption("--all-variants"):
        return
    keep, drop = [], []
    for item in items:
        params = item.callspec.params if hasattr(item, "callspec") else {}
        variant = params.get("base", images.DEFAULT_VARIANT)
        other = item.get_closest_marker("docker") and variant != images.DEFAULT_VARIANT
        (drop if other else keep).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep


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
