"""Shared fixtures: recording the git commands pandora runs on the host."""

import subprocess

import pytest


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
