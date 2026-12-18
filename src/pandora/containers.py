"""A project's two containers, the firewall and the agent: their create arguments, and
bringing them up, starting, stopping, removing and listing them.

The agent container joins the firewall's network namespace by ID: a new firewall needs a
new agent container, and a firewall started after the agent leaves the agent only lo.
"""

import csv
import hashlib
import io
import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from pandora import Error, activity, clone, config, docker, firewall, images, passthrough, session
from pandora.agents import Agent
from pandora.config import AgentSettings, Config
from pandora.project import Project, Repo, resolve_repos

WORKSPACES = clone.WORKSPACES  # the clones' volume; the primary's is clone.workspace
GITCONFIG = "/home/agent/.gitconfig"
# Read-only: the agent connects to the sessions' sockets but can't write in a host dir.
SESSIONS = "/run/pandora"
# nested_containers: Podman's storage, in a volume: its overlay can't stack on the container's
# overlayfs root (the extension makes the dir agent's, so a new volume takes that owner)
CONTAINERS_STORAGE = "/home/agent/.local/share/containers"
# Shared file-based auth volumes mount per agent here so installed agents don't collide.
# Credential files are symlinked into the mount, not bind-mounted one by one: an agent's
# temp-then-rename onto a bind-mounted file fails with EBUSY.
AUTH_MOUNT_ROOT = "/home/agent/.pandora-auth"


def nested_profile() -> Path:
    """The agent's seccomp profile with nested_containers; docker reads it client-side.

    Docker's default profile plus the namespace and mount calls rootless Podman needs;
    keyctl, bpf, io_uring, perf_event_open and userfaultfd stay blocked, and clone3 gets
    ENOSYS as in Docker's. Reread docs/explanation/docker-in-docker.md (what holds in nested
    containers) before changing it."""
    return images.data_dir() / "seccomp" / "nested.json"


def agent_volume(project: Project, agent: str, what: str) -> str:
    """The name of agent's volume what (a key of its volumes) in project."""
    return f"pandora-{project.key}-{agent}-{what}"


def auth_volume(agent: str) -> str:
    """The name of agent's shared auth volume (`<agent>.auth = "shared"`)."""
    return f"pandora-auth-{agent}"


def _shared_auth(agent: Agent, cfg: Config) -> bool:
    return agent.auth is not None and cfg.agent_settings(agent.name).auth == "shared"


def agent_create_argv(
    project: Project,
    image: str,
    image_id: str,
    installed: Iterable[Agent],
    config: Config,
    private: Iterable[str] = (),
) -> list[str]:
    """`docker create` of the agent container from image (whose ID is image_id), for the
    installed agents and the merged config; the hash also covers private (private_inputs)."""
    installed = list(installed)
    nested = config.nested_containers is True
    argv = [
        "docker", "create", "--name", project.container,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        *docker.instance_label(project.instance),
        *docker.worktree_label(project.config_root, project.main_worktree),
        "--label", "pandora.role=agent",
        "--network", f"container:{project.firewall}",
        *(_nested_security() if nested else _security()), "--init",
        # no -w: docker would make the missing clone dir root-owned, and the seed would fail;
        # execs pass -w
        "-u", docker.USER,
        *_mounts(project, installed, config),
        *_env(installed, config.env),
        *(a for f in config.env_file for a in ("--env-file", str(f))),
    ]  # fmt: skip
    command = [image, "sleep", "infinity"]  # agents run through agent_exec_argv
    # argv names the profile's path only: its content must reach the hash too
    profile = [_profile_digest()] if nested else []
    label = docker.hash_label(argv + command, image_id, *private, *profile)
    return [*argv, *label, *command]


def _profile_digest() -> str:
    return "seccomp sha256:" + hashlib.sha256(nested_profile().read_bytes()).hexdigest()


def _security() -> list[str]:
    return ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]


def _nested_security() -> list[str]:
    """Rootless Podman's needs: newuidmap's file caps (so no no-new-privileges), SETUID
    and SETGID to use them, namespace and mount calls, mounting /proc, pasta's tun."""
    # not a privileged or rootful daemon: root could drop the firewall's rules; not sysbox:
    # it fails in a shared netns; not rootless dockerd: no gain over Podman
    return [
        "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID",
        "--security-opt", f"seccomp={nested_profile()}",
        "--security-opt", "systempaths=unconfined",
        "--device", "/dev/net/tun",
    ]  # fmt: skip


