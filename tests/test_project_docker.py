"""Docker smoke tests for the project image: built from `.pandora/`, labelled, agents installed."""

import subprocess

import pytest

from pandora import Error, docker, images
from pandora.project import Project, project_key

pytestmark = pytest.mark.docker


def sh(*args: str) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_project(tmp_path, agents: list[str]) -> Project:
    """A project in tmp whose `.pandora/Dockerfile` installs `agents` on the default base."""
    path = tmp_path / "proj"
    (path / ".pandora").mkdir(parents=True)
    (path / ".pandora" / "Dockerfile").write_text(
        images.project_dockerfile(images.DEFAULT_TAG, agents)
    )
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=tmp_path / key)


@pytest.fixture
def project_factory(default_base, tmp_path):
    """make(agents) -> a project with that Dockerfile; its images removed after."""
    made: list[Project] = []

    def make(agents: list[str]) -> Project:
        made.append(make_project(tmp_path, agents))
        return made[-1]

    yield make
    for p in made:
        subprocess.run(
            ["docker", "rmi", p.uid_image, p.image], check=False, capture_output=True
        )


@pytest.mark.agents
def test_build_project_with_agy(project_factory):
    p = project_factory(["agy"])
    image = images.build_project(p)
    label = sh("docker", "image", "inspect", "-f",
               f'{{{{index .Config.Labels "{docker.PROJECT_LABEL}"}}}}', p.image)  # fmt: skip
    assert label == str(p.main_worktree)
    assert sh("docker", "run", "--rm", image, "cat", "/etc/pandora/agents") == "agy"
    uid = sh("docker", "run", "--rm", "-u", "agent", image, "id", "-u")
    assert uid == str(images.host_ids()[0])


def test_build_project_without_agents(project_factory):
    p = project_factory([])
    image = images.build_project(p)
    assert sh("docker", "run", "--rm", image, "cat", "/etc/pandora/agents") == ""


def test_version_reaches_the_install(project_factory, capfd):
    p = project_factory(["agy"])
    dockerfile = p.main_worktree / ".pandora" / "Dockerfile"
    text = dockerfile.read_text()
    pinned = text.replace("pandora-install agy:latest\n", "pandora-install agy:0.0.0\n")
    assert pinned != text  # a stale pattern would build :latest and pass the install
    dockerfile.write_text(pinned)
    # the line's version reaches install.sh, whose message reaches the user
    with pytest.raises(Error, match="project image"):
        images.build_project(p)
    assert "wanted 0.0.0" in capfd.readouterr().err
