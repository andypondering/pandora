# pandora

Run coding agents YOLO in a firewalled devcontainer

# Dependencies

- Python >= 3.11
- Docker
- git

# Installation

```sh
git clone /path/to/remote /path/to/pandora # TODO placeholder remote
cd /path/to/pandora # TODO placeholder
ln -s "$PWD/pandora" ~/.local/bin/pandora
```

# Development

- [uv](https://docs.astral.sh/uv/)

```sh
uv run pytest      # tests
uv run ty check    # typecheck
uv run ruff check  # lint
```
