"""The agent container's docker arguments: create (with its config-hash label) and exec."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from pandora import Error, containers, docker, firewall
from pandora.agents import Agent, AuthSpec
from pandora.config import AgentSettings, Config
from pandora.project import Project, project_key
from pandora.clone import workspace

AGENT = Agent(
    name="agy",
    command="agy",
    skip_permissions=("--yolo", "--no-ask"),
    env={"AGY_NO_UPDATE": "true", "SHARED": "agent"},
    volumes={"config": "/home/agent/.gemini"},
    allowlist=(),
)
CONFIG = Config(
    mounts=(
        "type=bind,src=/home/u/.ssh/known_hosts,dst=/home/agent/.ssh/known_hosts,readonly",
    ),
    env=("SHARED=config",),
    env_file=(Path("/home/u/a.env"),),
)


def project() -> Project:
    """A project at a fixed host path; nothing is created on disk."""
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def without_hash(argv: list[str]) -> list[str]:
    """argv less its config-hash `--label` pair, to compare the rest exactly."""
    i = argv.index(f"{docker.CONFIG_HASH_LABEL}={hash_of(argv)}")
    return argv[: i - 1] + argv[i + 1 :]


def hash_of(argv: list[str]) -> str:
    """The config hash in argv's config-hash label."""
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
        "-u", "agent",
        "--mount", f"type=volume,src={p.volume},dst=/workspaces",
        "--mount", f"type=bind,src={p.state_dir}/gitconfig,dst=/home/agent/.gitconfig,readonly",
        "--mount", f"type=bind,src={p.state_dir}/origin,dst=/run/pandora,readonly",
        "--mount", "type=bind,src=/home/u/.ssh/known_hosts,dst=/home/agent/.ssh/known_hosts,readonly",
        "--mount", f"type=volume,src=pandora-{p.key}-agy-config,dst=/home/agent/.gemini",
        "-e", "AGY_NO_UPDATE=true", "-e", "SHARED=agent",
        "-e", "SHARED=config",  # later wins: the config overrides the agent
        "-e", "COLORTERM",  # the host's, without its value in the hash
        "--env-file", "/home/u/a.env",
        "img", "sleep", "infinity",
    ]  # fmt: skip


def test_agent_create_argv_with_nested_containers():
    """Rootless Podman's set: no no-new-privileges (newuidmap's file caps), SETUID and
    SETGID, the nested seccomp profile, /proc unmasked for its mounts, a tun device."""
    cfg = Config(nested_containers=True)
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [], cfg)
    profile = containers.nested_profile()
    i = argv.index("--cap-drop")
    assert argv[i : argv.index("--init")] == [
        "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID",
        "--security-opt", f"seccomp={profile}",
        "--security-opt", "systempaths=unconfined",
        "--device", "/dev/net/tun",
    ]  # fmt: skip
    assert profile.is_file()
    # Podman's storage: its overlay can't stack on the container's overlayfs root
    assert (
        f"type=volume,src=pandora-{project().key}-containers,"
        "dst=/home/agent/.local/share/containers"
    ) in argv
    assert not any("-containers," in a for a in containers.agent_create_argv(
        project(), "img", "sha256:1", [], Config()))


def test_config_hash_covers_the_nested_profile_content(tmp_path, monkeypatch):
    profile = tmp_path / "nested.json"
    monkeypatch.setattr(containers, "nested_profile", lambda: profile)

    def hash_with(text: str) -> str:
        profile.write_text(text)
        cfg = Config(nested_containers=True)
        return hash_of(containers.agent_create_argv(project(), "img", "sha256:1", [], cfg))

    assert hash_with("{}") == hash_with("{}")
    assert hash_with("{}") != hash_with('{"x": 1}')


def test_agent_create_argv_mounts_installed_agents_mounts_after_the_config_ones():
    cfg = Config(
        mounts=("type=volume,src=top,dst=/top",),
        agents_settings={
            "agy": AgentSettings(mounts=("type=volume,src=a,dst=/a",)),
            "other": AgentSettings(mounts=("type=volume,src=o,dst=/o",)),
        },
    )
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [AGENT], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert mounts[3:5] == ["type=volume,src=top,dst=/top", "type=volume,src=a,dst=/a"]
    assert "type=volume,src=o,dst=/o" not in mounts


