"""`up` (create, start or recreate the firewall and agent, then seed the clone), `down`,
`start`, `stop`, and what the agent command does before it runs the agent.

Every collaborator is faked; the fake records what up does, in order.
"""

import dataclasses
import subprocess
from pathlib import Path

import pytest

from pandora import Error, clone, config, containers, docker, firewall, images
from pandora.agents import Agent, AuthSpec
from pandora.config import AgentSettings, Config
from pandora.project import Project, Repo, project_key
from pandora.clone import workspace

AGENT = Agent(
    name="agy", command="agy", skip_permissions=("--yolo",), env={},
    volumes={"config": "/home/agent/.gemini"}, allowlist=("agy.example.com",),
)  # fmt: skip
CONFIG = Config(allowlist=("github.com",))
RUN_IMAGE, RUN_ID, FW_ID = "run-img", "sha256:run", "sha256:fw"


def project(tmp_path) -> Project:
    """A project at a fixed host path, its state dir in tmp_path (not created)."""
    path = Path("/home/u/code/proj")
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=tmp_path / key)


def with_w(p: Project, here: Path) -> Project:
    """p as `pandora -W` in the linked worktree here."""
    return dataclasses.replace(p, here=here, worktree=True)


def fw_argv(p: Project, cfg: Config = CONFIG) -> list[str]:
    """The firewall create argv up should run for `cfg`, with AGENT installed."""
    allowlist = firewall.compose(cfg.allowlist, [AGENT])
    check = cfg.check_hostnames is not False
    return firewall.create_argv(
        p, images.FIREWALL_TAG, FW_ID, allowlist, check_hostnames=check
    )


def agent_argv(p: Project, cfg: Config = CONFIG) -> list[str]:
    """The agent container create argv up should run for `cfg`, with AGENT installed."""
    return containers.agent_create_argv(p, RUN_IMAGE, RUN_ID, [AGENT], cfg)


class Fake:
    """The docker world up sees: containers by name, volumes, whether the clone exists."""

    def __init__(self, monkeypatch, p: Project):
        self.p = p
        self.events: list[str] = []
        self.containers: dict[str, dict] = {}
        self.volumes: dict[str, str | dict[str, str]] = {}  # name -> owner or labels
        self.git = True  # the clone has <ws>/.git
        self.fail_on = ""  # an event that raises Error
        self.installed = "agy\n"  # the agent container's /etc/pandora/agents
        self.unlinked = ""
        self.allowlist = ["agy.example.com", "github.com"]  # the firewall should get
        self.check_hostnames: bool | None = None  # what the firewall got
        self.hook_exits: dict[str, int] = {}  # post_start line -> its exit code
        for name in ("run", "remove", "inspect_container", "inspect_volume", "exec_in",
                     "exec_shown"):
            monkeypatch.setattr(docker, name, getattr(self, name))
        monkeypatch.setattr(
            docker, "image_id", lambda i: RUN_ID if i == RUN_IMAGE else FW_ID
        )
        monkeypatch.setattr(config, "write_gitconfig", lambda *a: self.log("gitconfig"))
        self.gets: list[tuple[str, bool]] = []  # (image, build) ensured

        def ensure_base(p, *, build, dockerfile=None):
            self.gets.append(("base", build))
            self.log("ensure_base")

        def ensure_firewall(*, build):
            self.gets.append(("firewall", build))
            return images.FIREWALL_TAG

        monkeypatch.setattr(images, "ensure_base", ensure_base)
        monkeypatch.setattr(images, "build_project", lambda p, dockerfile=None: RUN_IMAGE)
        monkeypatch.setattr(images, "ensure_firewall", ensure_firewall)
        monkeypatch.setattr(images, "installed_agents", lambda i: (AGENT,))
        monkeypatch.setattr(firewall, "start", self.firewall_start)
        monkeypatch.setattr(
            firewall, "save_log", lambda p: self.log("save firewall log")
        )
        self.log_opts: list[str] = []  # what the firewall got
        monkeypatch.setattr(
            firewall, "start_checked", lambda p: self.log("firewall start")
        )
        self.applied: dict | None = None  # the firewall's record of its last reload
        monkeypatch.setattr(firewall, "applied", lambda c: self.applied)
        monkeypatch.setattr(firewall, "reload", self.firewall_reload)
        monkeypatch.setattr(docker, "inspect_image", lambda i: {})
        monkeypatch.setattr(clone, "add_remote", lambda p, r: self.log("add_remote"))
        monkeypatch.setattr(clone, "ensure_outbox", lambda p, d: self.log("outbox"))
        monkeypatch.setattr(clone, "seed", lambda p, r: self.log("seed"))

    def log(self, event: str) -> None:
        self.events.append(event)
        if self.fail_on and event.startswith(self.fail_on):
            raise Error(f"failed: {event}")

    def has(self, name, *, running=True, changed=False, started="2026-12-09T10:00:00Z",
            owner=None, worktree=None):  # fmt: skip
        """worktree: the container was created with -W there."""
        p = self.p if worktree is None else with_w(self.p, worktree)
        argv = fw_argv(p) if name == p.firewall else agent_argv(p)
        labels = {
            docker.PROJECT_LABEL: owner or str(p.main_worktree),
            docker.CONFIG_HASH_LABEL:
                "old" if changed else containers.split_hash(argv)[1],
        }  # fmt: skip
        if worktree is not None:
            labels[docker.WORKTREE_LABEL] = str(worktree)
        self.containers[name] = {
            "State": {"Running": running, "StartedAt": started},
            "Config": {"Labels": labels},
        }

    def firewall_start(
        self, p, allowlist, image, image_id, *, check_hostnames, log_opts
    ):
        self.log("firewall create")
        self.log_opts = log_opts
        assert list(allowlist) == self.allowlist
        self.check_hostnames = check_hostnames
        self.has(p.firewall)

    def firewall_reload(self, p, allowlist, image_id, *, check_hostnames, config_hash):
        self.log("firewall reload")
        assert list(allowlist) == self.allowlist and image_id == FW_ID
        self.check_hostnames = check_hostnames
        self.applied = {"config_hash": config_hash, "check_hostnames": check_hostnames}

    def run(self, argv):
        self.log(" ".join(argv[:3]) if argv[1] == "create" else " ".join(argv))
        if argv[1:3] == ["volume", "ls"]:
            fmt = argv[argv.index("--format") + 1] if "--format" in argv else ""
            rows = self.volumes.items()
            if "--filter" in argv:
                key, _, val = (
                    argv[argv.index("--filter") + 1]
                    .removeprefix("label=")
                    .partition("=")
                )
                rows = [
                    (v, owner)
                    for v, owner in rows
                    if (
                        owner
                        if isinstance(owner, dict)
                        else {docker.PROJECT_LABEL: owner}
                    ).get(key)
                    == val
                ]
            if docker.INSTANCE_LABEL in fmt:
                return "".join(
                    f"{v}\t{(owner.get(docker.INSTANCE_LABEL, '') if isinstance(owner, dict) else '')}\n"
                    for v, owner in rows
                )
            return "".join(f"{v}\n" for v, _ in rows)
        if argv[1] == "create":
            self.has(argv[3], running=False)
        return ""

    def remove(self, name):
        self.log(f"remove {name}")
        self.containers.pop(name, None)

    def inspect_container(self, name):
        return self.containers.get(name)

    def inspect_volume(self, name):
        owner = self.volumes.get(name)
        if owner is None:
            return None
        labels = owner if isinstance(owner, dict) else {docker.PROJECT_LABEL: owner}
        return {"Labels": labels}

    def exec_in(self, container, argv, *, user="agent", stdin=None, what=None):
        if argv[0] == "test":
            if not self.git:
                raise Error("no .git")
            return ""
        self.log("exec " + " ".join(argv))
        if argv[0] == "cat":
            return self.installed
        if argv[:3] == ["bash", "-c", containers.UNLINK_AUTH_SCRIPT]:
            return self.unlinked
        return ""

    def exec_shown(self, container, argv, *, workdir):
        assert container == self.p.container and argv[:2] == ["bash", "-c"]
        self.log(f"hook in {workdir}: {argv[2]}")
        return self.hook_exits.get(argv[2], 0)


