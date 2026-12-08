"""pandora: Run coding agents YOLO in a firewalled devcontainer."""

# NOTE: keep in step with pyproject.toml's version (tests check it);
# the ./pandora wrapper runs uninstalled, so importlib.metadata can't supply it.
__version__ = "0.1.0"


class Error(Exception):
    """A user-facing failure: the CLI prints its message and exits non-zero."""