def test_agent_create_argv_without_agents_mounts_no_agent_volume():
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [], Config())
    assert not any("-agy-" in a for a in argv)


def test_agent_create_argv_shared_auth_files():
    codex = Agent(
        name="codex", command="codex", skip_permissions=(), env={},
        volumes={"config": "/home/agent/.codex"}, allowlist=(),
        auth=AuthSpec(files=("/home/agent/.codex/auth.json",)),
    )  # fmt: skip
    p = project()
    argv_proj = containers.agent_create_argv(p, "img", "sha256:1", [codex], Config())
    mounts_proj = [argv_proj[i + 1] for i, a in enumerate(argv_proj) if a == "--mount"]
    assert f"type=volume,src=pandora-{p.key}-codex-config,dst=/home/agent/.codex" in mounts_proj
    assert not any("pandora-auth-codex" in m for m in mounts_proj)

    cfg = Config(agents_settings={"codex": AgentSettings(auth="shared")})
    argv_shared = containers.agent_create_argv(p, "img", "sha256:1", [codex], cfg)
    mounts_shared = [
        argv_shared[i + 1] for i, a in enumerate(argv_shared) if a == "--mount"
    ]
    assert f"type=volume,src=pandora-{p.key}-codex-config,dst=/home/agent/.codex" in mounts_shared
    assert (
        "type=volume,src=pandora-auth-codex,dst=/home/agent/.pandora-auth/codex"
        in mounts_shared
    )
    assert hash_of(argv_proj) != hash_of(argv_shared)


def test_agent_create_argv_shared_auth_volume_swap():
    agy = Agent(
        name="agy", command="agy", skip_permissions=(), env={},
        volumes={"config": "/home/agent/.gemini", "auth": "/home/agent/.config/antigravity"},
        allowlist=(), auth=AuthSpec(volume="auth"),
    )  # fmt: skip
    p = project()
    argv_proj = containers.agent_create_argv(p, "img", "sha256:1", [agy], Config())
    mounts_proj = [argv_proj[i + 1] for i, a in enumerate(argv_proj) if a == "--mount"]
    assert f"type=volume,src=pandora-{p.key}-agy-auth,dst=/home/agent/.config/antigravity" in mounts_proj

    cfg = Config(agents_settings={"agy": AgentSettings(auth="shared")})
    argv_shared = containers.agent_create_argv(p, "img", "sha256:1", [agy], cfg)
    mounts_shared = [
        argv_shared[i + 1] for i, a in enumerate(argv_shared) if a == "--mount"
    ]
    assert f"type=volume,src=pandora-{p.key}-agy-config,dst=/home/agent/.gemini" in mounts_shared
    assert "type=volume,src=pandora-auth-agy,dst=/home/agent/.config/antigravity" in mounts_shared
    assert not any(f"pandora-{p.key}-agy-auth" in m for m in mounts_shared)
    assert hash_of(argv_proj) != hash_of(argv_shared)


def test_agent_create_argv_shared_auth_pi():
    from pandora import agents

    pi = agents.load("pi")
    p = project()
    argv_proj = containers.agent_create_argv(p, "img", "sha256:1", [pi], Config())
    cfg = Config(agents_settings={"pi": AgentSettings(auth="shared")})
    argv_shared = containers.agent_create_argv(p, "img", "sha256:1", [pi], cfg)
    mounts_shared = [
        argv_shared[i + 1] for i, a in enumerate(argv_shared) if a == "--mount"
    ]
    assert f"type=volume,src=pandora-{p.key}-pi-config,dst=/home/agent/.pi/agent" in mounts_shared
    assert "type=volume,src=pandora-auth-pi,dst=/home/agent/.pandora-auth/pi" in mounts_shared
    assert hash_of(argv_proj) != hash_of(argv_shared)


def test_mount_quotes_a_path_with_a_comma():
    # --mount takes CSV fields: an unquoted comma would start a new field
    key = project_key(Path("/a,b"))
    p = Project(
        main_worktree=Path("/a,b"), here=Path("/a,b"), key=key, state_dir=Path("/s,t")
    )
    argv = containers.agent_create_argv(p, "img", "sha256:1", [], Config())
    assert 'type=bind,"src=/s,t/gitconfig",dst=/home/agent/.gitconfig,readonly' in argv


