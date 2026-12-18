# The firewall

Tasks for the agent's firewall: what it may reach, and what it was refused. How the
firewall works: [explanation/firewall.md](../explanation/firewall.md).

A change to the `firewall.*` keys takes effect with `pandora fw reload`: the firewall
applies it, and the agent and its sessions keep running. `pandora up` applies it too, but
asks to recreate both containers instead.

## Allow a domain

Add it to the project's `.pandora/config.toml` (shared with your team) or to your
`.pandora/config.local.toml` or user config (yours only), then run `pandora fw reload`:

```toml
firewall.allowlist = ["github.com", "api.github.com", "registry.npmjs.org"]
```

A domain covers its subdomains. The agent can send data to it as well as fetch from it
([security.md](../explanation/security.md#your-baseline)).

## Take out a domain someone else allowed

For a project entry or an agent's own domain: add it to your `.pandora/config.local.toml`
or user config, then run `pandora fw reload`:

```toml
firewall.denylist = ["registry.npmjs.org"]
```

Taking out an agent's own domain breaks that agent
([`firewall.denylist`](../reference/config.md#firewalldenylist)).

## Check the effective allowlist

`pandora config` lists it: Pandora's base list, the installed agents' domains and your
config files' entries, each with the files that list it, then the denylist.

## See what the firewall blocked

```sh
pandora logs firewall           # the whole log; pandora fw logs is the same
pandora logs firewall -n 20     # its last 20 lines
pandora logs firewall -f        # follow it
pandora logs -f                 # follow it and Pandora's activity log, merged
```

Every line starts with a UTC timestamp. By component:

- `dns: blocked host=example.com qtype=A`: the agent looked up a domain that isn't
  allowlisted, and its tools report that the name couldn't be resolved. Allowlist the
  domain if the agent needs it. Reverse lookups (`dig -x`) show as
  `dns: blocked host=4.3.2.1.in-addr.arpa qtype=PTR`. `dns: allowed host=...` records
  allowlisted lookups.
- `packet: blocked ...` / `packet: denied ...`: the agent connected to an address nothing
  allows, or an address on `firewall.denylist`. Map the destination address back to a domain
  with `dig -x` or your tools' error output, then allowlist the domain (or address/port).
  `packet: allowed ...` records new non-relayed connections accepted by the ruleset.
- `relay: blocked proto=tls host=example.com ...` / `relay: blocked proto=http host=... status=403 ...`:
  the hostname relay refused a connection. Allowlist `host` if the agent needs it; `host=-`
  means the agent sent no name ([Turn the hostname check
  off](#turn-the-hostname-check-off)). `relay: allowed ...` records accepted TLS/HTTP
  connections with host, status (HTTP), and byte count.
- `dns: warn msg="possible DNS-rebind attack detected: <name>"`: an allowlisted domain
  answered with a private address, and the firewall dropped the answer ([Reach an internal
  domain](#reach-an-internal-domain)).
- `firewall: started`, `firewall: reloaded`: a start, a `pandora fw reload`.

`pandora logs pandora` shows what the agent fetched and pushed
([cli.md](../reference/cli.md#the-activity-log)). How the firewall's log is kept:
[explanation/firewall.md](../explanation/firewall.md#the-firewalls-log).

## Reach a server on your host

For a model server, or a dev database, on your Docker host. Two choices set who else
reaches it:

1. **Where the server listens.** On Docker's bridge address (`172.17.0.1` on a default
   install: the address `host-gateway` stands for,
   [explanation/firewall.md](../explanation/firewall.md#the-host-host-gateway)), containers
   on Docker's bridge reach it, the agent's included, and your LAN doesn't. On all addresses
   (`0.0.0.0`) your LAN reaches it too. On `127.0.0.1` the agent can't. For Ollama:
   `OLLAMA_HOST=172.17.0.1:11434`.
2. **What you allowlist.** `host-gateway` with the server's port opens that port only;
   `host-gateway` alone opens every port on your host that listens on the bridge address
   or on all addresses:

   ```toml
   firewall.allowlist = ["host-gateway:11434"]
   ```

Run `pandora fw reload`. The agent reaches the server as `host.docker.internal`: its
settings name `http://host.docker.internal:11434`.

## Reach a server on your LAN

List the server's address and port; the server listens on its LAN address. Without a
port, every port on that address opens, and a range opens every host in it:

```toml
firewall.allowlist = ["192.168.1.50:8000"]
```

## Reach another container

Such as a database from your Compose stack. The firewall sits on Docker's default bridge,
and Docker keeps other networks apart from it: publish the container's port on your host,
then reach it as [a server on your host](#reach-a-server-on-your-host).

```yaml
ports: ["172.17.0.1:5432:5432"]
```

Published on Docker's bridge address, the port is out of your LAN's reach; published on
all addresses (`"5432:5432"`), your LAN reaches it too; bound to `127.0.0.1`, the agent
can't. Then allowlist the port:

```toml
firewall.allowlist = ["host-gateway:5432"]
```

The agent connects to `host.docker.internal:5432`. To run your app for the agent to see:
[docker-in-docker.md](docker-in-docker.md#run-the-app-on-your-docker).

## Reach an internal domain

For your company's internal names, or a registry on your LAN, whose DNS answers with
private addresses. Allowlist the domain, and list it in `firewall.private_dns`, so the
firewall keeps its private answers ([`firewall.private_dns`](../reference/config.md#firewallprivate_dns)):

```toml
firewall.allowlist = ["git.corp.example.com"]
firewall.private_dns = ["corp.example.com"]
```

## Use a package mirror

Allowlist the mirror and point the tools at it with `env`, then run `pandora up`: a
changed `env` takes recreating the agent container, not a reload.

```toml
firewall.allowlist = ["npm.corp.example.com"]
env = ["NPM_CONFIG_REGISTRY=https://npm.corp.example.com/"]
```

## Turn the hostname check off

For a tool that sends TLS without a server name, or traffic other than HTTP and TLS, to an
allowlisted domain on port 80 or 443. Set it in any config file, then run
`pandora fw reload`:

```toml
firewall.check_hostnames = false
```

This is a loosening: the agent reaches the other sites on an allowlisted domain's shared
addresses ([`firewall.check_hostnames`](../reference/config.md#firewallcheck_hostnames)).
