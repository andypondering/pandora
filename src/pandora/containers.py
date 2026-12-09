"""The agent container's docker arguments, built only from Pandora's code and the machine config.

agent_create_argv(): `docker create` joining the firewall's netns, with no capabilities and no
new privileges; mounts the clone's volume, the state dir's gitconfig (ro), the machine's mounts
(ro) and each installed agent's per-project volumes; its main process only sleeps (agents run
through agent_exec_argv). It carries a config-hash label: the hash of its arguments and the
image ID, which `up` compares to detect a changed config.
up(): builds the images, inspects both containers, plans with plan() (a pure decision table),
asks before recreating a changed container or stopping agent sessions, acts, then adds the
host's `pandora` remote and seeds a new clone. A failed up removes the containers it created
and keeps volumes. Each create's argv is saved in the state dir to show what changed later.
"""

import csv
import io
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from pandora import Error, clone, config, docker, firewall, images
from pandora.agents import Agent
from pandora.config import AgentSettings, MachineConfig
from pandora.project import Project

USER = "agent"
WORKSPACES = "/workspaces"  # the clone's volume; the clone is at project.workspace
GITCONFIG = "/home/agent/.gitconfig"


def agent_volume(project: Project, agent: str, what: str) -> str:
    return f"pandora-{project.key}-{agent}-{what}"


def agent_create_argv(
    project: Project,
    image: str,
    image_id: str,
    installed: Iterable[Agent],
    config: MachineConfig,
) -> list[str]:
    """`docker create` of the agent container from image (whose ID is image_id), for the
    installed agents and the merged config."""
    installed = list(installed)
    argv = [
        "docker", "create", "--name", project.container,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        "--label", "pandora.role=agent",
        "--network", f"container:{project.firewall}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--init",
        "-u", USER, "-w", project.workspace,
        *_mounts(project, installed, config.mounts),
        *_env(installed, config.env),
    ]  # fmt: skip
    command = [image, "sleep", "infinity"]
    return [*argv, *docker.hash_label(argv + command, image_id), *command]


def agent_exec_argv(
    project: Project,
    agent: Agent,
    args: Iterable[str],
    settings: AgentSettings,
    *,
    tty: bool,
) -> list[str]:
    """`docker exec` of agent with args in the agent container; tty when stdin is a terminal
    (`docker exec -t` fails without one)."""
    skip = [agent.skip_permissions] if settings.skip_permissions else []
    return [
        "docker", "exec", "-i", *(["-t"] if tty else []),
        "-u", USER, "-w", project.workspace, project.container,
        agent.command, *skip, *args,
    ]  # fmt: skip


def _mounts(
    project: Project, installed: list[Agent], mounts: Mapping[Path, Path]
) -> list[str]:
    specs = [
        _mount("volume", project.volume, WORKSPACES),
        _mount("bind", project.state_dir / "gitconfig", GITCONFIG, readonly=True),
        *(_mount("bind", h, c, readonly=True) for h, c in mounts.items()),
        *(
            _mount("volume", agent_volume(project, a.name, what), path)
            for a in installed
            for what, path in a.volumes.items()
        ),
    ]
    return [arg for spec in specs for arg in ("--mount", spec)]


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


def _env(installed: list[Agent], env: Mapping[str, str]) -> list[str]:
    """-e options: the agents' env, then the config's (docker keeps the last of a name)."""
    pairs = [*(p for a in installed for p in a.env.items()), *env.items()]
    # COLORTERM without a value: docker reads the host's, and it stays out of the hash
    return [*(a for k, v in pairs for a in ("-e", f"{k}={v}")), "-e", "COLORTERM"]


# `up`'s plan: actions on the firewall and the agent, from what is there