def test_config_hash_covers_the_arguments_and_the_image_id():
    def hash_with(image_id: str = "sha256:1", config: Config = CONFIG) -> str:
        return hash_of(
            containers.agent_create_argv(project(), "img", image_id, [AGENT], config)
        )

    assert hash_with() == hash_with()
    assert hash_with("sha256:2") != hash_with()
    assert hash_with(config=Config(env=("SHARED=other",))) != hash_with()


def test_config_hash_covers_the_private_inputs_but_not_the_argv():
    def create(private: list[str]) -> list[str]:
        return containers.agent_create_argv(
            project(), "img", "sha256:1", [AGENT], CONFIG, private
        )

    assert hash_of(create(["x"])) != hash_of(create(["y"]))
    assert without_hash(create(["x"])) == without_hash(create(["y"]))


def test_private_inputs_hash_env_files_and_take_bare_keys_host_values(tmp_path):
    env_file = tmp_path / "a.env"
    env_file.write_text("SECRET=1\n")
    digest = hashlib.sha256(b"SECRET=1\n").hexdigest()
    cfg = Config(env=("SET=v", "HOST", "UNSET"), env_file=(env_file,))
    inputs = containers.private_inputs(cfg, {"HOST": "h", "SET": "host"})
    assert inputs == [
        f"{env_file} sha256:{digest}",
        "HOST=h",
        "UNSET",  # docker leaves it unset
    ]


def test_private_inputs_refuse_a_missing_env_file(tmp_path):
    cfg = Config(env_file=(tmp_path / "none.env",))
    with pytest.raises(Error, match="none.env"):
        containers.private_inputs(cfg, {})


def test_config_hash_is_sha256_of_the_argv_without_it_and_the_image_id():
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [AGENT], CONFIG)
    assert hash_of(argv) == docker.config_hash(without_hash(argv), "sha256:1")


def test_agent_exec_argv():
    p = project()
    argv = containers.agent_exec_argv(
        p, AGENT, ["-p", "hi"], AgentSettings(skip_permissions=False), tty=True
    )
    assert argv == [
        "docker", "exec", "-i", "-t", "-u", "agent", "-w", workspace(p), p.container,
        "agy", "-p", "hi",
    ]  # fmt: skip


def test_agent_exec_argv_adds_the_skip_args_when_set_and_no_tty_without_one():
    p = project()
    argv = containers.agent_exec_argv(
        p, AGENT, ["x"], AgentSettings(skip_permissions=True), tty=False
    )
    assert argv == [
        "docker", "exec", "-i", "-u", "agent", "-w", workspace(p), p.container,
        "agy", "--yolo", "--no-ask", "x",
    ]  # fmt: skip


def test_agent_exec_argv_puts_config_args_before_the_run_args():
    p = project()
    settings = AgentSettings(skip_permissions=True, args=("--settings", "/s.json"))
    argv = containers.agent_exec_argv(p, AGENT, ["x"], settings, tty=False)
    assert argv[-5:] == ["--yolo", "--no-ask", "--settings", "/s.json", "x"]


# an agent whose skip flag belongs to the bare command or to one subcommand (opencode)
SUB_AGENT = Agent(
    name="oc", command="oc", skip_permissions=("--auto",), env={}, volumes={},
    allowlist=(), skip_permissions_after={"run": ("--auto",)},
)  # fmt: skip


@pytest.mark.parametrize(
    ("args", "tail"),
    [
        ([], ["oc", "--auto"]),
        (["-c"], ["oc", "--auto", "-c"]),
        (["run", "hi"], ["oc", "run", "--auto", "hi"]),
        (["auth", "login"], ["oc", "auth", "login"]),  # a subcommand without the flag
    ],
)
def test_agent_exec_argv_places_the_skip_args_by_subcommand(args, tail):
    p = project()
    settings = AgentSettings(skip_permissions=True)
    argv = containers.agent_exec_argv(p, SUB_AGENT, args, settings, tty=False)
    assert argv[argv.index(p.container) + 1 :] == tail


