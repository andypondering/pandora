# The agent's dev server

Tasks for seeing the agent's work running. The two ways to do it, and what opening the
agent's server hands over: [explanation/dev-server.md](../explanation/dev-server.md).

## See the agent's work in your own dev server

Take its branch as you take any of its work ([git.md](git.md#take-the-agents-work)); your
dev server reloads:

```sh
git fetch pandora
git diff main...pandora/feature-x    # review
git switch -c feature-x pandora/feature-x
```

## Let the agent check its own UI

Have it run the server and a headless browser (Playwright, a screenshot script) in its
container, and report test output or screenshots. Its server is reachable from inside the
container only.

## Open the agent's dev server on your host

`ports` is a loosening: read its key in [config.md](../reference/config.md#ports) before you
list one. Add it to your `.pandora/config.local.toml` or user config, then start a session
(`pandora AGENT` or `pandora exec`):

```toml
ports = ["5173"]               # http://127.0.0.1:5173 on your host
```

Open it in a separate browser profile, or a separate browser: no cookies, sign-ins or
extensions of yours. The server may listen on `localhost` in the container.

The port stays open while a session runs; stop the session when you're done.

## Open it from another machine

Name the address:

```toml
ports = ["0.0.0.0:5173:5173"]
```

Anyone who reaches your host on that port reaches the agent's server
([what that hands over](../explanation/dev-server.md#what-opening-the-agents-server-hands-over)).

## Find out why a port doesn't open

Binds, bind errors and failed connections go to the activity log, source `forward`:

```sh
pandora logs pandora
```

A host port already in use (another session's, another program's) is retried until it is free.