def up(p, *, recreate=False, answer=True, cfg=CONFIG):
    """containers.up, answering every question with `answer`: (questions asked, said)."""
    asked: list[str] = []
    said: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    containers.up(p, cfg, recreate=recreate, ask=ask, say=said.append)
    return asked, said


@pytest.fixture
def p(tmp_path):
    """The project under test."""
    return project(tmp_path)


@pytest.fixture
def fake(monkeypatch, p):
    """The faked docker world for p; set its fields to shape it, read its events."""
    return Fake(monkeypatch, p)


def volume_create(p, name):
    """The event of creating volume `name` with p's project label."""
    return (
        f"docker volume create --label {docker.PROJECT_LABEL}={p.main_worktree} {name}"
    )


def test_up_creates_everything_then_seeds_a_new_clone(fake, p):
    fake.git = False
    asked, said = up(p)
    assert said[-1] == "seed /workspaces/proj from /home/u/code/proj"
    assert asked == []
    assert fake.events == [
        "gitconfig", "ensure_base",
        volume_create(p, p.volume),
        volume_create(p, containers.agent_volume(p, "agy", "config")),
        "firewall create",
        "docker create --name",
        f"docker start {p.container}",
        "add_remote", "outbox", "seed",
    ]  # fmt: skip
    assert containers.load_record(p.state_dir / "agent.json") == {
        "argv": containers.split_hash(agent_argv(p))[0], "inputs": [RUN_ID],
    }  # fmt: skip
    fw_record = containers.load_record(p.state_dir / "firewall.json")
    assert fw_record and fw_record["inputs"] == [FW_ID, "agy.example.com", "github.com"]