def private_inputs(config: Config, environ: Mapping[str, str]) -> list[str]:
    """What the agent's env holds beyond its argv: each env file's digest, each bare
    KEY's host value. Only in the config hash, never in the saved record."""
    return [
        *(f"{f} sha256:{_digest(f)}" for f in config.env_file),
        *(
            f"{e}={environ[e]}" if e in environ else e
            for e in config.env
            if "=" not in e
        ),
    ]


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as e:
        raise Error(f"env_file {path}: {e.strerror}") from e


def agent_exec_argv(
    project: Project,
    agent: Agent,
    args: Iterable[str],
    settings: AgentSettings,
    *,
    tty: bool,
    options: Iterable[str] = (),
) -> list[str]:
    """`docker exec` of agent with args in the agent container, with the user's exec
    options; tty when stdin is a terminal (`docker exec -t` fails without one)."""
    args = list(args)
    skip = settings.skip_permissions
    before, after = agent.skip_args(args, settings.args) if skip else ((), ())
    return [
        *passthrough.exec_prefix(project, tty=tty), *options, project.container,
        agent.command, *before, *settings.args, *args[:1], *after, *args[1:],
    ]  # fmt: skip


def _mounts(
    project: Project, installed: list[Agent], cfg: Config
) -> list[str]:
    proj_vols, auth_vols = _agent_volumes(project, installed, cfg)
    mounts = cfg.mounts_for(a.name for a in installed)
    specs = [
        _mount("volume", project.volume, WORKSPACES),
        _mount("bind", project.state_dir / "gitconfig", GITCONFIG, readonly=True),
        _mount("bind", session.socket_dir(project), SESSIONS, readonly=True),
        *mounts,  # as the user wrote them, bind sources made absolute
        *(_mount("volume", n, path) for n, path in proj_vols),
        *(_mount("volume", n, path) for n, path, _ in auth_vols),
    ]
    return [arg for spec in specs for arg in ("--mount", spec)]