def test_agent_exec_argv_keeps_config_args_before_the_subcommand():
    p = project()
    settings = AgentSettings(skip_permissions=True, args=("--log-level", "warn"))
    argv = containers.agent_exec_argv(p, SUB_AGENT, ["run", "hi"], settings, tty=False)
    assert argv[-6:] == ["oc", "--log-level", "warn", "run", "--auto", "hi"]


def test_agent_exec_argv_drops_the_skip_args_for_a_listed_flag():
    p = project()
    agent = replace(AGENT, skip_permissions_unless=("-p", "--prompt"))
    settings = AgentSettings(skip_permissions=True, args=("--prompt=hi",))
    argv = containers.agent_exec_argv(p, agent, ["-c"], settings, tty=False)
    assert argv[argv.index(p.container) + 1 :] == ["agy", "--prompt=hi", "-c"]


def test_agent_exec_argv_puts_exec_options_after_pandoras():
    p = project()
    argv = containers.agent_exec_argv(
        p, AGENT, ["x"], AgentSettings(skip_permissions=False), tty=False,
        options=["-e", "A=1", "-w", "/tmp"],
    )  # fmt: skip
    assert argv == [
        "docker", "exec", "-i", "-u", "agent", "-w", workspace(p),
        "-e", "A=1", "-w", "/tmp", p.container, "agy", "x",
    ]  # fmt: skip


# The planner: what `up` does, from the containers' states and the recreate decisions

MISSING, STOPPED, RUNNING = (
    containers.Found(s) for s in ("missing", "stopped", "running")
)


def plan(fw, agent, recreate_fw=False, recreate_agent=False):
    """containers.plan with no recreate unless asked."""
    return containers.plan(fw, agent, recreate_fw, recreate_agent)


def test_plan_creates_both_when_missing():
    assert plan(MISSING, MISSING) == [("create", "firewall"), ("create", "agent")]


def test_plan_leaves_both_running():
    assert plan(RUNNING, RUNNING) == []


def test_plan_starts_the_stopped_firewall_first():
    assert plan(STOPPED, STOPPED) == [("start", "firewall"), ("start", "agent")]


def test_plan_restarts_an_agent_whose_firewall_was_stopped():
    # a joined container keeps only lo once its firewall stops; starting the firewall again
    # does not reconnect it
    assert plan(STOPPED, RUNNING) == [("start", "firewall"), ("restart", "agent")]


def test_plan_recreates_the_agent_with_a_new_firewall():
    # docker joins the firewall's netns by ID: the old agent can never start again
    assert plan(RUNNING, RUNNING, recreate_fw=True) == [
        ("remove", "agent"), ("remove", "firewall"),
        ("create", "firewall"), ("create", "agent"),
    ]  # fmt: skip
    assert plan(MISSING, STOPPED) == [
        ("remove", "agent"), ("create", "firewall"), ("create", "agent"),
    ]  # fmt: skip


def test_plan_recreates_only_the_agent():
    assert plan(RUNNING, RUNNING, recreate_agent=True) == [
        ("remove", "agent"), ("create", "agent"),
    ]  # fmt: skip


def test_plan_restarts_an_agent_detached_from_a_restarted_firewall():
    detached = containers.Found("running", detached=True)
    assert plan(RUNNING, detached) == [("restart", "agent")]


# What changed: the record of what a container was created from


def test_split_hash():
    argv = containers.agent_create_argv(project(), "img", "sha256:1", [AGENT], CONFIG)
    assert containers.split_hash(argv) == (without_hash(argv), hash_of(argv))


def test_record_round_trip(tmp_path):
    path = tmp_path / "state" / "agent.json"
    containers.save_record(path, ["docker", "create"], ["sha256:1"])
    assert containers.load_record(path) == {
        "argv": ["docker", "create"],
        "inputs": ["sha256:1"],
    }
    assert containers.load_record(tmp_path / "none.json") is None


def test_describe_change():
    saved = {
        "argv": ["create", "-e", "A=1", "img"],
        "inputs": ["sha256:1", "github.com"],
    }
    lines = containers.describe_change(
        saved, ["create", "-e", "A=2", "img"], ["sha256:2", "github.com", "pypi.org"]
    )
    assert lines == ["image rebuilt", "- A=***", "+ A=***", "+ allowlist pypi.org"]


