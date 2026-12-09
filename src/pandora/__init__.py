"""Pandora: Run coding agents YOLO in a firewalled devcontainer."""

# NOTE: keep in step with pyproject.toml's version (tests check it);
# the ./pandora wrapper runs uninstalled, so importlib.metadata can't supply it.
__version__ = "0.1.0"

# Prefix of every git command Pandora runs on the host: the project's config may be
# agent-written, so its hooks and fsmonitor must not run.
HOST_GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")


class Error(Exception):
    """A user-facing failure: the CLI prints its message and exits non-zero."""
