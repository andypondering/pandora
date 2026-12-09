"""The agent container's docker arguments: create (with its config-hash label) and exec."""

from pathlib import Path

from pandora import containers, docker
from pandora.agents import Agent
from pandora.config import AgentSettings, MachineConfig
from pandora.project import Project, project_key

AGENT = Agent(
    name="agy",
    command="agy",
    skip_permissions="--yolo",
    env={"AGY_NO_UPDATE": "true", "SHARED": "agent"},
    volumes={"config": "/home/agent/.gemini"},
    allowlist=(),
)
CONFIG = MachineConfig(
    mounts={Path("/home/u/.ssh/known_hosts"): Path("/home/agent/.ssh/known_hosts")},
    env={"SHARED": "config"},
)


def project() -> Project:
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def without_hash(argv: list[str]) -> list[str]:
    i = argv.index(f"{docker.CONFIG_HASH_LABEL}={hash_of(argv)}")
    return argv[: i - 1] + argv[i + 1 :]


def hash_of(argv: list[str]) -> str:
    prefix = f"{docker.CONFIG_HASH_LABEL}="
    return next(a for a in argv if a.startswith(prefix)).removeprefix(prefix)


def test_agent_create_argv():
    p = project()
    argv = containers.agent_create_argv(p, "img", "sha256:1", [AGENT], CONFIG)
    assert without_hash(argv) == [
        "docker", "create", "--name", p.container,
        "--label", f"pandora.project={p.main_worktree}",
        "--label", "pandora.role=agent",
        "--network", f"container:{p.firewall}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--init",
        "-u", "agent", "-w", p.workspace,
        "--mount", f"type=volume,src={p.volume},dst=/workspaces",
        "--mount", f"type=bind,src={p.state_dir}/gitconfig,dst=/home/agent/.gitconfig,readonly",
        "--mount", "type=bind,src=/home/u/.ssh/known_hosts,dst=/home/agent/.ssh/known_hosts,readonly",
        "--mount", f"type=volume,src=pandora-{p.key}-agy-config,dst=/home/agent/.gemini",
        "-e", "AGY_NO_UPDATE=true", "-e", "SHARED=agent",
        "-e", "SHARED=config",  # later wins: the config overrides the agent
        "-e", "COLORTERM",  # the host's, without its value in the hash
        "img", "sleep", "infinity",
    ]  # fmt: skip


def test_agent_create_argv_without_agents_mounts_no_agent_volume():
    argv = containers.agent_create_argv(
        project(), "img", "sha256:1", [], MachineConfig()
    )
    assert not any("-agy-" in a for a in argv)


def test_mount_quotes_a_path_with_a_comma():
    # --mount takes CSV fields: an unquoted comma would start a new field
    argv = containers.agent_create_argv(
        project(), "img", "sha256:1", [],
        MachineConfig(mounts={Path("/a,b"): Path("/c")}),
    )  # fmt: skip
    assert 'type=bind,"src=/a,b",dst=/c,readonly' in argv


def test_config_hash_covers_the_arguments_and_the_image_id():
    def hash_with(image_id: str = "sha256:1", config: MachineConfig = CONFIG) -> str:
        return hash_of(
            containers.agent_create_argv(project(), "img", image_id, [AGENT], config)
        )

    assert hash_with() == hash_with()
    assert hash_with("sha256:2") != hash_with()
    assert hash_with(config=MachineConfig(env={"SHARED": "other"})) != hash_with()


def test_config_hash_is_sha256_of_the_argv_without_it_and_the_image_id():
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [AGENT], CONFIG)
    assert hash_of(argv) == docker.config_hash(without_hash(argv), "sha256:1")


def test_agent_exec_argv():
    p = project()
    argv = containers.agent_exec_argv(p, AGENT, ["-p", "hi"], AgentSettings(), tty=True)
    assert argv == [
        "docker", "exec", "-i", "-t", "-u", "agent", "-w", p.workspace, p.container,
        "agy", "-p", "hi",
    ]  # fmt: skip


def test_agent_exec_argv_adds_the_skip_flag_when_set_and_no_tty_without_one():
    p = project()
    argv = containers.agent_exec_argv(
        p, AGENT, ["x"], AgentSettings(skip_permissions=True), tty=False
    )
    assert argv == [
        "docker", "exec", "-i", "-u", "agent", "-w", p.workspace, p.container,
        "agy", "--yolo", "x",
    ]  # fmt: skip
