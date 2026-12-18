# The agent's dev server

The agent can run your app's dev server in its container to check its own work. You can
see that work on your host in two ways: run the agent's branch in your own dev server (the
default), or open the agent's running server through [`ports`](../reference/config.md#ports), a
loosening you turn on yourself. This page covers what each costs, what opening the
agent's server hands over, and how forwarding works. Steps for both:
[how-to/dev-server.md](../how-to/dev-server.md).

## Two ways to work with an agent

### Each runs a copy

The agent works like a teammate on another branch. It runs and tests its copy of the app
in its container; you run yours on your host, and take its changes when you choose: a
fetch, a review, a checkout or merge, and your dev server reloads. Cloud agents deliver
their work the same way, as a branch or pull request you check out.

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

Pandora's line is drawn at review: what the agent hands over waits until you can review it
([security.md](security.md#the-line-pandora-holds)). A forwarded port is not such a
hand-over. Opening the page consents to a channel, not to code you have read: the agent's
server answers each request as it likes, and hot reload pushes new code into an open tab
without any action of yours. That code runs with your browser's network:

- **The browser is the agent's way out.** Its JavaScript can send your code, secrets it
  read, anything, to any server. Reading a reply needs that server's consent (CORS);
  sending doesn't. The firewall never sees it.
- **Your other local services.** The page can call servers on your host and LAN: a model
  server, a notebook, your router's admin page, another dev server. Browsers do not ask
  before a `localhost` page calls `localhost`
  ([Local Network Access](https://github.com/WICG/local-network-access/blob/067168a9203339d1a919e85e05d3d16fd72d15b2/explainer.md?plain=1#L70-L77)).
- **Your other local apps' cookies.** Cookies are not isolated by port
  ([RFC 6265](https://www.rfc-editor.org/rfc/rfc6265.html#section-8.5)): a page on
  `localhost:5173` reads and sets the cookies of every other app on `localhost`, your own
  dev server's login included.
- **A wider bind** (`0.0.0.0:...`) lets anyone who reaches your host connect in and fetch
  whatever the agent serves: data out, without the agent sending a packet.
- **The project file can list ports.** An entry in a committed `.pandora/config.toml`
  takes a host port for every teammate's session, maybe one another tool expects (a
  database, a sign-in callback on a fixed port). Review it as you review code.

What it cannot do: the browser's sandbox bounds the page. It runs no program on your host,
short of a browser exploit. The agent can't add a port, pick its host side, or open your
browser: `ports` is read on the host, and there is no browser hand-off from the container.

So `ports` ships empty and binds loopback: few tools that forward an agent's ports name
this risk, and those that act on it restrict
([alternatives.md](alternatives.md#ports-seeing-the-agents-running-app)).

To narrow it:

- open the agent's server in a separate browser profile (or browser): no cookies, sign-ins
  or extensions of yours;
- keep the default `127.0.0.1` bind;
- stop the session when you're done: the port closes with it.

Through the first way, the agent's code runs on your host too, unsandboxed, but only after
your review: the line is drawn at review, not at what the code could do.

## How forwarding works

While a session runs, Pandora listens on each entry's host address and port and forwards
connections into the agent container's loopback:

- The firewall's inbound rules stay loopback-only (Docker's `-p` is not used). Nothing from
  your LAN or other containers can connect to the agent's server, and your host firewall
  is never bypassed.
- A server listening on `localhost` in the container works without binding `0.0.0.0`.
- If a host port is busy (such as from a session that is still closing), Pandora retries
  until it is free. Bind errors and failed connections appear in the activity log
  (`pandora logs pandora`).

## Limits of port forwarding

- **Only during a session**: the port closes when the last session ends; a server the agent
  left running stays in the container, unreachable.
- **Per-connection setup overhead**: opening a new forwarded connection takes about a tenth
  of a second; browsers reuse connections, and `session.max_connections` caps concurrent
  connections.
- **TCP only**: no UDP, no port ranges.
- **Every account on your host** can connect to a `127.0.0.1` port.
- **Editors that attach to the container** forward ports on their own, past `ports`: VS
  Code's Dev Containers forwards every port a process listens on by default
  ([`remote.autoForwardPorts`](https://github.com/microsoft/vscode/blob/7823f6e3639130980032ade5c9c32c89303b27f7/src/vs/workbench/contrib/remote/common/remote.contribution.ts#L227-L246)).
