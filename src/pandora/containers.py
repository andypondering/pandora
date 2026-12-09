"""The agent container's docker arguments, built only from Pandora's code and the machine config.

agent_create_argv(): `docker create` joining the firewall's netns, with no capabilities and no
new privileges; mounts the clone's volume, the state dir's gitconfig (ro), the machine's mounts
(ro) and each installed agent's per-project volumes; its main process only sleeps (agents run
through agent_exec_argv). It carries a config-hash label: the hash of its arguments and the
image ID, which `up` compares to detect a changed config.
"""

import csv
import io
from collections.abc import Iterable, Mapping
from pathlib import Path

from pandora import docker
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