def _agent_volumes(
    project: Project, installed: Iterable[Agent], cfg: Config
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """(project volumes [(name, path)], shared auth volumes [(name, path, agent)])."""
    installed = list(installed)
    overridden = {
        dst
        for m in cfg.mounts_for(a.name for a in installed)
        if (dst := config.mount_dst(m)) is not None
    }
    proj: list[tuple[str, str]] = []
    auth: list[tuple[str, str, str]] = []
    for a in installed:
        shared = _shared_auth(a, cfg)
        for what, path in a.volumes.items():
            if config.clean_mount_path(path) in overridden:
                continue
            if shared and a.auth is not None and a.auth.volume == what:
                auth.append((auth_volume(a.name), path, a.name))
            else:
                proj.append((agent_volume(project, a.name, what), path))
        if shared and a.auth is not None and a.auth.files:
            auth.append((auth_volume(a.name), f"{AUTH_MOUNT_ROOT}/{a.name}", a.name))
    if cfg.nested_containers is True:
        proj.append((f"pandora-{project.key}-containers", CONTAINERS_STORAGE))
    return proj, auth


def _mount(
    kind: str, src: str | Path, dst: str | Path, *, readonly: bool = False
) -> str:
    """A --mount value: CSV fields, so a path with a comma or quote is quoted."""
    # --mount, not -v: a missing bind source fails instead of becoming an empty root-owned dir
    fields = [
        f"type={kind}",
        f"src={src}",
        f"dst={dst}",
        *(["readonly"] if readonly else []),
    ]
    out = io.StringIO()
    csv.writer(out, lineterminator="").writerow(fields)
    return out.getvalue()


def _env(installed: list[Agent], env: Iterable[str]) -> list[str]:
    """-e options: the agents' env, then the config's (docker keeps the last of a name)."""
    entries = [*(f"{k}={v}" for a in installed for k, v in a.env.items()), *env]
    # COLORTERM without a value: docker reads the host's, and it stays out of the hash
    return [*(a for e in entries for a in ("-e", e)), "-e", "COLORTERM"]


@dataclass(frozen=True)
class Found:
    """A container as up finds it, the input to plan."""

    state: str  # "missing", "stopped" or "running"
    changed: bool = False  # its config-hash label differs from what up would create
    # a running agent whose firewall started after it: only lo left
    detached: bool = False


Action = tuple[str, str]  # (create|start|restart|remove, firewall|agent)


def plan(
    fw: Found, agent: Found, recreate_fw: bool, recreate_agent: bool
) -> list[Action]:
    """What up does, in order; create includes the start (and the firewall's checks)."""
    new_fw = fw.state == "missing" or recreate_fw
    # docker joins the firewall's netns by ID: a new firewall needs a new agent
    new_agent = agent.state == "missing" or recreate_agent or new_fw
    actions: list[Action] = []
    if new_agent and agent.state != "missing":
        actions.append(("remove", "agent"))
    if new_fw:
        if fw.state != "missing":
            actions.append(("remove", "firewall"))
        actions.append(("create", "firewall"))
    elif fw.state == "stopped":
        actions.append(("start", "firewall"))
    if new_agent:
        actions.append(("create", "agent"))
    elif agent.state == "stopped":
        actions.append(("start", "agent"))
    elif fw.state == "stopped" or agent.detached:
        # only lo left; a restart rejoins the netns
        actions.append(("restart", "agent"))
    return actions


def split_hash(argv: list[str]) -> tuple[list[str], str]:
    """(argv without its config-hash label, the hash)."""
    prefix = f"{docker.CONFIG_HASH_LABEL}="
    i = next(i for i, a in enumerate(argv) if a.startswith(prefix))
    return argv[: i - 1] + argv[i + 1 :], argv[i].removeprefix(prefix)


def save_record(path: Path, argv: list[str], inputs: list[str]) -> None:
    """Save a create's argv (without its hash label) and inputs to path, in the state dir,
    for describe_change to compare against at the next up."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"argv": argv, "inputs": inputs}, indent=1) + "\n")


def load_record(path: Path) -> dict | None:
    """The record save_record wrote to path; None when missing or unreadable."""
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def describe_change(
    saved: dict | None, argv: list[str], inputs: list[str]
) -> list[str]:
    """What differs from saved: the image (inputs[0]), arguments, allowlist (inputs[1:])."""
    if saved is None:
        return ["config changed (no record of the previous one)"]
    old_argv, old_inputs = saved["argv"], saved["inputs"]
    lines = ["image rebuilt"] if old_inputs[:1] != inputs[:1] else []
    lines += [f"- {m}" for a, m in _masked(old_argv) if a not in argv]
    lines += [f"+ {m}" for a, m in _masked(argv) if a not in old_argv]
    lines += [f"- {_entry(e)}" for e in old_inputs[1:] if e not in inputs[1:]]
    lines += [f"+ {_entry(e)}" for e in inputs[1:] if e not in old_inputs[1:]]
    return lines or ["an env file or a host env value changed"]  # private_inputs


def _masked(argv: list[str]) -> list[tuple[str, str]]:
    """Each argument with how describe_change shows it: a -e KEY=VAL as KEY=*** (secrets)."""
    return [
        (a, f"{a.partition('=')[0]}=***" if prev == "-e" and "=" in a else a)
        for prev, a in zip(["", *argv], argv)
    ]


def _entry(entry: str) -> str:
    """A firewall entry as describe_change names it."""
    if entry.startswith(firewall.CARVE_OUT):
        return f"denylist {entry.removeprefix(firewall.CARVE_OUT)}"
    if entry.startswith(firewall.PRIVATE_DNS):
        return f"private_dns {entry.removeprefix(firewall.PRIVATE_DNS)}"
    return f"allowlist {entry}"


def _check_nested(cfg: Config, image: str) -> None:
    """Refuse nested_containers when image lacks the podman extension, or holds a file that
    would raise the agent to root (no no-new-privileges there)."""
    if cfg.nested_containers is not True:
        return
    if "podman" not in images.installed_extensions(image):
        raise Error(
            "nested_containers needs the podman extension: uncomment "
            "`RUN pandora-install podman` in .pandora/Dockerfile, then run `pandora up`"
        )
    # refused, not stripped in a last layer (silent): they have no valid use, as setuid
    # never works in the default mode (no-new-privileges) either
    if found := images.privileged_files(image):
        raise Error(
            "nested_containers refuses setuid and setgid programs (and cap_setuid or "
            "cap_setgid file caps): there they make the agent root on the host "
            "(docs/explanation/docker-in-docker.md). Remove them in .pandora/Dockerfile, e.g. "
            f"`RUN chmod ug-s <path>` or `setcap -r <path>`: {', '.join(found)}"
        )


@dataclass(frozen=True)
class _Spec:
    name: str  # firewall or agent
    container: str
    argv: list[str]  # its create argv, with the config-hash label
    inputs: list[str]  # the rest of what its hash covers: image ID (, allowlist)


@dataclass(frozen=True)
class _Firewall:
    """The firewall's spec and what its files and create are made from."""

    spec: _Spec
    allowlist: list[str]  # composed
    check_hostnames: bool
    image: str
    image_id: str
    log_opts: list[str]

    def create(self, project: Project) -> None:
        firewall.start(
            project, self.allowlist, self.image, self.image_id,
            check_hostnames=self.check_hostnames, log_opts=self.log_opts,
        )  # fmt: skip


def up(
    project: Project,
    cfg: Config,
    *,
    recreate: bool,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
    check_changes: bool = True,
) -> None:
    """Create, start or recreate (on recreate, or a change ask approves) the firewall and
    agent with cfg (merged), then seed each repo's new clone; a failure removes what this run
    created. Without check_changes, existing containers count as unchanged."""
    if project.worktree:
        say(f"config from {project.config_root}")
    repos = resolve_repos(project, cfg.repos, cfg.dest)  # its refusals come before anything is made
    clone.check_placed(project, repos)
    session.make_socket_dir(project)  # makes the private state dir, before its files
    config.write_gitconfig(project.state_dir / "gitconfig", project.main_worktree, cfg)
    build = cfg.images_build is True
    images.ensure_base(project, build=build, dockerfile=cfg.images_dockerfile)
    run_image = images.build_project(project, dockerfile=cfg.images_dockerfile)
    fw_image = images.ensure_firewall(build=build)
    installed = images.installed_agents(run_image)
    _check_nested(cfg, run_image)
    fw_id, run_id = docker.image_id(fw_image), docker.image_id(run_image)
    fw = _firewall(project, cfg, installed, fw_image, fw_id)
    specs = {
        "firewall": fw.spec,
        "agent": _Spec("agent", project.container,
                       agent_create_argv(project, run_image, run_id, installed, cfg,
                                         private_inputs(cfg, os.environ)),
                       [run_id]),
    }  # fmt: skip
    if check_changes:
        fw_found, agent_found = _find_both(project, fw.spec.argv, specs["agent"].argv)
    else:
        fw_found, agent_found = _find_both(project, None, None)
    volumes = _missing_volumes(project, installed, cfg)
    hint = worktree_mismatch(project, "up")
    recreate_fw, recreate_agent = _decide(
        project, specs, fw_found, agent_found, recreate, ask, say, hint
    )
    actions = plan(fw_found, agent_found, recreate_fw, recreate_agent)
    _act(project, specs, actions, volumes, fw, repos, say)
    # Only sync auth links if the running container matches the current config (not
    # declined recreate, which keeps the old container and its mounts as they are).
    if not agent_found.changed or ("create", "agent") in actions:
        _sync_auth_links(project, installed, cfg, say)
    symlinks = cfg.symlinks_for(a.name for a in installed)
    _make_links(project, symlinks, say)  # after _act: a failed one keeps the containers
    if _starts_agent(actions):
        _post_start(project, cfg.post_start, say)


def reload_firewall(
    project: Project, cfg: Config, *, say: Callable[[str], None]
) -> None:
    """Apply cfg's firewall config to the running firewall in place (the agent keeps its
    netns) when it differs from what the firewall has; says what changed."""
    data = _inspect_owned(project, project.firewall)
    if data is None:
        raise Error("no firewall: `pandora up` creates it")
    image = images.run_image(project)
    # the installed agents, and so their allowlist entries, come from the image
    if docker.inspect_image(image) is None:
        raise Error("the project image is not built: `pandora up` builds it")
    installed = images.installed_agents(image)
    fw_image = images.FIREWALL_TAG
    fw = _firewall(project, cfg, installed, fw_image, docker.image_id(fw_image))
    argv, config_hash = split_hash(fw.spec.argv)
    if _current_hash(project, project.firewall, data) == config_hash:
        say("the firewall's config is unchanged")
        return
    _say_change(project, fw.spec, say)
    firewall.reload(
        project, fw.allowlist, fw.image_id,
        check_hostnames=fw.check_hostnames, config_hash=config_hash,
    )  # fmt: skip
    save_record(_record(project, fw.spec), argv, fw.spec.inputs)
    say("reloaded the firewall")


def _firewall(
    project: Project,
    cfg: Config,
    installed: Iterable[Agent],
    fw_image: str,
    fw_id: str,
) -> _Firewall:
    """The firewall for cfg (merged) and the installed agents."""
    installed = tuple(installed)
    config_allowlist = cfg.allowlist_for(a.name for a in installed)
    allowlist = list(
        firewall.compose(config_allowlist, installed, cfg.denylist, cfg.private_dns)
    )
    check = cfg.check_hostnames is not False  # unset: on
    log = firewall.log_opts(cfg.log_size(), cfg.log_files())
    argv = firewall.create_argv(
        project, fw_image, fw_id, allowlist, check_hostnames=check, log_opts=log
    )
    spec = _Spec("firewall", project.firewall, argv, [fw_id, *allowlist])
    return _Firewall(spec, allowlist, check, fw_image, fw_id, log)


def _current_hash(project: Project, container: str, data: dict) -> str | None:
    """The config hash the container (data: its inspect data) runs with: the firewall's
    last reload's, else its label's (fixed at create)."""
    if container == project.firewall and (last := firewall.applied(container)):
        return last["config_hash"]
    return (data["Config"].get("Labels") or {}).get(docker.CONFIG_HASH_LABEL)


def _find_both(
    project: Project, fw_argv: list[str] | None, agent_argv: list[str] | None
) -> tuple[Found, Found]:
    """The firewall's and the agent's Found, changed against the create argvs given (none:
    never changed); refuses a container of another project."""
    fw, fw_started = _find(project, project.firewall, fw_argv)
    agent, agent_started = _find(project, project.container, agent_argv)
    if agent.state == fw.state == "running" and fw_started > agent_started:
        agent = Found("running", agent.changed, detached=True)
    return fw, agent


def _find(
    project: Project, container: str, argv: list[str] | None
) -> tuple[Found, str]:
    """The container's Found and its start time."""
    data = _inspect_owned(project, container)
    if data is None:
        return Found("missing"), ""
    state = "running" if data["State"]["Running"] else "stopped"
    changed = (
        argv is not None
        and _current_hash(project, container, data) != split_hash(argv)[1]
    )
    return Found(state, changed), data["State"].get("StartedAt", "")


def _inspect_owned(project: Project, container: str) -> dict | None:
    return docker.owned_container(container, project.main_worktree, project.instance)


MissingVolumes = tuple[list[str], list[tuple[str, str]]]


def _missing_volumes(
    project: Project, installed: Iterable[Agent], cfg: Config
) -> MissingVolumes:
    """The missing project volumes and shared auth volumes; refuses one owned elsewhere."""
    proj_vols, auth_vols = _agent_volumes(project, installed, cfg)
    proj_names = [project.volume, *(n for n, _ in proj_vols)]
    missing_proj = [
        n
        for n in proj_names
        if docker.owned_volume(n, project.main_worktree, project.instance) is None
    ]
    missing_auth = [
        (n, agent)
        for n, _, agent in auth_vols
        if docker.owned_auth_volume(n, agent) is None
    ]
    return missing_proj, missing_auth


def _decide(
    project: Project,
    specs: dict[str, _Spec],
    fw: Found,
    agent: Found,
    recreate: bool,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
    hint: Iterable[str] = (),
) -> tuple[bool, bool]:
    """(recreate the firewall, recreate the agent): all on recreate, else the changed ones
    when ask approves. hint: said before the question (worktree_mismatch)."""
    if recreate:
        return True, True
    changed = [
        (s, f)
        for s, f in ((specs["firewall"], fw), (specs["agent"], agent))
        if f.changed
    ]
    if not changed:
        return False, False
    for spec, _ in changed:
        _say_change(project, spec, say)
    fw_saved = load_record(_record(project, specs["firewall"]))
    if (
        fw.changed and not agent.changed and fw_saved
        and fw_saved["inputs"][:1] == specs["firewall"].inputs[:1]  # same image
    ):  # fmt: skip
        say("To keep the agent running instead, answer no and run `pandora fw reload`.")
    for line in hint:
        say(line)
    if ask("Recreate the changed containers?"):
        return fw.changed, agent.changed
    say("Keeping the existing containers: they run with the old config.")
    return False, False


def _say_change(project: Project, spec: _Spec, say: Callable[[str], None]) -> None:
    saved = load_record(_record(project, spec))
    say(f"The {spec.name}'s config changed:")
    for line in describe_change(saved, split_hash(spec.argv)[0], spec.inputs):
        say(f"  {line}")


def _act(
    project: Project,
    specs: dict[str, _Spec],
    actions: list[Action],
    volumes: MissingVolumes,
    fw: _Firewall,
    repos: tuple[Repo, ...],
    say: Callable[[str], None],
) -> None:
    created: list[str] = []
    proj_volumes, auth_volumes = volumes
    try:
        for name in proj_volumes:
            docker.create_volume(name, project.main_worktree, project.instance)
        for name, agent in auth_volumes:
            docker.create_auth_volume(name, agent)
        for verb, which in actions:
            spec = specs[which]
            say(f"{verb} {which}")
            if verb == "remove":
                _remove(project, spec.container)
            elif verb == "create" and which == "firewall":
                fw.create(project)
                created.append(spec.container)
            elif verb == "create":
                docker.run(spec.argv)
                created.append(spec.container)
                docker.run(["docker", "start", spec.container])
            else:
                _start(project, verb, which)
            if verb == "create":
                save_record(
                    _record(project, spec), split_hash(spec.argv)[0], spec.inputs
                )
        _clones(project, repos, say)
    except Error:  # volumes stay: they may hold the agent's work
        for container in reversed(created):
            _remove(project, container)
        raise


def _remove(project: Project, container: str) -> None:
    """Remove the container; the firewall's log is saved to the host first."""
    if container == project.firewall:
        firewall.remove(project)
    else:
        docker.remove(container)


def _start(project: Project, verb: str, which: str) -> None:
    """A start or restart action: the firewall's start is checked."""
    if which == "firewall":
        firewall.start_checked(project)
    else:
        docker.run(["docker", verb, project.container])


def _record(project: Project, spec: _Spec) -> Path:
    return project.state_dir / f"{spec.name}.json"


# The links script, in docs/reference/config.md verbatim: each (target, link) pair, in order
LINK_SCRIPT = """set -e
while [ $# -gt 0 ]; do
    if [ -d "$2" ] && [ ! -L "$2" ]; then
        echo "$2 is a directory: remove it, or link elsewhere" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$2")"
    ln -sfn "$1" "$2"
    shift 2
done"""


def link_argv(links: Iterable[tuple[str, str]]) -> list[str]:
    """The argv that runs LINK_SCRIPT in the agent container for links: (target, link)."""
    return ["bash", "-c", LINK_SCRIPT, "bash", *(p for pair in links for p in pair)]


def _make_links(
    project: Project, links: tuple[tuple[str, str], ...], say: Callable[[str], None]
) -> None:
    if not links:
        return
    for target, link in links:
        say(f"link {link} -> {target}")
    docker.exec_in(project.container, link_argv(links), what="symlinks")


# Remove only symlinks pointing into the shared auth mount root; user files and other
# symlinks stay untouched when switching back to `auth = "project"`.
UNLINK_AUTH_SCRIPT = r"""set -e
root="$1"; shift
for p in "$@"; do
    if [ -L "$p" ]; then
        case "$(readlink "$p")" in
            "$root"/*) rm -f "$p"; printf '%s\n' "$p" ;;
        esac
    fi
done"""


def unlink_auth_argv(paths: Iterable[str], root: str = AUTH_MOUNT_ROOT) -> list[str]:
    """The argv that runs UNLINK_AUTH_SCRIPT in the agent container."""
    return ["bash", "-c", UNLINK_AUTH_SCRIPT, "bash", root, *paths]


def _sync_auth_links(
    project: Project,
    installed: Iterable[Agent],
    cfg: Config,
    say: Callable[[str], None],
) -> None:
    to_link: list[tuple[str, str]] = []
    to_unlink: list[str] = []
    for a in installed:
        if not a.auth or not a.auth.files:
            continue
        if _shared_auth(a, cfg):
            for path in a.auth.files:
                to_link.append(
                    (f"{AUTH_MOUNT_ROOT}/{a.name}/{PurePosixPath(path).name}", path)
                )
        else:
            to_unlink.extend(a.auth.files)
    if to_link:
        for target, link in to_link:
            say(f"link {link} -> {target}")
        docker.exec_in(project.container, link_argv(to_link), what="auth symlinks")
    if to_unlink:
        removed = docker.exec_in(
            project.container, unlink_auth_argv(to_unlink), what="auth symlinks"
        )
        for path in removed.splitlines():
            if path in to_unlink:
                say(f"unlink {path}")


def _clones(
    project: Project, repos: tuple[Repo, ...], say: Callable[[str], None]
) -> None:
    """Record the repos, add their remotes, ensure their outboxes, seed their new clones:
    parents first, so a nested clone goes into its parent's checkout."""
    clone.save_repos(project, repos)  # the helper accepts the repos' seeding pushes by it
    for repo in repos:
        clone.add_remote(project, repo)
    for repo in repos:
        clone.ensure_outbox(project, repo.dest)
    for repo in sorted(repos, key=lambda r: r.dest.count("/")):
        _seed_if_new(project, repo, say)


def _seed_if_new(project: Project, repo: Repo, say: Callable[[str], None]) -> None:
    """Seed repo's clone when it has no .git; a failed seed is removed, so the next up
    reseeds."""
    git_dir = f"{WORKSPACES}/{repo.dest}/.git"
    try:
        docker.exec_in(project.container, ["test", "-e", git_dir])
        return
    except Error:
        pass
    say(f"seed {WORKSPACES}/{repo.dest} from {repo.host}")
    try:
        clone.seed(project, repo)
    except Error:
        docker.exec_in(project.container, ["rm", "-rf", git_dir])
        raise


def _starts_agent(actions: list[Action]) -> bool:
    return any(which == "agent" and verb != "remove" for verb, which in actions)


def _post_start(
    project: Project, lines: tuple[str, ...], say: Callable[[str], None]
) -> None:
    """Run the post_start lines in the primary clone, in order, as compose runs its hooks:
    the first failure ends them and fails the command; the containers stay."""
    for line in lines:
        say(f"post_start: {line}")
        code = docker.exec_shown(
            project.container, ["bash", "-c", line], workdir=clone.workspace(project)
        )
        if code:
            say(f"post_start_failed {activity.format_fields(exit=code, cmd=line)}")
            raise Error(f"post_start failed (exit {code}): {line}")


def start(
    project: Project, *, say: Callable[[str], None], post_start: tuple[str, ...] = ()
) -> None:
    """Start the firewall, then the agent, as created: no build, no change check; a
    running agent whose firewall had stopped is restarted. post_start runs after the
    agent's start."""
    fw, agent = _find_both(project, None, None)
    if "missing" in (fw.state, agent.state):
        raise Error("the containers are not created: run `pandora up`")
    actions = plan(fw, agent, recreate_fw=False, recreate_agent=False)
    for verb, which in actions:
        say(f"{verb} {which}")
        _start(project, verb, which)
    if _starts_agent(actions):
        _post_start(project, post_start, say)


def stop(project: Project, *, say: Callable[[str], None]) -> None:
    """Stop the agent, then the firewall, keeping them."""
    running = [c for c, data in _existing(project) if data["State"]["Running"]]
    for container in running:
        say(f"stop {container}")
        docker.run(["docker", "stop", container])


def ensure_running(
    project: Project, cfg: Config, *, say: Callable[[str], None]
) -> None:
    """Create what is missing (up, with no change check), else start what is stopped;
    applying a config change stays up's job."""
    fw, agent = _find_both(project, None, None)
    if "missing" in (fw.state, agent.state):
        up(project, cfg, recreate=False, ask=_unasked, say=say, check_changes=False)
    else:
        start(project, say=say, post_start=cfg.post_start)


def _unasked(question: str) -> bool:
    # up without check_changes asks nothing: its only question is about a change
    raise AssertionError(f"unexpected question: {question}")


def installed_names(project: Project) -> list[str]:
    """The agents the running agent container's image installed."""
    return docker.exec_in(project.container, ["cat", "/etc/pandora/agents"]).split()


def check_installed(project: Project, name: str) -> None:
    """Refuse agent name unless the running agent container's image installed it."""
    if name not in installed_names(project):
        raise Error(
            f"{name} is not installed in the project image: enable it in "
            ".pandora/Dockerfile, then run `pandora up`"
        )


def check_worktree(
    project: Project,
    command: str,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
) -> bool:
    """Check that the containers run with the config of the worktree command uses (-W);
    True to go on: they do (or don't exist), or ask approves after the mismatch is said."""
    lines = worktree_mismatch(project, command)
    if not lines:
        return True
    for line in lines:
        say(line)
    return ask(f"Run {command} with {_config_of(project, project.config_root)} anyway?")


def worktree_note(project: Project) -> str | None:
    """One line on the containers' config when it is not from project's config_root."""
    lines = worktree_mismatch(project, "")
    return lines[0] if lines else None


def worktree_mismatch(project: Project, command: str) -> list[str]:
    """What differs and how to run command (`pandora [-W] command`) with the containers'
    config; none when it matches or there are no containers."""
    ran = _running_worktree(project)
    root = project.config_root
    if ran is None or ran == root:
        return []
    said = (
        f"The containers run with {_config_of(project, ran)}, "
        f"not {_config_of(project, root)}."
    )
    if ran == project.main_worktree:
        hint = f"For that config, run `pandora {command}` without -W."
    elif not ran.exists():
        hint = (
            "" if command == "up"  # up's own question is about recreating them
            else "`pandora up` recreates them with the main worktree's config."
        )  # fmt: skip
    elif ran == project.here:
        hint = f"For that config, run `pandora -W {command}`."
    else:
        hint = f"For that config, run `pandora -W {command}` in {ran}."
    return [said, hint] if hint else [said]


def _running_worktree(project: Project) -> Path | None:
    """The worktree whose config created the containers (by the agent's label, else the
    firewall's); None without containers."""
    for container in (project.container, project.firewall):
        data = _inspect_owned(project, container)
        if data is not None:
            labels = data["Config"].get("Labels") or {}
            return Path(labels.get(docker.WORKTREE_LABEL, project.main_worktree))
    return None


def _config_of(project: Project, root: Path) -> str:
    if root == project.main_worktree:
        return "the main worktree's config"
    return f"the config of worktree {root}" + ("" if root.exists() else " (removed)")


def _existing(project: Project) -> list[tuple[str, dict]]:
    """The agent, then the firewall, each with its inspect data, when it exists."""
    return [
        (c, data)
        for c in (project.container, project.firewall)
        if (data := _inspect_owned(project, c)) is not None
    ]


def down(
    project: Project,
    *,
    volumes: bool,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
) -> None:
    """Remove the agent and firewall containers, and with volumes the project's volumes;
    every question comes before any removal."""
    found = _existing(project)
    names = []
    if volumes:
        names = docker.project_volumes(project.main_worktree, project.instance)
    clones = ", ".join(f"{WORKSPACES}/{r.dest}" for r in clone.load_repos(project))
    if names and not ask(
        f"Remove these volumes? They hold the unfetched commits of the clones ({clones}), "
        "the agents' sign-ins and sessions.\n" + "".join(f"  {n}\n" for n in names)
    ):
        raise Error("volumes kept; nothing changed")
    for container, _ in found:
        say(f"remove {container}")
        _remove(project, container)
    if names:
        say("remove volumes")
        docker.run(["docker", "volume", "rm", *names])


@dataclass(frozen=True)
class Listed:
    """A project instance in `ls`: its dir name, compose-style status, main worktree
    path, linked worktree whose config (-W) its containers run with, and instance name."""

    name: str
    status: str
    directory: str
    worktree: str = ""
    instance: str | None = None


def list_projects(*, all: bool) -> list[Listed]:
    """The project instances with running containers; with all, also stopped ones and
    those with only volumes left (the clone may hold unfetched work)."""
    label = f"label={docker.PROJECT_LABEL}"
    owner = f'{{{{.Label "{docker.PROJECT_LABEL}"}}}}'
    inst = f'{{{{.Label "{docker.INSTANCE_LABEL}"}}}}'
    worktree = f'{{{{.Label "{docker.WORKTREE_LABEL}"}}}}'
    state = "{{.State}}"
    out = docker.run(["docker", "ps", *(["-a"] if all else []), "--filter", label,
                      "--format", f"{owner}\t{inst}\t{worktree}\t{state}"])  # fmt: skip
    states = [_split4(line) for line in out.splitlines()]
    if not all:
        return listed(states, [])
    out = docker.run(["docker", "volume", "ls", "--filter", label,
                      "--format", f"{owner}\t{inst}"])  # fmt: skip
    return listed(states, [_split2(line) for line in out.splitlines()])


def _split4(line: str) -> tuple[str, str, str, str]:
    directory, instance, worktree, state = line.rsplit("\t", 3)
    return directory, instance, worktree, state


def _split2(line: str) -> tuple[str, str]:
    directory, instance = line.rsplit("\t", 1)
    return directory, instance


def listed(
    states: Iterable[tuple[str, str, str, str]], volumes: Iterable[tuple[str, str]]
) -> list[Listed]:
    """Project instances from (directory, instance, worktree, state) tuples and volume
    (directory, instance) pairs, sorted by name, directory, then instance."""
    by_key: dict[tuple[str, str | None], Counter[str]] = {}
    worktrees: dict[tuple[str, str | None], str] = {}
    for directory, inst_raw, worktree, state in states:
        key = (directory, inst_raw or None)
        by_key.setdefault(key, Counter())[state] += 1
        if worktree:
            worktrees[key] = worktree
    volume_counts = Counter((d, i or None) for d, i in volumes)
    rows = [
        Listed(
            Path(d).name, _status(by_key.get((d, i)), volume_counts[(d, i)]), d,
            worktrees.get((d, i), ""), i,
        )
        for d, i in by_key.keys() | volume_counts.keys()
    ]  # fmt: skip
    return sorted(rows, key=lambda r: (r.name, r.directory, r.instance or ""))


def _status(states: Counter[str] | None, volumes: int) -> str:
    if not states:
        return f"volumes({volumes})"
    return ", ".join(f"{s}({n})" for s, n in sorted(states.items()))
