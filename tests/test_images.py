"""Tests for pandora's images: base and `-uid` builds, the project Dockerfile, version args."""

import dataclasses
from pathlib import Path

import pytest

from pandora import Error, agents, images
from pandora.images import run_image, uid_build_argv
from pandora.project import Project, project_key


def project(main: str = "/home/u/code/proj") -> Project:
    path = Path(main)
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_uid_image_name():
    p = project()
    assert p.uid_image == f"pandora-{p.key}-uid"


def test_uid_build_argv():
    p = project()
    assert uid_build_argv(p, (1001, 1002)) == [
        "docker", "build", "-t", p.uid_image,
        "--build-arg", f"BASE_IMAGE={p.image}",
        "--build-arg", "NEW_UID=1001",
        "--build-arg", "NEW_GID=1002",
        "-",
    ]  # fmt: skip


@pytest.mark.parametrize("ids", [(1000, 1000), (0, 0), (0, 1000)])
def test_no_uid_build_when_ids_match_or_root(ids):
    assert uid_build_argv(project(), ids) is None


@pytest.mark.parametrize("ids", [(1000, 1001), (1001, 1000)])
def test_uid_build_when_either_id_differs(ids):
    assert uid_build_argv(project(), ids) is not None


@pytest.mark.parametrize(
    ("ids", "uid"), [((1000, 1000), False), ((0, 0), False), ((1001, 1001), True)]
)
def test_run_image(ids, uid):
    p = project()
    assert run_image(p, ids) == (p.uid_image if uid else p.image)


def test_run_image_defaults_to_host_ids(monkeypatch):
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    p = project()
    assert run_image(p) == p.uid_image


def test_uid_dockerfile_ships_as_package_data():
    text = images.uid_dockerfile()
    assert text.startswith("#")
    assert "ARG BASE_IMAGE" in text
    assert "/workspaces" in text


@pytest.mark.parametrize(
    ("variant", "tags"),
    [
        (
            "debian",
            ["-t", "pandora:1", "-t", "pandora:1-debian"],
        ),  # the default: bare tag too
        ("arch", ["-t", "pandora:1-arch"]),
    ],
)
def test_base_build_argv(variant, tags):
    data = images.data_dir()
    assert images.base_build_argv(variant) == [
        "docker", "build", "--pull", *tags,
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("variant", "tag"), [("debian", "pandora:1-debian"), ("arch", "pandora:1-arch")]
)
def test_build_base_returns_explicit_tag(variant, tag, monkeypatch):
    monkeypatch.setattr(images.docker, "build", lambda argv: None)
    assert images.build_base(variant) == tag


def test_unknown_base_variant_is_refused():
    with pytest.raises(Error, match="unknown base image variant 'alpine'"):
        images.base_build_argv("alpine")


def test_base_context_keeps_agent_data_out():
    ignored = (images.data_dir() / ".dockerignore").read_text().split()
    assert "agents/*/allowlist" in ignored
    assert "agents/*/agent.toml" in ignored


# Project Dockerfile and agent version build args


def test_project_dockerfile_enables_chosen_agents():
    assert images.project_dockerfile("pandora:1-arch", ["agy"]) == (
        "FROM pandora:1-arch\n"
        "\n"
        "# Agents: uncomment to install. pandora passes each *_VERSION (latest at build time).\n"
        "ARG PANDORA_AGENT_AGY_VERSION=latest\n"
        'RUN pandora-install-agent agy "$PANDORA_AGENT_AGY_VERSION"\n'
        "\n"
        "# Project build steps\n"
    )


def test_project_dockerfile_comments_out_other_agents():
    text = images.project_dockerfile("pandora:1", [])
    assert text.startswith("FROM pandora:1\n")
    assert "# ARG PANDORA_AGENT_AGY_VERSION=latest\n" in text
    assert '# RUN pandora-install-agent agy "$PANDORA_AGENT_AGY_VERSION"\n' in text


def test_project_dockerfile_refuses_unknown_agent():
    with pytest.raises(Error, match="unknown agent 'nope'"):
        images.project_dockerfile("pandora:1", ["nope"])


def test_build_args():
    assert images.build_args({"agy": "1.2.3", "my-agent": "latest"}) == [
        "--build-arg", "PANDORA_AGENT_AGY_VERSION=1.2.3",
        "--build-arg", "PANDORA_AGENT_MY_AGENT_VERSION=latest",
    ]  # fmt: skip


def fake_fetch(monkeypatch, body: bytes) -> list[str]:
    urls: list[str] = []

    def fetch(url: str) -> bytes:
        urls.append(url)
        return body

    monkeypatch.setattr(images, "_fetch", fetch)
    return urls


def test_latest_version_reads_the_manifest(monkeypatch):
    urls = fake_fetch(monkeypatch, b'{"version": "1.2.3", "url": "u", "sha512": "s"}')
    agy = agents.load("agy")
    assert images.latest_version(agy) == "1.2.3"
    assert urls == [agy.version_source.removeprefix("manifest:")]


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"version": ""}', b"[]"])
def test_latest_version_refuses_malformed_manifest(monkeypatch, body):
    fake_fetch(monkeypatch, body)
    with pytest.raises(Error, match="agy: malformed version manifest"):
        images.latest_version(agents.load("agy"))


def test_latest_version_refuses_unknown_source_kind():
    agy = dataclasses.replace(agents.load("agy"), version_source="npm:x")
    with pytest.raises(Error, match="agy: unknown version source 'npm:x'"):
        images.latest_version(agy)


# Project image build


def project_with_dockerfile(tmp_path) -> Project:
    p = project(str(tmp_path / "proj"))
    (p.main_worktree / ".pandora").mkdir(parents=True)
    (p.main_worktree / ".pandora" / "Dockerfile").write_text("FROM pandora:1\n")
    return p


def test_project_build_argv(tmp_path):
    p = project_with_dockerfile(tmp_path)
    ctx = p.main_worktree / ".pandora"
    assert images.project_build_argv(p, {"agy": "1.2.3"}) == [
        "docker", "build", "-t", p.image,
        "--label", f"pandora.project={p.main_worktree}",
        "--build-arg", "PANDORA_AGENT_AGY_VERSION=1.2.3",
        "-f", str(ctx / "Dockerfile"), str(ctx),
    ]  # fmt: skip


def test_project_build_refuses_missing_dockerfile(tmp_path):
    p = project(str(tmp_path / "proj"))
    with pytest.raises(Error, match=r"no .*\.pandora/Dockerfile"):
        images.project_build_argv(p, {})


def test_build_project_then_uid_image(tmp_path, monkeypatch):
    p = project_with_dockerfile(tmp_path)
    fake_fetch(monkeypatch, b'{"version": "1.2.3"}')
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    built: list[list[str]] = []
    monkeypatch.setattr(
        images.docker, "build", lambda argv, df=None: built.append(argv)
    )
    assert images.build_project(p) == p.uid_image
    assert built == [
        images.project_build_argv(p, {"agy": "1.2.3"}),
        uid_build_argv(p, (1001, 1001)),
    ]


def test_firewall_build_argv():
    assert images.firewall_build_argv() == [
        "docker", "build", "--pull", "-t", "pandora-fw:1", "-",
    ]  # fmt: skip