def test_describe_change_hides_env_values():
    """env = ["KEY=VAL"] may hold a secret: the change lines name the key only."""
    saved = {"argv": ["create", "-e", "TOKEN=old", "-e", "A", "img"], "inputs": ["sha256:1"]}
    argv = ["create", "-e", "TOKEN=new", "-e", "A", "img"]
    lines = containers.describe_change(saved, argv, ["sha256:1"])
    assert lines == ["- TOKEN=***", "+ TOKEN=***"]


def test_describe_change_names_carve_outs_as_denied():
    saved = {"argv": ["img"], "inputs": ["sha256:1", "github.com"]}
    inputs = ["sha256:1", "github.com", "!docs.github.com"]
    lines = containers.describe_change(saved, ["img"], inputs)
    assert lines == ["+ denylist docs.github.com"]


def test_describe_change_names_private_dns_entries():
    saved = {"argv": ["img"], "inputs": ["sha256:1", "github.com"]}
    inputs = ["sha256:1", "github.com", "~corp.example.com"]
    lines = containers.describe_change(saved, ["img"], inputs)
    assert lines == ["+ private_dns corp.example.com"]


def test_describe_change_of_private_inputs_only():
    saved = {"argv": ["create", "img"], "inputs": ["sha256:1"]}
    lines = containers.describe_change(saved, ["create", "img"], ["sha256:1"])
    assert lines == ["an env file or a host env value changed"]


def test_describe_change_without_a_record():
    assert containers.describe_change(None, ["x"], ["sha256:1"]) == [
        "config changed (no record of the previous one)"
    ]


def test_link_argv_runs_bash():
    assert containers.link_argv([("/t", "/l")])[:2] == ["bash", "-c"]


def test_listed_counts_container_states_as_compose():
    states = [("/r/b", "", "", "running"), ("/r/a", "", "", "running"),
              ("/r/a", "", "", "exited"), ("/r/b", "", "", "running")]  # fmt: skip
    assert containers.listed(states, []) == [
        containers.Listed("a", "exited(1), running(1)", "/r/a"),
        containers.Listed("b", "running(2)", "/r/b"),
    ]


def test_listed_shows_volumes_only_without_containers():
    states = [("/r/a", "", "", "running"), ("/r/a", "", "", "running")]
    volumes = [("/r/a", ""), ("/s/a", ""), ("/s/a", "")]
    assert containers.listed(states, volumes) == [
        containers.Listed("a", "running(2)", "/r/a"),
        containers.Listed("a", "volumes(2)", "/s/a"),
    ]


def test_listed_names_a_worktree_any_container_runs_with():
    states = [("/r/a", "", "", "running"), ("/r/a", "", "/wt", "running")]
    assert containers.listed(states, []) == [
        containers.Listed("a", "running(2)", "/r/a", "/wt"),
    ]


def test_listed_separates_named_instances():
    states = [
        ("/r/a", "", "", "running"),
        ("/r/a", "codex", "/wt", "running"),
        ("/r/a", "codex", "/wt", "exited"),
    ]
    volumes = [("/r/a", ""), ("/r/a", "review"), ("/r/a", "review")]
    assert containers.listed(states, volumes) == [
        containers.Listed("a", "running(1)", "/r/a"),
        containers.Listed("a", "exited(1), running(1)", "/r/a", "/wt", "codex"),
        containers.Listed("a", "volumes(2)", "/r/a", instance="review"),
    ]


@pytest.mark.parametrize("all_", [False, True])
def test_list_projects_queries_docker(monkeypatch, all_):
    argvs: list[list[str]] = []
    out = {
        "ps": "/r/a\t\t\trunning\n/r/b\tcodex\t/wt\texited\n",
        "volume": "/r/c\t\n/r/c\treview\n",
    }

    def run(argv):
        argvs.append(argv)
        return out[argv[1]]

    monkeypatch.setattr(docker, "run", run)
    rows = containers.list_projects(all=all_)
    label = "label=pandora.project"
    owner = '{{.Label "pandora.project"}}'
    inst = '{{.Label "pandora.instance"}}'
    worktree = '{{.Label "pandora.worktree"}}'
    assert argvs[0] == ["docker", "ps", *(["-a"] if all_ else []), "--filter", label,
                        "--format", f"{owner}\t{inst}\t{worktree}\t{{{{.State}}}}"]  # fmt: skip
    assert [(r.worktree, r.instance) for r in rows][:2] == [("", None), ("/wt", "codex")]
    if not all_:
        assert len(argvs) == 1
        return
    assert argvs[1] == [
        "docker", "volume", "ls", "--filter", label, "--format", f"{owner}\t{inst}"
    ]
    assert [(r.directory, r.instance) for r in rows] == [
        ("/r/a", None), ("/r/b", "codex"), ("/r/c", None), ("/r/c", "review"),
    ]