def test_up_refuses_nested_containers_without_the_podman_extension(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_extensions", lambda i: ())
    cfg = dataclasses.replace(CONFIG, nested_containers=True)
    with pytest.raises(Error, match="uncomment `RUN pandora-install podman`"):
        up(p, cfg=cfg)
    assert not fake.containers


def test_up_refuses_nested_containers_with_a_setuid_program(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_extensions", lambda i: ("podman",))
    monkeypatch.setattr(images, "privileged_files", lambda i: ("/usr/bin/sudo", "/bin/su"))
    cfg = dataclasses.replace(CONFIG, nested_containers=True)
    with pytest.raises(Error, match="root on the host.*: /usr/bin/sudo, /bin/su$"):
        up(p, cfg=cfg)
    assert not fake.containers


def test_up_takes_nested_containers_with_the_podman_extension(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_extensions", lambda i: ("podman",))
    monkeypatch.setattr(images, "privileged_files", lambda i: ())
    runs: list[list[str]] = []
    monkeypatch.setattr(docker, "run", lambda argv: runs.append(argv) or fake.run(argv))
    up(p, cfg=dataclasses.replace(CONFIG, nested_containers=True))
    agent = next(a for a in runs if a[1] == "create" and a[3] == p.container)
    assert "/dev/net/tun" in agent
    assert volume_create(p, f"pandora-{p.key}-containers") in fake.events


@pytest.mark.parametrize("setting, want", [(None, False), (False, False), (True, True)])
def test_up_builds_missing_pandora_images_only_under_images_build(fake, p, setting, want):
    up(p, cfg=Config(allowlist=("github.com",), images_build=setting))
    assert fake.gets == [("base", want), ("firewall", want)]


def test_up_makes_the_session_socket_dir(fake, p):
    up(p)
    # the agent's /run/pandora: a bind source must exist
    sockets = p.state_dir / "origin"
    assert sockets.is_dir()
    assert sockets.stat().st_mode & 0o777 == 0o700


def test_up_takes_the_denylist_out_of_the_firewall_allowlist(fake, p):
    fake.allowlist = ["github.com"]
    up(p, cfg=Config(allowlist=("github.com",), denylist=("agy.example.com",)))
    assert "firewall create" in fake.events


def test_up_gives_the_firewall_an_installed_agents_own_allowlist(fake, p):
    fake.allowlist = ["agy.example.com", "github.com", "mine.example"]
    agy = config.AgentSettings(allowlist=("mine.example",))
    other = config.AgentSettings(allowlist=("other.example",))
    up(p, cfg=dataclasses.replace(CONFIG, agents_settings={"agy": agy, "other": other}))
    assert "firewall create" in fake.events


@pytest.mark.parametrize("setting, want", [(None, True), (True, True), (False, False)])
def test_up_gives_the_firewall_the_hostname_check_on_unless_off(fake, p, setting, want):
    up(p, cfg=dataclasses.replace(CONFIG, check_hostnames=setting))
    assert fake.check_hostnames is want


def test_up_asks_before_recreating_a_firewall_whose_check_changed(fake, p):
    fake.has(p.firewall)  # created with the check on
    fake.has(p.container)
    old = containers.split_hash(fw_argv(p))[0]
    containers.save_record(p.state_dir / "firewall.json", old, [FW_ID, *fake.allowlist])
    asked, said = up(p, cfg=dataclasses.replace(CONFIG, check_hostnames=False))
    assert f"  + {firewall.CHECK_LABEL}=false" in said
    assert len(asked) == 1 and "firewall create" in fake.events


def test_up_leaves_running_unchanged_containers_and_an_existing_clone(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    fake.volumes = {p.volume: str(p.main_worktree)}
    fake.volumes[containers.agent_volume(p, "agy", "config")] = str(p.main_worktree)
    asked, _ = up(p)
    assert asked == []
    assert fake.events == ["gitconfig", "ensure_base", "add_remote", "outbox"]


def test_up_starts_stopped_containers_firewall_first(fake, p):
    fake.has(p.firewall, running=False)
    fake.has(p.container, running=False)
    up(p)
    assert fake.events[-4:] == [
        "firewall start", f"docker start {p.container}", "add_remote", "outbox",
    ]  # fmt: skip


def test_up_restarts_an_agent_detached_from_a_restarted_firewall(fake, p):
    fake.has(p.firewall, started="2026-12-09T11:00:00Z")
    fake.has(p.container, started="2026-12-09T10:00:00Z")
    up(p)
    assert f"docker restart {p.container}" in fake.events


def test_up_asks_before_recreating_a_changed_agent_and_shows_what_changed(fake, p):
    fake.has(p.firewall)
    fake.has(p.container, changed=True)
    old = dataclasses.replace(CONFIG, env=("A=1",))
    containers.save_record(
        p.state_dir / "agent.json",
        containers.split_hash(agent_argv(p, old))[0],
        [RUN_ID],
    )
    asked, said = up(p)
    assert "  - A=***" in said
    assert len(asked) == 1 and "ecreate" in asked[0]
    assert fake.events[-5:] == [
        f"remove {p.container}", "docker create --name", f"docker start {p.container}",
        "add_remote", "outbox",
    ]  # fmt: skip


def test_up_sees_a_changed_host_env_value(fake, p, monkeypatch):
    cfg = dataclasses.replace(CONFIG, env=("PANDORA_TEST_HOST",))
    argv = containers.agent_create_argv(
        p, RUN_IMAGE, RUN_ID, [AGENT], cfg, ["PANDORA_TEST_HOST=old"]
    )
    fake.has(p.firewall)
    fake.has(p.container)
    labels = fake.containers[p.container]["Config"]["Labels"]
    labels[docker.CONFIG_HASH_LABEL] = containers.split_hash(argv)[1]
    containers.save_record(
        p.state_dir / "agent.json", containers.split_hash(argv)[0], [RUN_ID]
    )
    monkeypatch.setenv("PANDORA_TEST_HOST", "old")
    assert up(p, cfg=cfg) == ([], [])
    monkeypatch.setenv("PANDORA_TEST_HOST", "new")
    asked, said = up(p, cfg=cfg, answer=False)
    assert len(asked) == 1
    assert "  an env file or a host env value changed" in said


def test_up_keeps_the_old_config_on_no(fake, p):
    fake.has(p.firewall, changed=True)
    fake.has(p.container)
    asked, said = up(p, answer=False)
    assert len(asked) == 1
    assert any("old config" in s for s in said)
    assert not any(e.startswith(("remove", "firewall")) for e in fake.events)


def test_up_sizes_the_firewalls_log_by_the_config(fake, p):
    up(p, cfg=Config(allowlist=("github.com",), log_max_size="1k", log_max_file=2))
    assert fake.log_opts == [
        "--log-driver", "local", "--log-opt", "max-size=1024", "--log-opt", "max-file=2",
    ]  # fmt: skip


def test_up_keeps_a_firewall_whose_log_size_changed(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    asked, _ = up(p, cfg=Config(allowlist=("github.com",), log_max_size="1k"))
    assert asked == []
    assert "firewall create" not in fake.events


def test_up_recreate_recreates_both_without_asking(fake, p):
    fake.has(p.firewall)
    fake.has(p.container, running=False)
    asked, _ = up(p, recreate=True)
    assert asked == []
    assert [e for e in fake.events if "firewall" in e or e.startswith("remove")] == [
        f"remove {p.container}", "save firewall log", f"remove {p.firewall}",
        "firewall create",
    ]  # fmt: skip


def test_up_recreate_stops_a_running_agent_without_asking(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    asked, _ = up(p, recreate=True)
    assert asked == []
    assert fake.events.count(f"remove {p.container}") == 1


def test_up_removes_what_it_created_on_failure_and_keeps_volumes(fake, p):
    fake.fail_on = f"docker start {p.container}"
    with pytest.raises(Error, match="failed"):
        up(p)
    assert fake.events[-3:] == [
        f"remove {p.container}", "save firewall log", f"remove {p.firewall}",
    ]  # fmt: skip
    assert not any("volume rm" in e for e in fake.events)


def test_up_seeds_every_repo_parents_first_after_recording_them(fake, p, monkeypatch):
    fake.git = False
    repos = tuple(
        Repo(Path(f"/h/{d}"), d, "r") for d in ("proj", "proj/a/b", "x", "proj/a")
    )
    monkeypatch.setattr(containers, "resolve_repos", lambda p, entries, dest: repos)
    monkeypatch.setattr(clone, "seed", lambda p, r: fake.log(f"seed {r.dest}"))
    up(p)
    assert fake.events[-12:] == [
        *["add_remote"] * 4, *["outbox"] * 4,
        "seed proj", "seed x", "seed proj/a", "seed proj/a/b",
    ]  # fmt: skip
    assert clone.load_repos(p) == repos


def test_up_refuses_a_bad_repos_entry_before_anything(fake, p, monkeypatch):
    def refuse(p, entries, dest):
        raise Error("repos: refused")

    monkeypatch.setattr(containers, "resolve_repos", refuse)
    with pytest.raises(Error, match="repos: refused"):
        up(p)
    assert fake.events == []


def test_up_refuses_a_clone_the_config_places_elsewhere_naming_repair(fake, p):
    clone.save_repos(p, (Repo(p.main_worktree, "old", "pandora"),))
    with pytest.raises(Error, match="/workspaces/old.*/workspaces/proj.*pandora repair"):
        up(p)
    assert fake.events == []


def test_up_removes_a_failed_seed_so_the_next_up_reseeds(fake, p):
    fake.git = False
    fake.fail_on = "seed"
    with pytest.raises(Error, match="failed: seed"):
        up(p)
    assert fake.events[-4:] == [
        f"exec rm -rf {workspace(p)}/.git", f"remove {p.container}", "save firewall log",
        f"remove {p.firewall}",
    ]  # fmt: skip


# symlinks: made by up, after the containers run and the clone is seeded

LINKS = Config(allowlist=("github.com",), symlinks=(("/mnt/a", "/home/agent/a"),))


def link_event() -> str:
    """The event of making LINKS' symlinks in the agent container."""
    return " ".join(["exec", *containers.link_argv(LINKS.symlinks)])


def test_up_makes_links_after_seeding_and_names_each(fake, p):
    fake.git = False
    _, said = up(p, cfg=LINKS)
    assert fake.events[-2:] == ["seed", link_event()]
    assert "link /home/agent/a -> /mnt/a" in said


def test_up_makes_links_when_nothing_changed(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    fake.volumes = {p.volume: str(p.main_worktree)}
    fake.volumes[containers.agent_volume(p, "agy", "config")] = str(p.main_worktree)
    up(p, cfg=LINKS)
    assert fake.events[-3:] == ["add_remote", "outbox", link_event()]


def test_up_makes_installed_agents_links_after_the_config_ones(fake, p):
    cfg = dataclasses.replace(
        LINKS,
        agents_settings={
            "agy": config.AgentSettings(symlinks=(("/mnt/g", "/home/agent/g"),)),
            "other": config.AgentSettings(symlinks=(("/mnt/o", "/home/agent/o"),)),
        },
    )
    up(p, cfg=cfg)
    symlinks = (("/mnt/a", "/home/agent/a"), ("/mnt/g", "/home/agent/g"))
    assert fake.events[-1] == " ".join(["exec", *containers.link_argv(symlinks)])


def test_up_keeps_the_containers_when_a_link_fails(fake, p):
    fake.fail_on = "exec bash"
    with pytest.raises(Error, match="failed"):
        up(p, cfg=LINKS)
    assert not any(e.startswith("remove") for e in fake.events)


def run_link_script(*args: str) -> subprocess.CompletedProcess:
    """Run the link script here with `args`; doesn't check its exit code."""
    return subprocess.run(
        ["bash", "-c", containers.LINK_SCRIPT, "bash", *args],
        check=False, capture_output=True, text=True,
    )  # fmt: skip


def test_up_runs_post_start_after_seeding_and_links_on_create(fake, p):
    cfg = dataclasses.replace(HOOKS, symlinks=(("/mnt/t", "/home/agent/t"),))
    fake.git = False
    _, said = up(p, cfg=cfg)
    seeded = fake.events.index("seed")
    linked = next(i for i, e in enumerate(fake.events) if e.startswith("exec bash"))
    assert seeded < linked < fake.events.index(f"hook in {workspace(p)}: uv sync")
    assert fake.events[-1] == f"hook in {workspace(p)}: make dev"
    assert said[-2:] == ["post_start: uv sync", "post_start: make dev"]


def test_up_runs_post_start_when_it_starts_a_stopped_agent(fake, p):
    fake.has(p.firewall)
    fake.has(p.container, running=False)
    up(p, cfg=HOOKS)
    assert len(hooks(fake)) == 2


def test_up_runs_no_post_start_on_a_running_agent(fake, p):
    fake.has(p.firewall, changed=True)  # a recreated firewall alone still recreates the agent
    fake.has(p.container)
    up(p, cfg=HOOKS, answer=False)
    assert hooks(fake) == []


def test_post_start_stops_at_a_failing_line_and_keeps_the_containers(fake, p):
    fake.hook_exits["uv sync"] = 3
    said = []
    with pytest.raises(Error, match=r"post_start failed \(exit 3\): uv sync"):
        containers.up(p, HOOKS, recreate=False, ask=lambda _: True, say=said.append)
    assert hooks(fake) == [f"hook in {workspace(p)}: uv sync"]
    assert not any(e.startswith("remove") for e in fake.events)
    assert said[-1] == 'post_start_failed exit=3 cmd="uv sync"'


def test_link_script_makes_parents_and_replaces_files_and_links(tmp_path):
    (tmp_path / "f").write_text("mine")
    (tmp_path / "d").mkdir()
    existing = tmp_path / "home" / "f"
    existing.parent.mkdir()
    existing.write_text("agent's own")
    old = tmp_path / "home" / "old"
    old.symlink_to(tmp_path / "d")
    new = tmp_path / "home" / "new" / "dir"
    r = run_link_script(
        str(tmp_path / "f"), str(existing),
        str(tmp_path / "f"), str(old),  # -n: replaces a link to a dir, not inside it
        str(tmp_path / "d"), str(new),
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert existing.readlink() == tmp_path / "f"
    assert old.readlink() == tmp_path / "f"
    assert new.readlink() == tmp_path / "d"


def test_link_script_refuses_a_real_dir(tmp_path):
    (tmp_path / "home").mkdir()
    r = run_link_script(str(tmp_path / "f"), str(tmp_path / "home"))
    assert r.returncode
    assert f"{tmp_path / 'home'} is a directory" in r.stderr


@pytest.mark.parametrize("which", ["firewall", "container"])
def test_up_refuses_a_container_of_another_project(fake, p, which):
    fake.has(getattr(p, which), owner="/elsewhere")
    with pytest.raises(Error, match="belongs to /elsewhere"):
        up(p)
    assert fake.events == ["gitconfig", "ensure_base"]


def test_up_refuses_a_volume_of_another_project(fake, p):
    fake.volumes = {p.volume: "/elsewhere"}
    with pytest.raises(Error, match=f"volume {p.volume} belongs to /elsewhere"):
        up(p)


def down(p, *, volumes=False, answer=True):
    """containers.down, answering every question with `answer`: the questions asked."""
    asked: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    containers.down(p, volumes=volumes, ask=ask, say=lambda s: None)
    return asked


def test_down_removes_the_agent_then_the_firewall_and_keeps_volumes(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    fake.volumes = {p.volume: str(p.main_worktree)}
    assert down(p) == []
    assert fake.events == [
        f"remove {p.container}", "save firewall log", f"remove {p.firewall}",
    ]  # fmt: skip


def test_down_without_containers_does_nothing(fake, p):
    assert down(p) == []
    assert fake.events == []


@pytest.mark.parametrize("which", ["firewall", "container"])
def test_down_refuses_a_container_of_another_project(fake, p, which):
    fake.has(getattr(p, which), owner="/elsewhere")
    with pytest.raises(Error, match="belongs to /elsewhere"):
        down(p)
    assert fake.events == []


def test_down_volumes_asks_then_removes_the_project_volumes(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    agent_volume = containers.agent_volume(p, "agy", "config")
    fake.volumes = {p.volume: str(p.main_worktree), agent_volume: str(p.main_worktree)}
    asked = down(p, volumes=True)
    assert len(asked) == 1 and p.volume in asked[0] and "unfetched" in asked[0]
    assert "clones (/workspaces/proj)" in asked[0]
    fmt = f'{{{{.Name}}}}\t{{{{.Label "{docker.INSTANCE_LABEL}"}}}}'
    assert fake.events == [
        f"docker volume ls --filter label={docker.PROJECT_LABEL}={p.main_worktree} --format {fmt}",
        f"remove {p.container}", "save firewall log", f"remove {p.firewall}",
        f"docker volume rm {p.volume} {agent_volume}",
    ]  # fmt: skip


def test_down_volumes_leaves_other_instances_volumes(fake, p):
    named = Project(p.main_worktree, p.here, project_key(p.main_worktree, "codex"),
                    p.state_dir.parent / "codex", instance="codex")  # fmt: skip
    fake.has(p.container)
    fake.volumes = {
        p.volume: str(p.main_worktree),
        named.volume: {
            docker.PROJECT_LABEL: str(p.main_worktree),
            docker.INSTANCE_LABEL: "codex",
        },
    }
    asked = down(p, volumes=True)
    assert len(asked) == 1 and p.volume in asked[0] and named.volume not in asked[0]
    assert f"docker volume rm {p.volume}" in fake.events


def test_down_volumes_removes_nothing_on_no(fake, p):
    fake.has(p.container)
    fake.volumes = {p.volume: str(p.main_worktree)}
    with pytest.raises(Error, match="nothing changed"):
        down(p, volumes=True, answer=False)
    assert not any(e.startswith(("remove", "docker volume rm")) for e in fake.events)


def test_down_volumes_without_volumes_asks_nothing(fake, p):
    fake.has(p.container)
    assert down(p, volumes=True) == []
    assert fake.events[-1] == f"remove {p.container}"


def test_down_volumes_leaves_shared_auth_volumes(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    fake.volumes = {
        p.volume: str(p.main_worktree),
        "pandora-auth-codex": {docker.AUTH_LABEL: "codex"},
    }
    asked = down(p, volumes=True)
    assert len(asked) == 1
    assert "pandora-auth-codex" not in asked[0]
    assert f"docker volume rm {p.volume}" in fake.events
    assert not any("pandora-auth-codex" in e for e in fake.events)


# shared auth: volume creation, symlink sync on up, and cleanup on switch-back


CODEX = Agent(
    name="codex", command="codex", skip_permissions=("--yolo",), env={},
    volumes={"config": "/home/agent/.codex"}, allowlist=("openai.example",),
    auth=AuthSpec(files=("/home/agent/.codex/auth.json",)),
)  # fmt: skip


def auth_volume_create(agent: str) -> str:
    return f"docker volume create --label {docker.AUTH_LABEL}={agent} pandora-auth-{agent}"


def test_up_shared_auth_creates_auth_volume_and_links_before_user_symlinks(
    fake, p, monkeypatch
):
    monkeypatch.setattr(images, "installed_agents", lambda i: (CODEX,))
    fake.allowlist = ["openai.example", "github.com"]
    cfg = Config(
        allowlist=("github.com",),
        symlinks=(("/mnt/a", "/home/agent/a"),),
        post_start=("echo hi",),
        agents_settings={"codex": AgentSettings(auth="shared")},
    )
    _, said = up(p, cfg=cfg)
    assert auth_volume_create("codex") in fake.events
    auth_link = " ".join([
        "exec",
        *containers.link_argv(
            [("/home/agent/.pandora-auth/codex/auth.json", "/home/agent/.codex/auth.json")]
        ),
    ])
    user_link = " ".join(["exec", *containers.link_argv(cfg.symlinks)])
    assert auth_link in fake.events and user_link in fake.events
    assert fake.events.index(auth_link) < fake.events.index(user_link)
    assert fake.events.index(user_link) < fake.events.index(f"hook in {workspace(p)}: echo hi")
    assert "link /home/agent/.codex/auth.json -> /home/agent/.pandora-auth/codex/auth.json" in said


def test_up_refuses_unowned_shared_auth_volume(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_agents", lambda i: (CODEX,))
    fake.allowlist = ["openai.example", "github.com"]
    fake.volumes = {"pandora-auth-codex": {}}
    cfg = Config(
        allowlist=("github.com",),
        agents_settings={"codex": AgentSettings(auth="shared")},
    )
    with pytest.raises(Error, match="pandora-auth-codex belongs to no Pandora shared auth"):
        up(p, cfg=cfg)
    assert fake.events == ["gitconfig", "ensure_base"]


def test_up_auth_change_no_recreate_skips_auth_link_sync(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_agents", lambda i: (CODEX,))
    fake.allowlist = ["openai.example", "github.com"]
    proj_argv = containers.agent_create_argv(p, RUN_IMAGE, RUN_ID, [CODEX], CONFIG)
    fw = firewall.create_argv(
        p, images.FIREWALL_TAG, FW_ID, list(firewall.compose(CONFIG.allowlist, [CODEX])),
        check_hostnames=True,
    )
    fake.containers[p.firewall] = {
        "State": {"Running": True, "StartedAt": "2026-12-09T10:00:00Z"},
        "Config": {"Labels": {
            docker.PROJECT_LABEL: str(p.main_worktree),
            docker.CONFIG_HASH_LABEL: containers.split_hash(fw)[1],
        }},
    }
    fake.containers[p.container] = {
        "State": {"Running": True, "StartedAt": "2026-12-09T10:00:00Z"},
        "Config": {"Labels": {
            docker.PROJECT_LABEL: str(p.main_worktree),
            docker.CONFIG_HASH_LABEL: containers.split_hash(proj_argv)[1],
        }},
    }
    fake.volumes = {
        p.volume: str(p.main_worktree),
        containers.agent_volume(p, "codex", "config"): str(p.main_worktree),
    }
    cfg = Config(
        allowlist=("github.com",),
        agents_settings={"codex": AgentSettings(auth="shared")},
    )
    asked, _ = up(p, answer=False, cfg=cfg)
    assert len(asked) == 1
    assert not any(e.startswith("exec bash") for e in fake.events)

    asked, _ = up(p, answer=True, cfg=cfg)
    assert len(asked) == 1
    assert "docker create --name" in fake.events
    assert any(
        "/home/agent/.pandora-auth/codex/auth.json" in e
        for e in fake.events
        if e.startswith("exec bash")
    )


def test_up_project_auth_unlinks_prior_shared_auth_link(fake, p, monkeypatch):
    monkeypatch.setattr(images, "installed_agents", lambda i: (CODEX,))
    fake.allowlist = ["openai.example", "github.com"]
    _, said = up(p, cfg=Config(allowlist=("github.com",)))
    unlink_cmd = " ".join(["exec", *containers.unlink_auth_argv(["/home/agent/.codex/auth.json"])])
    assert unlink_cmd in fake.events
    assert not any(s.startswith("unlink ") for s in said)

    fake.events.clear()
    fake.containers.clear()
    fake.volumes.clear()
    fake.unlinked = "/home/agent/.codex/auth.json\n/elsewhere/ignored\n"
    _, said = up(p, cfg=Config(allowlist=("github.com",)))
    assert "unlink /home/agent/.codex/auth.json" in said
    assert "unlink /elsewhere/ignored" not in said


def test_up_shared_auth_volume_swap(fake, p, monkeypatch):
    agy = Agent(
        name="agy", command="agy", skip_permissions=("--dangerously-skip-permissions",), env={},
        volumes={"config": "/home/agent/.gemini", "auth": "/home/agent/.config/antigravity"},
        allowlist=("agy.example.com",), auth=AuthSpec(volume="auth"),
    )  # fmt: skip
    monkeypatch.setattr(images, "installed_agents", lambda i: (agy,))
    fake.allowlist = ["agy.example.com", "github.com"]
    cfg = Config(
        allowlist=("github.com",),
        agents_settings={"agy": AgentSettings(auth="shared")},
    )
    up(p, cfg=cfg)
    assert auth_volume_create("agy") in fake.events
    assert f"docker volume create --label pandora.project={p.main_worktree} pandora-{p.key}-agy-config" in fake.events
    assert not any(f"pandora-{p.key}-agy-auth" in e for e in fake.events)
    assert not any(e.startswith("exec bash") for e in fake.events)

    fake.events.clear()
    fake.containers.clear()
    fake.volumes.clear()
    up(p, cfg=Config(allowlist=("github.com",)))
    assert f"docker volume create --label pandora.project={p.main_worktree} pandora-{p.key}-agy-auth" in fake.events
    assert not any("pandora-auth-agy" in e for e in fake.events)
    assert not any(e.startswith("exec bash") for e in fake.events)


def test_up_shared_auth_pi_links_and_unlinks(fake, p, monkeypatch):
    from pandora import agents

    pi = agents.load("pi")
    monkeypatch.setattr(images, "installed_agents", lambda i: (pi,))
    fake.allowlist = ["pi.dev", "github.com"]
    cfg = Config(
        allowlist=("github.com",),
        agents_settings={"pi": AgentSettings(auth="shared")},
    )
    _, said = up(p, cfg=cfg)
    assert auth_volume_create("pi") in fake.events
    auth_link = " ".join([
        "exec",
        *containers.link_argv(
            [("/home/agent/.pandora-auth/pi/auth.json", "/home/agent/.pi/agent/auth.json")]
        ),
    ])
    assert auth_link in fake.events
    assert "link /home/agent/.pi/agent/auth.json -> /home/agent/.pandora-auth/pi/auth.json" in said

    fake.events.clear()
    fake.containers.clear()
    fake.volumes.clear()
    up(p, cfg=Config(allowlist=("github.com",)))
    unlink_cmd = " ".join(["exec", *containers.unlink_auth_argv(["/home/agent/.pi/agent/auth.json"])])
    assert unlink_cmd in fake.events


def test_unlink_auth_script_only_removes_links_into_auth_root(tmp_path):
    root = tmp_path / ".pandora-auth"
    (root / "codex").mkdir(parents=True)
    shared = root / "codex" / "auth.json"
    shared.write_text('{"tok": 1}')

    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    link_shared = codex_dir / "auth.json"
    link_shared.symlink_to(shared)

    dangling = codex_dir / "dangling.json"
    dangling.symlink_to(root / "codex" / "missing.json")

    other_target = tmp_path / "user-auth.json"
    other_target.write_text("{}")
    link_other = codex_dir / "other.json"
    link_other.symlink_to(other_target)

    regular = codex_dir / "regular.json"
    regular.write_text("{}")

    argv = containers.unlink_auth_argv(
        [
            str(link_shared),
            str(dangling),
            str(link_other),
            str(regular),
            str(codex_dir / "absent.json"),
        ],
        root=str(root),
    )
    r = subprocess.run(argv, check=False, capture_output=True, text=True)
    assert r.returncode == 0
    assert r.stdout.splitlines() == [str(link_shared), str(dangling)]
    assert not link_shared.is_symlink() and not link_shared.exists()
    assert not dangling.is_symlink()
    assert link_other.is_symlink()
    assert regular.is_file()


# start: as they are, no build or change check; stop: agent, then firewall


def lifecycle(fn, p) -> None:
    """Run containers.start or containers.stop (`fn`) on p, its messages dropped."""
    fn(p, say=lambda m: None)


def test_start_starts_stopped_containers_firewall_first_without_building(
    fake, p, monkeypatch
):
    monkeypatch.setattr(images, "build_project", lambda p: pytest.fail("built"))
    fake.has(p.firewall, running=False, changed=True)  # a change is up's to apply
    fake.has(p.container, running=False, changed=True)
    lifecycle(containers.start, p)
    assert fake.events == ["firewall start", f"docker start {p.container}"]


def test_start_leaves_running_containers(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    lifecycle(containers.start, p)
    assert fake.events == []


@pytest.mark.parametrize("which", ["firewall", "container"])
def test_start_refuses_a_missing_container(fake, p, which):
    fake.has(getattr(p, which), running=False)
    with pytest.raises(Error, match="pandora up"):
        lifecycle(containers.start, p)
    assert fake.events == []


def test_start_restarts_an_agent_whose_firewall_stopped(fake, p):
    fake.has(p.firewall, running=False)
    fake.has(p.container)
    lifecycle(containers.start, p)
    assert fake.events == ["firewall start", f"docker restart {p.container}"]


def test_start_restarts_a_detached_agent(fake, p):
    fake.has(p.firewall, started="2026-12-09T11:00:00Z")
    fake.has(p.container, started="2026-12-09T10:00:00Z")
    lifecycle(containers.start, p)
    assert fake.events == [f"docker restart {p.container}"]


HOOKS = Config(allowlist=("github.com",), post_start=("uv sync", "make dev"))


def hooks(fake) -> list[str]:
    """The post_start lines fake ran, in order."""
    return [e for e in fake.events if e.startswith("hook")]


def test_start_runs_post_start_after_starting_the_agent(fake, p):
    fake.has(p.firewall, running=False)
    fake.has(p.container, running=False)
    said: list[str] = []
    containers.start(p, say=said.append, post_start=HOOKS.post_start)
    assert fake.events[-2:] == [
        f"hook in {workspace(p)}: uv sync", f"hook in {workspace(p)}: make dev"
    ]
    assert said[-2:] == ["post_start: uv sync", "post_start: make dev"]


@pytest.mark.parametrize("fw_running", [True, False])
def test_start_runs_post_start_after_restarting_the_agent(fake, p, fw_running):
    fake.has(p.firewall, running=fw_running, started="2026-12-09T11:00:00Z")
    fake.has(p.container, started="2026-12-09T10:00:00Z")
    containers.start(p, say=lambda m: None, post_start=HOOKS.post_start)
    assert len(hooks(fake)) == 2


def test_start_runs_no_post_start_on_a_running_agent(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    containers.start(p, say=lambda m: None, post_start=HOOKS.post_start)
    assert hooks(fake) == []


def test_start_refuses_a_container_of_another_project(fake, p):
    fake.has(p.firewall, owner="/elsewhere")
    fake.has(p.container)
    with pytest.raises(Error, match="belongs to /elsewhere"):
        lifecycle(containers.start, p)


def test_stop_stops_the_agent_then_the_firewall(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    lifecycle(containers.stop, p)
    assert fake.events == [f"docker stop {p.container}", f"docker stop {p.firewall}"]


def test_stop_skips_missing_and_stopped_containers(fake, p):
    fake.has(p.firewall)
    fake.has(p.container, running=False)
    lifecycle(containers.stop, p)
    assert fake.events == [f"docker stop {p.firewall}"]


@pytest.mark.parametrize("which", ["firewall", "container"])
def test_stop_refuses_a_container_of_another_project_before_stopping(fake, p, which):
    fake.has(p.firewall)
    fake.has(p.container)
    fake.has(getattr(p, which), owner="/elsewhere")
    with pytest.raises(Error, match="belongs to /elsewhere"):
        lifecycle(containers.stop, p)
    assert fake.events == []


# the agent command: ensure the containers run, then check the agent is installed


def ensure(p) -> None:
    """containers.ensure_running with CONFIG, its messages dropped."""
    containers.ensure_running(p, CONFIG, say=lambda m: None)


def test_ensure_running_creates_missing_containers_as_up_does(fake, p):
    fake.git = False  # a new clone
    ensure(p)
    assert fake.events[-6:] == [
        "firewall create", "docker create --name", f"docker start {p.container}",
        "add_remote", "outbox", "seed",
    ]  # fmt: skip


def test_ensure_running_creates_a_missing_agent_without_the_change_question(fake, p):
    fake.has(p.firewall, changed=True)
    ensure(p)
    assert "firewall create" not in fake.events
    assert "docker create --name" in fake.events


def test_ensure_running_starts_stopped_containers_without_building(
    fake, p, monkeypatch
):
    monkeypatch.setattr(images, "build_project", lambda p: pytest.fail("built"))
    fake.has(p.firewall, running=False, changed=True)
    fake.has(p.container, running=False, changed=True)
    ensure(p)
    assert fake.events == ["firewall start", f"docker start {p.container}"]


def test_ensure_running_leaves_running_containers(fake, p, monkeypatch):
    monkeypatch.setattr(images, "build_project", lambda p: pytest.fail("built"))
    fake.has(p.firewall, changed=True)
    fake.has(p.container, changed=True)
    ensure(p)
    assert fake.events == []


def test_check_installed(fake, p):
    containers.check_installed(p, "agy")
    fake.installed = "other\n"
    with pytest.raises(Error, match="agy is not installed.*Dockerfile.*pandora up"):
        containers.check_installed(p, "agy")


# reload_firewall: the firewall's config applied in place; the agent stays


def reload_firewall(p, cfg=CONFIG):
    """containers.reload_firewall with `cfg`: what it said."""
    said: list[str] = []
    containers.reload_firewall(p, cfg, say=said.append)
    return said


def save_fw_record(p, cfg=CONFIG, image=FW_ID):
    """Record the firewall as made from `cfg` and `image`, as up records it."""
    allowlist = list(firewall.compose(cfg.allowlist, [AGENT]))
    argv = containers.split_hash(fw_argv(p, cfg))[0]
    containers.save_record(p.state_dir / "firewall.json", argv, [image, *allowlist])


def test_reload_firewall_reloads_a_changed_config_records_it_and_says_what(fake, p):
    fake.has(p.firewall, changed=True)
    fake.has(p.container)
    save_fw_record(p, Config(allowlist=("pypi.org",)))
    said = reload_firewall(p)
    assert fake.events == ["firewall reload"]
    assert fake.check_hostnames is True
    want = containers.split_hash(fw_argv(p))[1]
    assert fake.applied == {"config_hash": want, "check_hostnames": True}
    assert "  + allowlist github.com" in said and "  - allowlist pypi.org" in said
    assert said[-1] == "reloaded the firewall"
    fw_record = containers.load_record(p.state_dir / "firewall.json")
    assert fw_record and fw_record["inputs"] == [FW_ID, *fake.allowlist]


def test_reload_firewall_leaves_an_unchanged_firewall(fake, p):
    fake.has(p.firewall)
    assert reload_firewall(p) == ["the firewall's config is unchanged"]
    assert fake.events == []


def test_reload_firewall_compares_with_the_last_reload_over_the_label(fake, p):
    fake.has(p.firewall, changed=True)  # label: the config at create
    fake.applied = {"config_hash": containers.split_hash(fw_argv(p))[1]}
    assert reload_firewall(p) == ["the firewall's config is unchanged"]


def test_reload_firewall_refuses_a_missing_firewall(fake, p):
    with pytest.raises(Error, match="no firewall: `pandora up` creates it"):
        reload_firewall(p)


def test_reload_firewall_refuses_an_unbuilt_image(fake, p, monkeypatch):
    fake.has(p.firewall)
    monkeypatch.setattr(docker, "inspect_image", lambda i: None)
    with pytest.raises(Error, match="the project image is not built"):
        reload_firewall(p)


def test_up_after_a_reload_sees_no_change(fake, p):
    fake.has(p.firewall, changed=True)
    fake.has(p.container)
    fake.applied = {"config_hash": containers.split_hash(fw_argv(p))[1]}
    asked, _ = up(p)
    assert asked == [] and "firewall create" not in fake.events


def test_up_names_the_reload_when_only_the_firewalls_config_changed(fake, p):
    fake.has(p.firewall, changed=True)
    fake.has(p.container)
    save_fw_record(p, Config(allowlist=("pypi.org",)))
    _, said = up(p, answer=False)
    assert any("pandora fw reload" in line for line in said)


def test_up_names_no_reload_for_a_new_firewall_image(fake, p):
    fake.has(p.firewall, changed=True)
    fake.has(p.container)
    save_fw_record(p, image="sha256:old")
    _, said = up(p, answer=False)
    assert not any("reload" in line for line in said)


# -W: config from a linked worktree; a question when the containers run another's


def test_up_with_w_says_where_its_config_comes_from(fake, p, tmp_path):
    _, said = up(with_w(p, tmp_path))
    assert said[0] == f"config from {tmp_path}"


def test_up_without_w_hints_at_it_with_the_change(fake, p, tmp_path):
    fake.has(p.firewall, worktree=tmp_path)
    fake.has(p.container, worktree=tmp_path)
    asked, said = up(dataclasses.replace(p, here=tmp_path))
    assert len(asked) == 1  # the change's question: no second one
    assert any(f"worktree {tmp_path}" in s for s in said)
    assert any("`pandora -W up`" in s for s in said)


def check(p, answer=True):
    """containers.check_worktree for `claude`, answering `answer`: (its result, asked, said)."""
    asked: list[str] = []
    said: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    return containers.check_worktree(p, "claude", ask, said.append), asked, said


def test_check_worktree_asks_nothing_when_the_config_matches(fake, p, tmp_path):
    assert check(p) == (True, [], [])
    fake.has(p.container, worktree=tmp_path)
    assert check(with_w(p, tmp_path)) == (True, [], [])


def test_check_worktree_asks_nothing_without_containers(fake, p, tmp_path):
    assert check(with_w(p, tmp_path)) == (True, [], [])


def test_check_worktree_on_containers_from_a_linked_worktree(fake, p, tmp_path):
    fake.has(p.container, worktree=tmp_path)
    ok, asked, said = check(dataclasses.replace(p, here=tmp_path), answer=False)
    assert not ok
    assert f"worktree {tmp_path}" in said[0] and "main worktree" in said[0]
    assert "`pandora -W claude`" in said[1]
    assert asked == ["Run claude with the main worktree's config anyway?"]


def test_check_worktree_names_where_to_run_from_another_worktree(fake, p, tmp_path):
    fake.has(p.container, worktree=tmp_path)
    _, _, said = check(p)
    assert said[1].endswith(f"`pandora -W claude` in {tmp_path}.")


def test_check_worktree_on_containers_from_the_main_worktree(fake, p, tmp_path):
    fake.has(p.container)
    ok, asked, said = check(with_w(p, tmp_path))
    assert ok and len(asked) == 1
    assert "without -W" in said[1]


def test_check_worktree_names_a_removed_worktree(fake, p, tmp_path):
    fake.has(p.firewall, worktree=tmp_path / "gone")
    _, asked, said = check(p)
    assert "(removed)" in said[0] and "`pandora up`" in said[1]
    assert len(asked) == 1


def test_worktree_note(fake, p, tmp_path):
    assert containers.worktree_note(p) is None
    fake.has(p.container, worktree=tmp_path)
    assert f"worktree {tmp_path}" in (containers.worktree_note(p) or "")


# mount overrides for agent [volumes]


def test_up_mount_override_skips_overridden_volume_only(fake, p, monkeypatch):
    agy = Agent(
        name="agy", command="agy", skip_permissions=("--yolo",), env={},
        volumes={"config": "/home/agent/.gemini", "auth": "/home/agent/.config/antigravity"},
        allowlist=("agy.example.com",),
    )  # fmt: skip
    monkeypatch.setattr(images, "installed_agents", lambda i: (agy,))
    cfg = Config(
        allowlist=("github.com",),
        mounts=("type=volume,src=shared-gemini,dst=/home/agent/.gemini",),
    )
    up(p, cfg=cfg)
    assert volume_create(p, p.volume) in fake.events
    assert volume_create(p, containers.agent_volume(p, "agy", "auth")) in fake.events
    assert not any(containers.agent_volume(p, "agy", "config") in e for e in fake.events)


@pytest.mark.parametrize("instance", [None, "review"])
def test_down_volumes_leaves_user_named_override_volume_untouched(fake, tmp_path, instance):
    path = Path("/home/u/code/proj")
    key = project_key(path, instance)
    p = Project(
        main_worktree=path, here=path, key=key, state_dir=tmp_path / key, instance=instance
    )
    fake.p = p
    fake.has(p.firewall)
    fake.has(p.container)
    if instance:
        for c in (p.firewall, p.container):
            fake.containers[c]["Config"]["Labels"][docker.INSTANCE_LABEL] = instance
    fake.volumes = {
        p.volume: {
            docker.PROJECT_LABEL: str(p.main_worktree),
            **({docker.INSTANCE_LABEL: instance} if instance else {}),
        },
        "shared-gemini": {},
    }
    asked = down(p, volumes=True)
    assert len(asked) == 1
    assert "shared-gemini" not in asked[0]
    assert f"docker volume rm {p.volume}" in fake.events
    assert not any("shared-gemini" in e for e in fake.events)


def test_up_switch_to_mount_override_recreates_and_keeps_old_volume(fake, p):
    fake.has(p.firewall)
    fake.has(p.container)
    old_vol = containers.agent_volume(p, "agy", "config")
    containers.save_record(
        p.state_dir / "agent.json",
        containers.split_hash(agent_argv(p, CONFIG))[0],
        [RUN_ID],
    )
    fake.volumes = {p.volume: str(p.main_worktree), old_vol: str(p.main_worktree)}
    override = "type=volume,src=shared-gemini,dst=/home/agent/.gemini"
    cfg = Config(allowlist=("github.com",), mounts=(override,))
    asked, said = up(p, cfg=cfg)
    assert asked == ["Recreate the changed containers?"]
    assert any(f"- type=volume,src={old_vol},dst=/home/agent/.gemini" in line for line in said)
    assert any(f"+ {override}" in line for line in said)
    assert old_vol in fake.volumes
    assert not any("volume rm" in e for e in fake.events)
