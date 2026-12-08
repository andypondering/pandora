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
ln -s "$PWD/git-remote-pandora" ~/.local/bin/git-remote-pandora  # git's helper for the `pandora` remote
```

# The `.pandora` directory

⚠ The `.pandora/` directory holds the configuration to run the `pandora` container.
Review any changes to it before you trust the `pandora` container to cage your agent.

Some scenarios:

* You add domain names to `config.toml` allowlist to let it through the firewall.
* `Dockerfile` changes to what you run inside the container, plus its `RUN` steps
  at build time run without the firewall.
* You ask the agent to help you edit `pandora` config itself, at a side worktree.

`pandora` reads `.pandora/` from your main worktree, on the host: this is the config
under which `pandora` containers are run. The agent's clone and your other worktrees
hold their own copies: review their changes before you merge them to main worktree.

# Docker-in-docker

If your project needs `docker` inside `pandora`, you may mount a Docker socket
in the machine config's `[mounts]`. Gotchas:

- Containers started through it run beside `pandora`'s, not inside it: they
  bypass the `pandora` firewall.
- Access to the socket is root on the Docker host: the agent can start a
  privileged container or mount any host path, escaping the container and the
  read-only git protection.
- `docker run -v` paths are resolved on the Docker host, not in the `pandora`
  container.

TODO: full instructions for Docker-in-Docker.

# Development

- [uv](https://docs.astral.sh/uv/)

```sh
uv run pytest      # tests
uv run ty check    # typecheck
uv run ruff check  # lint
```