@dataclass(frozen=True)
class Found:
    state: str  # "missing", "stopped" or "running"
    changed: bool = False  # its config-hash label differs from what up would create
    detached: bool = (
        False  # a running agent whose firewall started after it: only lo left
    )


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
    elif (
        fw.state == "stopped" or agent.detached
    ):  # only lo left; a restart rejoins the netns
        actions.append(("restart", "agent"))
    return actions


def stops_agent(actions: list[Action], agent: Found) -> bool:
    """Whether actions stop the running agent (and so its sessions)."""
    stopping = {("remove", "agent"), ("restart", "agent")}
    return agent.state == "running" and any(a in stopping for a in actions)


def sessions(top: str) -> list[str]:
    """The commands in `docker top <agent> -o pid,args` output beyond init and the main sleep."""
    commands = (
        line.split(None, 1)[1] for line in top.splitlines()[1:] if " " in line.strip()
    )
    return [
        c for c in commands
        if c != "sleep infinity" and not c.startswith("/sbin/docker-init")
    ]  # fmt: skip


# What changed: each create's argv (without its hash label) and inputs, saved in the state dir


def split_hash(argv: list[str]) -> tuple[list[str], str]:
    """(argv without its config-hash label, the hash)."""
    prefix = f"{docker.CONFIG_HASH_LABEL}="
    i = next(i for i, a in enumerate(argv) if a.startswith(prefix))
    return argv[: i - 1] + argv[i + 1 :], argv[i].removeprefix(prefix)


def save_record(path: Path, argv: list[str], inputs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"argv": argv, "inputs": inputs}, indent=1) + "\n")


def load_record(path: Path) -> dict | None:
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
    lines += [f"- {a}" for a in old_argv if a not in argv]
    lines += [f"+ {a}" for a in argv if a not in old_argv]
    lines += [f"- allowlist {e}" for e in old_inputs[1:] if e not in inputs[1:]]
    lines += [f"+ allowlist {e}" for e in inputs[1:] if e not in old_inputs[1:]]
    return lines


# up: build, inspect, plan, ask, act; then the clone's remote and seed


@dataclass(frozen=True)
class _Spec:
    name: str  # firewall or agent
    container: str
    argv: list[str]  # its create argv, with the config-hash label
    inputs: list[str]  # the rest of what its hash covers: image ID (, allowlist)


def up(
    project: Project,
    cfg: MachineConfig,
    *,
    recreate: bool,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
) -> None:
    """Bring the project's firewall and agent up with cfg (merged config): create what is
    missing, start what is stopped, recreate on recreate or a change ask approves; then
    seed a new clone. On failure, remove the containers this run created; keep volumes."""
    config.write_gitconfig(project.state_dir / "gitconfig", project.main_worktree, cfg)
    images.ensure_base(project)
    run_image = images.build_project(project)
    fw_image = images.ensure_firewall()
    installed = images.installed_agents(run_image)
    allowlist = list(firewall.compose(cfg.allowlist, installed))
    fw_id, run_id = docker.image_id(fw_image), docker.image_id(run_image)
    specs = {
        "firewall": _Spec("firewall", project.firewall,
                          firewall.create_argv(project, fw_image, fw_id, allowlist),
                          [fw_id, *allowlist]),
        "agent": _Spec("agent", project.container,
                       agent_create_argv(project, run_image, run_id, installed, cfg),
                       [run_id]),
    }  # fmt: skip
    fw, fw_started = _find(project, specs["firewall"])
    agent, agent_started = _find(project, specs["agent"])
    if agent.state == fw.state == "running" and fw_started > agent_started:
        agent = Found("running", agent.changed, detached=True)
    volumes = _volumes(project, installed)
    recreate_fw, recreate_agent = _decide(project, specs, fw, agent, recreate, ask, say)
    actions = plan(fw, agent, recreate_fw, recreate_agent)
    if stops_agent(actions, agent):
        _confirm_sessions(project, ask)
    _act(project, specs, actions, volumes, allowlist, fw_image, fw_id, say)