def test_create_argvs_label_the_worktree_only_with_w():
    p = project()
    wt = Project(main_worktree=p.main_worktree, here=Path("/wt"), key=p.key,
                 state_dir=p.state_dir, worktree=True)  # fmt: skip
    label = f"{docker.WORKTREE_LABEL}=/wt"
    agent = containers.agent_create_argv(wt, "img", "sha256:1", [], Config())
    fw = firewall.create_argv(wt, "fw", "sha256:1", [], check_hostnames=True)
    assert label in agent and label in fw
    plain = containers.agent_create_argv(p, "img", "sha256:1", [], Config())
    assert not any(a.startswith(docker.WORKTREE_LABEL) for a in plain)
    assert not any(a.startswith(docker.INSTANCE_LABEL) for a in plain)
    assert hash_of(plain) != hash_of(agent)

    inst = Project(main_worktree=p.main_worktree, here=p.here, key="k-codex",
                   state_dir=p.state_dir, instance="codex")  # fmt: skip
    inst_agent = containers.agent_create_argv(inst, "img", "sha256:1", [], Config())
    assert f"{docker.INSTANCE_LABEL}=codex" in inst_agent


# the nested_containers seccomp profile

# What the profile's last rule allows on top of Docker's default profile.
NESTED_SYSCALLS = {
    "unshare", "clone", "setns", "mount", "umount", "umount2", "pivot_root", "chroot",
    "mount_setattr", "move_mount", "open_tree", "fsopen", "fsconfig", "fsmount", "fspick",
    "sethostname", "setdomainname",
}  # fmt: skip


def _profile() -> dict:
    """The shipped nested_containers seccomp profile."""
    path = Path(__file__).parents[1] / "src/pandora/data/seccomp/nested.json"
    return json.loads(path.read_text())


def _unconditional_allows() -> set[str]:
    """The syscalls the shipped profile allows whatever the container's caps or args."""
    profile = _profile()
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    return {
        n
        for r in profile["syscalls"]
        if r["action"] == "SCMP_ACT_ALLOW" and not r.get("includes") and not r.get("args")
        for n in r["names"]
    }


def test_nested_profile_adds_the_nested_rule():
    rule = _profile()["syscalls"][-1]
    assert rule == {"names": rule["names"], "action": "SCMP_ACT_ALLOW"}
    assert sorted(rule["names"]) == sorted(NESTED_SYSCALLS)


@pytest.mark.parametrize(
    "name",
    ["io_uring_setup", "io_uring_enter", "io_uring_register", "keyctl", "add_key",
     "request_key", "bpf", "perf_event_open", "clone3"],
)  # fmt: skip
def test_nested_profile_keeps_blocking(name):
    assert name not in _unconditional_allows()


