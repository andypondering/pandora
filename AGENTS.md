# Project
Pandora - run coding agents YOLO in a firewalled devcontainer.

# Stack
- Python >= 3.11
- cli: argparse
- tests: pytest
- uv: dev env only

# Structure
- `pandora` - entrypoint: sh wrapper to python cli
- `src/pandora/` - main package
- `tests/`

# Commands
- Run: `./pandora` (or `uv run pandora`)
- Test: `uv run pytest`
- Typecheck: `uv run ty check`

# Verification
After every change, run in this order:
1. `uv run ty check`
2. `uv run pytest`

Lint and format are handled by hooks. Skip the global "run lint" step; don't run ruff manually.