def _find(project: Project, spec: _Spec) -> tuple[Found, str]:
    """The container's Found and its start time; refuses one of another project."""
    data = docker.inspect_container(spec.container)
    if data is None:
        return Found("missing"), ""
    labels = data["Config"].get("Labels") or {}
    docker.check_owner("container", spec.container, labels, project.main_worktree)
    state = "running" if data["State"]["Running"] else "stopped"
    changed = labels.get(docker.CONFIG_HASH_LABEL) != split_hash(spec.argv)[1]
    return Found(state, changed), data["State"].get("StartedAt", "")


def _volumes(project: Project, installed: Iterable[Agent]) -> list[str]:
    """The missing volumes of the clone and the agents; refuses one of another project."""
    names = [project.volume] + [
        agent_volume(project, a.name, what) for a in installed for what in a.volumes
    ]
    missing = []
    for name in names:
        data = docker.inspect_volume(name)
        if data is None:
            missing.append(name)
        else:
            docker.check_owner(
                "volume", name, data.get("Labels"), project.main_worktree
            )
    return missing


def _decide(
    project: Project,
    specs: dict[str, _Spec],
    fw: Found,
    agent: Found,
    recreate: bool,
    ask: Callable[[str], bool],
    say: Callable[[str], None],
) -> tuple[bool, bool]:
    """(recreate the firewall, recreate the agent): all on recreate, else the changed ones
    when ask approves."""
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
        saved = load_record(_record(project, spec))
        say(f"The {spec.name}'s config changed:")
        for line in describe_change(saved, split_hash(spec.argv)[0], spec.inputs):
            say(f"  {line}")
    if ask("Recreate the changed containers?"):
        return fw.changed, agent.changed
    say("Keeping the existing containers: they run with the old config.")
    return False, False


def _confirm_sessions(project: Project, ask: Callable[[str], bool]) -> None:
    top = docker.run(["docker", "top", project.container, "-o", "pid,args"])
    running = sessions(top)
    if running and not ask(
        "Stop the running agent sessions?\n" + "".join(f"  {s}\n" for s in running)
    ):
        raise Error("agent sessions still running; nothing changed")


def _act(
    project: Project,
    specs: dict[str, _Spec],
    actions: list[Action],
    volumes: list[str],
    allowlist: list[str],
    fw_image: str,
    fw_id: str,
    say: Callable[[str], None],
) -> None:
    created: list[str] = []
    try:
        for name in volumes:  # else --mount would make unlabelled ones
            docker.run(["docker", "volume", "create",
                        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}", name])  # fmt: skip
        for verb, which in actions:
            spec = specs[which]
            say(f"{verb} {which}")
            if verb == "remove":
                docker.remove(spec.container)
            elif verb == "create" and which == "firewall":
                firewall.start(project, allowlist, fw_image, fw_id)
                created.append(spec.container)
            elif verb == "create":
                docker.run(spec.argv)
                created.append(spec.container)
                docker.run(["docker", "start", spec.container])
            elif which == "firewall":
                firewall.start_checked(project)
            else:
                docker.run(["docker", verb, spec.container])
            if verb == "create":
                save_record(
                    _record(project, spec), split_hash(spec.argv)[0], spec.inputs
                )
        clone.add_remote(project)
        _seed_if_new(project)
    except Error:
        for container in reversed(created):
            docker.remove(container)
        raise


def _record(project: Project, spec: _Spec) -> Path:
    return project.state_dir / f"{spec.name}.json"


def _seed_if_new(project: Project) -> None:
    """Seed the clone when it has no .git; a failed seed is removed, so the next up reseeds."""
    git_dir = f"{project.workspace}/.git"
    try:
        docker.exec_in(project.container, ["test", "-e", git_dir])
        return
    except Error:
        pass
    try:
        clone.seed(project)
    except Error:
        docker.exec_in(project.container, ["rm", "-rf", git_dir])
        raise