@pytest.mark.parametrize(
    "mount",
    [
        "type=volume,src=my-gemini,dst=/home/agent/.gemini",
        "type=bind,src=/host/gemini,destination=/home/agent/.gemini/",
        "type=tmpfs,target=//home/agent/./.gemini/",
    ],
)
def test_agent_create_argv_mount_override_skips_default_agent_volume(mount):
    p = project()
    base = containers.agent_create_argv(p, "img", "sha256:1", [AGENT], Config())
    cfg = Config(mounts=(mount,))
    argv = containers.agent_create_argv(p, "img", "sha256:1", [AGENT], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert mount in mounts
    assert not any(f"pandora-{p.key}-agy-config" in m for m in mounts)
    assert hash_of(argv) != hash_of(base)


def test_agent_create_argv_mount_override_named_instance():
    p = Project(
        main_worktree=Path("/home/u/code/proj"),
        here=Path("/home/u/code/proj"),
        key=project_key(Path("/home/u/code/proj"), "review"),
        state_dir=Path("/s/review"),
        instance="review",
    )
    cfg = Config(mounts=("type=volume,src=shared-gemini,dst=/home/agent/.gemini",))
    argv = containers.agent_create_argv(p, "img", "sha256:1", [AGENT], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert "type=volume,src=shared-gemini,dst=/home/agent/.gemini" in mounts
    assert not any(f"pandora-{p.key}-agy-config" in m for m in mounts)


def test_agent_create_argv_mount_override_skips_auth_volume_swap():
    agy = Agent(
        name="agy", command="agy", skip_permissions=(), env={},
        volumes={"config": "/home/agent/.gemini", "auth": "/home/agent/.config/antigravity"},
        allowlist=(), auth=AuthSpec(volume="auth"),
    )  # fmt: skip
    p = project()
    cfg = Config(
        mounts=("type=volume,src=my-agy-auth,dst=/home/agent/.config/antigravity/",),
        agents_settings={"agy": AgentSettings(auth="shared")},
    )
    argv = containers.agent_create_argv(p, "img", "sha256:1", [agy], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert "type=volume,src=my-agy-auth,dst=/home/agent/.config/antigravity/" in mounts
    assert not any("pandora-auth-agy" in m for m in mounts)
    assert not any(f"pandora-{p.key}-agy-auth" in m for m in mounts)
    assert f"type=volume,src=pandora-{p.key}-agy-config,dst=/home/agent/.gemini" in mounts


def test_agent_create_argv_mount_override_keeps_file_auth_mount():
    codex = Agent(
        name="codex", command="codex", skip_permissions=(), env={},
        volumes={"config": "/home/agent/.codex"}, allowlist=(),
        auth=AuthSpec(files=("/home/agent/.codex/auth.json",)),
    )  # fmt: skip
    p = project()
    cfg = Config(
        mounts=("type=volume,src=my-codex,dst=/home/agent/.codex",),
        agents_settings={"codex": AgentSettings(auth="shared")},
    )
    argv = containers.agent_create_argv(p, "img", "sha256:1", [codex], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert "type=volume,src=my-codex,dst=/home/agent/.codex" in mounts
    assert not any(f"pandora-{p.key}-codex-config" in m for m in mounts)
    assert "type=volume,src=pandora-auth-codex,dst=/home/agent/.pandora-auth/codex" in mounts


def test_agent_create_argv_mount_override_does_not_suppress_infra_or_tilde():
    codex = Agent(
        name="codex", command="codex", skip_permissions=(), env={},
        volumes={"config": "/home/agent/.codex"}, allowlist=(),
        auth=AuthSpec(files=("/home/agent/.codex/auth.json",)),
    )  # fmt: skip
    p = project()
    cfg = Config(
        nested_containers=True,
        mounts=(
            "type=volume,src=x1,dst=/workspaces",
            "type=volume,src=x2,dst=/home/agent/.gitconfig",
            "type=volume,src=x3,dst=/run/pandora",
            "type=volume,src=x4,dst=/home/agent/.local/share/containers",
            "type=volume,src=x5,dst=/home/agent/.pandora-auth/codex",
            "type=volume,src=x6,dst=~/.codex",
        ),
        agents_settings={"codex": AgentSettings(auth="shared")},
    )
    argv = containers.agent_create_argv(p, "img", "sha256:1", [codex], cfg)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert f"type=volume,src={p.volume},dst=/workspaces" in mounts
    assert f"type=bind,src={p.state_dir / 'gitconfig'},dst=/home/agent/.gitconfig,readonly" in mounts
    assert any(m.endswith(",dst=/run/pandora,readonly") for m in mounts)
    assert f"type=volume,src=pandora-{p.key}-containers,dst=/home/agent/.local/share/containers" in mounts
    assert "type=volume,src=pandora-auth-codex,dst=/home/agent/.pandora-auth/codex" in mounts
    assert f"type=volume,src=pandora-{p.key}-codex-config,dst=/home/agent/.codex" in mounts
