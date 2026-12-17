# The agent's dev server

The agent can run your app's dev server in its container to check its own work. You can
see that work on your host in two ways: run the agent's branch in your own dev server (the
default), or open the agent's running server through [`ports`](../reference/config.md#ports), a
loosening you turn on yourself. This page shows both, what each costs, and what opening
the agent's server hands over.

## Quick ref: Common tasks

**See the agent's work in your own dev server.** Take its branch as you take any of its
work ([git.md](git.md)); your dev server reloads:

```sh
git fetch pandora
git diff main...pandora/feature-x    # review
git switch -c feature-x pandora/feature-x
```

**Let the agent check its own UI.** It runs the server and a headless browser (Playwright,
a screenshot script) in its container, and reports test output or screenshots. Nothing
leaves the container: its server is reachable from inside only.

**Open the agent's dev server on your host.** In your `.pandora/config.local.toml` or user
config, then start a session (`pandora AGENT` or `pandora exec`):

```toml
ports = ["5173"]               # http://127.0.0.1:5173 on your host
```

Open it in a separate browser profile ([What opening it hands over](#what-opening-the-agents-server-hands-over)).
The server may listen on `localhost` in the container, a dev server's default.

**Open it from another machine.** Name the address: `ports = ["0.0.0.0:5173:5173"]`.
Anyone who reaches your host on that port reaches the agent's server ([Limits](#limits)).

## Two ways to work with an agent

### Each runs a copy

The agent works like a teammate on another branch. It runs and tests its copy of the app
in its container; you run yours on your host, and take its changes when you choose: a
fetch, a review, a checkout or merge, and your dev server reloads.

- Its code reaches your host as commits. Nothing of it runs there before you take it.
- Two copies of the app run at once: two dev servers, two databases or a shared one, twice
  the memory. Inside the agent's container its ports don't clash with yours: it has its own
  network namespace.
- You see its work when it commits, not as it types.
- Your dev server then runs the agent's code with your full permissions, outside any
  container. Review is what guards that step.

### You browse the agent's server

You open the agent's running server in your browser through `ports`.

- One copy of the app runs; you see each change as the agent saves it.
- Its code runs in your browser before you review it, and changes there while you watch.
  That is a channel out of the firewall: the next section.

## What opening the agent's server hands over

Pandora's rule: the agent never runs code on your host by itself, and never reaches the
network beyond the allowlist. What it hands over waits for your review: commits you fetch,
config changes you merge. Once you take them, running them is your call.

A forwarded port is not such a hand-over. Opening the page consents to a channel, not to
code you have read: the agent's server answers each request as it likes, and hot reload
pushes new code into an open tab without any action of yours. That code runs with your
browser's network:

- **The browser is the agent's way out.** Its JavaScript can send your code, secrets it
  read, anything, to any server. Reading a reply needs that server's consent (CORS);
  sending doesn't. The firewall never sees it.
- **Your other local services.** The page can call servers on your host and LAN: a model
  server, a notebook, your router's admin page, another dev server. Browsers don't ask
  before a `localhost` page calls `localhost`.
- **Your other local apps' cookies.** Cookies are not isolated by port (RFC 6265): a page
  on `localhost:5173` reads and sets the cookies of every other app on `localhost`, your
  own dev server's login included.
- **A wider bind** (`0.0.0.0:...`) lets anyone who reaches your host connect in and fetch
  whatever the agent serves: data out, without the agent sending a packet.
- **The project file can list ports.** An entry in a committed `.pandora/config.toml`
  takes a host port for every teammate's session, maybe one another tool expects (a
  database, a sign-in callback on a fixed port). Review it as you review code.

What it cannot do: the browser's sandbox bounds the page. It runs no program on your host,
short of a browser exploit. The agent can't add a port, pick its host side, or open your
browser: `ports` is read on the host, and there is no browser hand-off from the container.

To narrow it:

- open the agent's server in a separate browser profile (or browser): no cookies, sign-ins
  or extensions of yours;
- keep the default `127.0.0.1` bind;
- stop the session when you're done: the port closes with it.

Through the first way, the agent's code runs on your host too, unsandboxed, but only after
your review: the line is drawn at review, not at what the code could do.

## How forwarding works

While a session runs, Pandora listens on each entry's host address and port. Each
connection runs `docker exec` into the firewall container as `nobody`, where socat
connects to the agent's port on loopback (`127.0.0.1`, else `::1`): the agent's container
shares the firewall's network namespace.

- The firewall's input chain stays loopback and replies only. Nothing from outside reaches
  the namespace: other containers and your LAN can't connect to the agent's server, and
  your host firewall is never bypassed. Docker's `-p` is not used.
- A server listening on `localhost` in the container works; it needn't listen on
  `0.0.0.0`.
- A host port already in use (another session's, another program's) is retried every
  second, so a second session takes it over when the first ends. Binds, bind errors and
  failed connections go to the activity log (`pandora logs pandora`, source `forward`).

## Limits

- **Only during a session**: the port closes when the last session ends; a server the agent
  left running stays in the container, unreachable.
- **A `docker exec` per connection**: about a tenth of a second to open each; browsers keep
  connections open, so a page feels it once. `session.max_connections` caps them.
- **TCP only**: no UDP, no port ranges.
- **Every account on your host** can connect to a `127.0.0.1` port.
- **Editors that attach to the container** forward ports on their own, past `ports`: VS
  Code's Dev Containers forwards every port a process listens on, by default
  (`remote.autoForwardPorts`).

## How others handle it

The risk of opening an agent's server in the browser is rarely raised. One sandbox
project's maintainer states it, and accepts it as no worse than running the app on the
host ([rein #179](https://github.com/TomHennen/rein/issues/179)). The vendor docs of Docker
Sandboxes, Codex, Cursor, GitHub Copilot and VS Code, and the public discussion of agent
sandboxes, don't mention it.

Tools that forward:

- **Docker Sandboxes** (`sbx -p`, `sbx ports publish`): you publish ports, bound to
  `127.0.0.1` by default.
- **container-use**: the agent picks the ports, bound to every address on the host.
- **Cursor cloud agents**: every port the agent listens on reaches your `localhost` by
  default ([forum](https://forum.cursor.com/t/disabling-port-forwarding-from-background-agents/115556)).
- **VS Code Dev Containers**: `forwardPorts`, and every listening port by default.
- **GitHub Copilot's cloud sandbox**: a port forwarded to a private URL behind your GitHub
  sign-in; it firewalls the agent's own browser, not yours.

Tools that isolate or restrict:

- **Claude Desktop** shows previews in its own pane, with its own cookies, and leaves SSH
  port forwarding off ([docs](https://code.claude.com/docs/en/desktop.md)).
- **Anthropic sandbox-runtime** (Claude Code's sandbox): binding a port is off by default
  (`allowLocalBinding`); the setting is to come from the user or admin, "never from a
  project's own files"; Claude Code's docs warn that a non-loopback listener takes
  connections from other machines.
- **GitHub Codespaces**: ports are private by default, each on its own origin.
- **E2B**: private sandbox access by default
  ([docs](https://e2b.dev/docs/network/restrict-public-access.md)).

The common way to accept an agent's work is the first way here: cloud agents (Codex, Claude
Code on the web, Jules, Copilot) deliver a branch or pull request, and you run it by
checking it out. Codex's "Handoff to Local" moves the agent's work into your checkout to
"run your existing development server"
([docs](https://developers.openai.com/codex/app/worktrees.md)); Conductor's Spotlight
testing runs one stack from the repo root and brings each agent's changes into it
([docs](https://www.conductor.build/docs/reference/scripts/spotlight-testing)). Tools that
run a copy per agent give each its own port range (Conductor's `CONDUCTOR_PORT`), since
ports and databases are the most common complaint about running several copies.

Full comparison of the projects surveyed: [alternatives.md](alternatives.md).
