"""Docker tests for the lifecycle (`up`, `down`, `start`, `stop`, the agent command's
`ensure_running`) and the pass-through commands: real images, firewall, agent container,
clone and helper.

The project image is the default base image with no agents.
"""

import dataclasses
import os
import subprocess
import time
from pathlib import Path

import pytest

from pandora import Error, activity, containers, docker, images, passthrough
from pandora.config import AgentSettings, Config
from pandora.project import Project, locate
from pandora.clone import workspace

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parent.parent  # holds the git-remote-pandora wrapper
# images_build: test this checkout's base and firewall Dockerfiles, not the released images
CONFIG = Config(
    allowlist=("github.com",), git_name="a", git_email="a@a", images_build=True
)


def sh(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    r = subprocess.run(args, cwd=cwd, check=check, capture_output=True, text=True)
    return r.stdout.strip()


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` with a committer identity set, so commits work without a config."""
    return sh("git", "-c", "user.name=t", "-c", "user.email=t@t", *args, cwd=cwd)


@pytest.fixture
def project(tmp_path, monkeypatch, default_base):
    """A host repo with a `.pandora/Dockerfile` (no agents); its containers, volumes and
    images removed after."""
    monkeypatch.setenv("PATH", f"{ROOT}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    host = tmp_path / "proj"
    (host / ".pandora").mkdir(parents=True)
    (host / ".pandora" / "Dockerfile").write_text(
        images.project_dockerfile(images.DEFAULT_TAG, [])
    )
    git(host, "init", "-q", "-b", "main")
    git(host, "commit", "-q", "--allow-empty", "-m", "one")
    p = locate(host)
    yield p
    docker.remove(p.container)
    docker.remove(p.firewall)
    names = sh("docker", "volume", "ls", "-q", "--filter",
               f"label={docker.PROJECT_LABEL}={p.main_worktree}").split()  # fmt: skip
    if names:
        sh("docker", "volume", "rm", *names, check=False)
    sh("docker", "rmi", p.uid_image, p.image, check=False)


def up(p: Project, *, cfg=CONFIG, recreate=False, answer=True):
    """containers.up, answering every question with `answer`: (questions asked, said)."""
    asked: list[str] = []
    said: list[str] = []

    def ask(question):
        asked.append(question)
        return answer

    containers.up(p, cfg, recreate=recreate, ask=ask, say=said.append)
    return asked, said


def down(p: Project, *, volumes=False) -> list[str]:
    """containers.down, answering yes to every question: the questions asked."""
    asked: list[str] = []

    def ask(question):
        asked.append(question)
        return True

    containers.down(p, volumes=volumes, ask=ask, say=lambda s: None)
    return asked


def saying() -> tuple[list[str], dict]:
    """said, and the say keyword that records into it."""
    said: list[str] = []
    return said, {"say": said.append}


def in_clone(p: Project, *args: str) -> str:
    """Run git `args` as agent in p's clone, in the running container."""
    return sh("docker", "exec", "-u", "agent", p.container,
              "git", "-C", workspace(p), *args)  # fmt: skip


def agent_commit(p: Project, msg: str) -> None:
    """An empty commit `msg` in p's clone, made as the agent with the configured identity."""
    in_clone(p, "commit", "-q", "--allow-empty", "-m", msg)


def running(container: str) -> bool:
    """Whether `container` exists and runs."""
    out = sh("docker", "inspect", "-f", "{{.State.Running}}", container, check=False)
    return out == "true"


def container_id(container: str) -> str:
    return sh("docker", "inspect", "-f", "{{.Id}}", container)


def interfaces(container: str) -> set[str]:
    """The network interface names `container` sees."""
    return set(sh("docker", "exec", container, "ls", "/sys/class/net").split())


def test_up_seeds_a_clone_the_host_fetches_and_a_second_up_keeps_it(project):
    p = project
    up(p)
    assert in_clone(p, "rev-parse", "origin/main") == git(
        p.main_worktree, "rev-parse", "main"
    )
    agent_commit(p, "agent")
    git(p.main_worktree, "fetch", "-q", "pandora")
    assert git(p.main_worktree, "log", "-1", "--format=%s", "pandora/main") == "agent"

    asked, said = up(p)
    assert said == []  # first: it shows what changed
    assert asked == []
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"  # not reseeded


def test_up_links_mounted_files_where_the_agent_looks(project, tmp_path):
    p = project
    agy = tmp_path / "agy"  # the docs' example: the user's agy files, mounted as a dir
    agy.mkdir()
    (agy / "AGENTS.md").write_text("rules\n")
    (agy / "settings.json").write_text("{}\n")
    cfg = dataclasses.replace(
        CONFIG,
        mounts=(f"type=bind,src={agy},dst=/mnt/agy,readonly",),
        symlinks=(
            ("/mnt/agy/AGENTS.md", "/home/agent/.gemini/AGENTS.md"),
            (
                "/mnt/agy/settings.json",
                "/home/agent/.gemini/antigravity-cli/settings.json",
            ),
        ),
    )
    up(p, cfg=cfg)
    read = ["docker", "exec", "-u", "agent", p.container, "cat"]
    assert sh(*read, "/home/agent/.gemini/AGENTS.md") == "rules"
    (agy / "settings.json").write_text('{"a": 1}\n')  # in place: the dir mount sees it
    assert sh(*read, "/home/agent/.gemini/antigravity-cli/settings.json") == '{"a": 1}'
    _, said = up(p, cfg=cfg)  # remade on every up, nothing else changes
    assert said == [
        "link /home/agent/.gemini/AGENTS.md -> /mnt/agy/AGENTS.md",
        "link /home/agent/.gemini/antigravity-cli/settings.json -> /mnt/agy/settings.json",
    ]


def test_up_detects_a_config_change_and_recreates_on_yes(project):
    p = project
    up(p)
    changed = dataclasses.replace(CONFIG, env=("PANDORA_TEST=1",))
    asked, said = up(p, cfg=changed, answer=False)
    assert len(asked) == 1 and "  + PANDORA_TEST=***" in said
    env = sh("docker", "exec", p.container, "env")
    assert "PANDORA_TEST" not in env

    up(p, cfg=changed)
    assert "PANDORA_TEST=1" in sh("docker", "exec", p.container, "env").split()


def test_fw_reload_keeps_the_agent_and_up_then_sees_no_change(project):
    p = project
    up(p)
    agent_id = container_id(p.container)
    changed = dataclasses.replace(CONFIG, allowlist=("github.com", "example.com"))
    said, say = saying()
    containers.reload_firewall(p, changed, **say)
    assert "  + allowlist example.com" in said and said[-1] == "reloaded the firewall"
    assert container_id(p.container) == agent_id and "eth0" in interfaces(p.container)
    asked, _ = up(p, cfg=changed)
    assert asked == [] and container_id(p.container) == agent_id
    # a stop and start keeps the reloaded config, and up still sees no change
    sh("docker", "stop", "-t", "1", p.container, p.firewall)
    containers.start(p, say=lambda s: None)
    asked, _ = up(p, cfg=changed)
    assert asked == []
    said, say = saying()
    containers.reload_firewall(p, changed, **say)
    assert said == ["the firewall's config is unchanged"]


def test_up_starts_stopped_containers_and_keeps_the_clone(project):
    p = project
    up(p)
    agent_commit(p, "agent")
    sh("docker", "stop", "-t", "1", p.container, p.firewall)
    up(p)
    assert running(p.firewall) and running(p.container)
    assert "eth0" in interfaces(p.container)
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"


def test_up_recovers_a_killed_firewall(project):
    p = project
    up(p)
    sh("docker", "kill", p.firewall)
    sh("docker", "wait", p.firewall)
    assert "eth0" not in interfaces(p.container)  # the agent is cut off, not open
    _, said = up(p)
    assert said == ["start firewall", "restart agent"]
    assert "eth0" in interfaces(p.container)


def test_down_keeps_volumes_and_down_volumes_removes_them(project):
    p = project
    up(p)
    agent_commit(p, "agent")
    assert down(p) == []
    assert docker.inspect_container(p.container) is None
    assert docker.inspect_container(p.firewall) is None
    assert docker.inspect_volume(p.volume) is not None

    up(p)
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"  # the same clone

    asked = down(p, volumes=True)
    assert len(asked) == 1 and p.volume in asked[0]
    assert docker.inspect_volume(p.volume) is None


def test_ls_follows_the_project_through_stop_and_down(project):
    p = project

    def status(*, all: bool) -> str | None:
        rows = containers.list_projects(all=all)
        found = [r for r in rows if r.directory == str(p.main_worktree)]
        assert [r.name for r in found] in ([], [p.main_worktree.name])
        return found[0].status if found else None

    up(p)
    assert status(all=False) == "running(2)"
    containers.stop(p, say=lambda s: None)
    assert status(all=False) is None
    assert status(all=True) == "exited(2)"
    down(p)
    assert status(all=True) == f"volumes({len(docker.project_volumes(p.main_worktree))})"
    down(p, volumes=True)
    assert status(all=True) is None


def test_up_with_w_labels_the_containers_and_plain_up_goes_back(project, tmp_path):
    p = project
    wt = tmp_path / "wt"
    git(p.main_worktree, "worktree", "add", "-q", str(wt))
    (wt / ".pandora").mkdir()  # untracked in the fixture: as a user's copy
    dockerfile = p.main_worktree / ".pandora" / "Dockerfile"
    (wt / ".pandora" / "Dockerfile").write_text(dockerfile.read_text())
    up(locate(wt, worktree=True))
    rows = containers.list_projects(all=False)
    mine = [r for r in rows if r.directory == str(p.main_worktree)]
    assert [r.worktree for r in mine] == [str(wt)]
    asked, said = up(p)
    assert len(asked) == 1
    assert f"  - {docker.WORKTREE_LABEL}={wt}" in said
    assert any("not the main worktree's config" in s for s in said)
    assert containers.worktree_note(p) is None


# start, stop, restart: the containers as they are, kept


def test_stop_then_start_keeps_the_containers_and_the_clone(project):
    p = project
    up(p)
    agent_commit(p, "agent")
    ids = {c: container_id(c) for c in (p.container, p.firewall)}

    said, kw = saying()
    containers.stop(p, **kw)
    assert said == [f"stop {p.container}", f"stop {p.firewall}"]  # the agent first
    assert not running(p.container) and not running(p.firewall)

    said, kw = saying()
    containers.start(p, **kw)
    assert said == ["start firewall", "start agent"]
    assert running(p.firewall) and running(p.container)
    assert {c: container_id(c) for c in ids} == ids  # not recreated
    assert "eth0" in interfaces(p.container)
    assert in_clone(p, "log", "-1", "--format=%s") == "agent"


def test_restart_is_stop_then_start(project):
    p = project
    up(p)
    for step in (containers.stop, containers.start):  # as the CLI's restart
        step(p, **saying()[1])
    assert running(p.firewall) and running(p.container)
    assert "eth0" in interfaces(p.container)


def test_stop_and_start_on_stopped_and_missing_containers(project):
    p = project
    said, kw = saying()
    containers.stop(p, **kw)  # missing: nothing to do
    assert said == []
    with pytest.raises(Error, match="not created: run `pandora up`"):
        containers.start(p, **saying()[1])


# the agent command: ensure_running on missing, stopped and running containers


def test_ensure_running_creates_missing_containers(project):
    p = project
    containers.ensure_running(p, CONFIG, **saying()[1])
    assert running(p.firewall) and running(p.container)
    assert in_clone(p, "rev-parse", "origin/main") == git(
        p.main_worktree, "rev-parse", "main"
    )


def test_ensure_running_starts_stopped_containers_without_a_change_check(project):
    p = project
    up(p)
    sh("docker", "stop", "-t", "1", p.container, p.firewall)
    changed = dataclasses.replace(CONFIG, env=("PANDORA_TEST=1",))
    said, kw = saying()
    containers.ensure_running(p, changed, **kw)
    assert said == ["start firewall", "start agent"]
    assert "PANDORA_TEST" not in sh("docker", "exec", p.container, "env")  # up's job


def test_ensure_running_leaves_running_containers(project):
    p = project
    up(p)
    said, kw = saying()
    containers.ensure_running(p, CONFIG, **kw)
    assert said == []


def test_an_agent_not_in_the_image_is_refused(project):
    p = project
    up(p)
    with pytest.raises(Error, match="agy is not installed in the project image"):
        containers.check_installed(p, "agy")


# pass-through: cp ownership; the firewall's log


def test_cp_in_keeps_the_host_owner_which_is_agent(project, tmp_path):
    p = project
    up(p)
    src = tmp_path / "note.txt"
    src.write_text("hi")
    sh(*passthrough.cp_argv(p, [str(src), ":/tmp/note.txt"]))
    owner = sh("docker", "exec", p.container, "stat", "-c", "%U:%G", "/tmp/note.txt")
    assert owner == "agent:agent"
    sh(
        "docker",
        "exec",
        "-u",
        "agent",
        p.container,
        "bash",
        "-c",
        "echo x >> /tmp/note.txt",
    )


def test_the_firewalls_log_has_a_blocked_syn_and_outlives_the_firewall(project):
    p = project
    up(p)
    # an address: a name that isn't allowlisted fails at its lookup and sends no packet
    sh("docker", "exec", p.container, "curl", "-s", "-m", "3", "https://1.1.1.1",
       check=False)  # fmt: skip
    for _ in range(50):  # the log reader writes a moment after the reject
        log = docker.output(p.firewall)
        if "packet: blocked " in log and "> 1.1.1.1.443: tcp" in log:
            break
        time.sleep(0.1)
    assert "packet: blocked " in log and "> 1.1.1.1.443: tcp" in log
    assert "firewall: started" in log.splitlines()[0]
    down(p)
    saved = passthrough.firewall_lines(p, activity.log_dir(p), exists=False)
    assert any("packet: blocked " in ln and "> 1.1.1.1.443: tcp" in ln for ln in saved)


# post_start: after each start Pandora makes, in the clone, as agent


def test_post_start_runs_in_the_clone_after_each_start_pandora_makes(project):
    p = project
    line = 'echo "$(id -un) $PWD $(git rev-parse --is-inside-work-tree)" >> ~/started'
    cfg = dataclasses.replace(CONFIG, post_start=(line,))
    up(p, cfg=cfg)
    started = ["docker", "exec", "-u", "agent", p.container, "sh", "-c", "cat ~/started"]
    assert sh(*started) == f"agent {workspace(p)} true"
    up(p, cfg=cfg)  # running: no start, no hook
    containers.stop(p, **saying()[1])
    containers.start(p, **saying()[1], post_start=cfg.post_start)
    assert sh(*started).splitlines() == [f"agent {workspace(p)} true"] * 2


def test_post_start_failure_fails_and_keeps_the_containers(project):
    p = project
    cfg = dataclasses.replace(CONFIG, post_start=("exit 7", "touch ~/never"))
    with pytest.raises(Error, match=r"post_start failed \(exit 7\): exit 7"):
        up(p, cfg=cfg)
    assert running(p.firewall) and running(p.container)
    assert sh("docker", "exec", p.container, "sh", "-c", "ls ~/never", check=False) == ""


def test_shared_auth_volume_and_symlink_lifecycle(project, monkeypatch):
    p = project
    auth_vol = f"pandora-test-auth-{p.key}-codex"
    monkeypatch.setattr(containers, "auth_volume", lambda agent: f"pandora-test-auth-{p.key}-{agent}")
    (p.main_worktree / ".pandora" / "Dockerfile").write_text(
        images.project_dockerfile(images.DEFAULT_TAG, [])
        + "\nUSER root\n"
        + "RUN install -d -o agent -g agent /home/agent/.codex "
        + "/home/agent/.pandora-auth /home/agent/.pandora-auth/codex "
        + "&& echo codex >> /etc/pandora/agents\n"
        + "USER agent\n"
    )
    try:
        shared_cfg = dataclasses.replace(
            CONFIG, agents_settings={"codex": AgentSettings(auth="shared")}
        )
        up(p, cfg=shared_cfg)
        info = docker.inspect_volume(auth_vol)
        assert info is not None
        labels = info.get("Labels") or {}
        assert labels.get(docker.AUTH_LABEL) == "codex"
        assert docker.PROJECT_LABEL not in labels
        assert (
            sh("docker", "exec", "-u", "agent", p.container, "readlink", "/home/agent/.codex/auth.json")
            == "/home/agent/.pandora-auth/codex/auth.json"
        )
        assert (
            sh(
                "docker", "exec", "-u", "agent", p.container, "stat", "-c", "%U:%G",
                "/home/agent/.pandora-auth/codex",
            )
            == "agent:agent"
        )
        sh(
            "docker", "exec", "-u", "agent", p.container, "bash", "-c",
            'echo \'{"tok":1}\' > /home/agent/.codex/auth.json && echo keep > /home/agent/.codex/other',
        )
        assert (
            sh("docker", "exec", "-u", "agent", p.container, "cat", "/home/agent/.pandora-auth/codex/auth.json")
            == '{"tok":1}'
        )
        assert (
            sh(
                "docker", "exec", "-u", "agent", p.container, "bash", "-c",
                "test -L /home/agent/.codex/auth.json && echo link",
            )
            == "link"
        )

        # Switch back to project auth: unlinks the shared-auth symlink, keeps other files
        _, said = up(p, cfg=CONFIG)
        assert "unlink /home/agent/.codex/auth.json" in said
        assert (
            sh(
                "docker", "exec", "-u", "agent", p.container, "bash", "-c",
                '[ ! -e /home/agent/.codex/auth.json ] && [ ! -L /home/agent/.codex/auth.json ] && echo gone',
            )
            == "gone"
        )
        assert sh("docker", "exec", "-u", "agent", p.container, "cat", "/home/agent/.codex/other") == "keep"

        # A user-created regular file at auth.json stays untouched by project-mode up
        sh(
            "docker", "exec", "-u", "agent", p.container, "bash", "-c",
            'echo \'{"proj":1}\' > /home/agent/.codex/auth.json',
        )
        _, said = up(p, cfg=CONFIG)
        assert not any(s.startswith("unlink ") for s in said)
        assert (
            sh("docker", "exec", "-u", "agent", p.container, "cat", "/home/agent/.codex/auth.json")
            == '{"proj":1}'
        )

        # down -v removes project volumes but preserves shared auth volume
        down(p, volumes=True)
        assert docker.inspect_volume(p.volume) is None
        assert docker.inspect_volume(auth_vol) is not None
    finally:
        sh("docker", "volume", "rm", "-f", auth_vol, check=False)


def test_mount_override_agent_volume_lifecycle(project, tmp_path):
    p = project
    dockerfile = (
        images.project_dockerfile(images.DEFAULT_TAG, [])
        + "\nUSER root\n"
        + "RUN install -d -o agent -g agent /home/agent/.codex "
        + "&& echo codex >> /etc/pandora/agents\n"
        + "USER agent\n"
    )
    (p.main_worktree / ".pandora" / "Dockerfile").write_text(dockerfile)

    host2 = tmp_path / "proj2"
    (host2 / ".pandora").mkdir(parents=True)
    (host2 / ".pandora" / "Dockerfile").write_text(dockerfile)
    git(host2, "init", "-q", "-b", "main")
    git(host2, "commit", "-q", "--allow-empty", "-m", "one")
    p2 = locate(host2)

    shared_vol = f"pandora-test-override-{p.key}-codex"
    override_cfg = dataclasses.replace(
        CONFIG, mounts=(f"type=volume,src={shared_vol},dst=/home/agent/.codex",)
    )
    try:
        up(p, cfg=override_cfg)
        assert docker.inspect_volume(containers.agent_volume(p, "codex", "config")) is None
        info = docker.inspect_volume(shared_vol)
        assert info is not None
        assert docker.PROJECT_LABEL not in (info.get("Labels") or {})
        assert (
            sh(
                "docker", "exec", "-u", "agent", p.container, "stat", "-c", "%U:%G",
                "/home/agent/.codex",
            )
            == "agent:agent"
        )
        sh(
            "docker", "exec", "-u", "agent", p.container, "bash", "-c",
            "echo shared-ok > /home/agent/.codex/marker",
        )

        up(p2, cfg=override_cfg)
        assert (
            sh("docker", "exec", "-u", "agent", p2.container, "cat", "/home/agent/.codex/marker")
            == "shared-ok"
        )

        down(p, volumes=True)
        assert docker.inspect_volume(p.volume) is None
        assert docker.inspect_volume(shared_vol) is not None
        assert (
            sh("docker", "exec", "-u", "agent", p2.container, "cat", "/home/agent/.codex/marker")
            == "shared-ok"
        )
    finally:
        docker.remove(p2.container)
        docker.remove(p2.firewall)
        names = sh(
            "docker", "volume", "ls", "-q", "--filter",
            f"label={docker.PROJECT_LABEL}={p2.main_worktree}",
        ).split()
        if names:
            sh("docker", "volume", "rm", *names, check=False)
        sh("docker", "rmi", p2.uid_image, p2.image, check=False)
        sh("docker", "volume", "rm", "-f", shared_vol, check=False)
