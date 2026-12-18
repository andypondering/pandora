"""Tests for Pandora's images: base and `-uid` builds, the project Dockerfile."""

import tomllib
from pathlib import Path

import pytest

import pandora
from pandora import Error, agents, images
from pandora.images import run_image, uid_build_argv
from pandora.project import Project, project_key


def project(main: str = "/home/u/code/proj") -> Project:
    """A project at host path `main`; nothing is created on disk."""
    path = Path(main)
    key = project_key(path)
    return Project(main_worktree=path, here=path, key=key, state_dir=Path("/s") / key)


def test_uid_image_name():
    p = project()
    assert p.uid_image == f"pandora-{p.key}-uid"


def test_uid_build_argv():
    p = project()
    assert uid_build_argv(p, (1001, 1002)) == [
        "docker", "build", "--provenance=false", "-t", p.uid_image,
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
    assert "/var/lib/pandora/outbox" in text


@pytest.mark.parametrize(
    ("release", "compatible"), [("0.1.0", "0.1"), ("0.12.3", "0.12"), ("1.4.2", "1")]
)
def test_compatible_version_is_semver_caret(release, compatible):
    assert images.compatible_version(release) == compatible


def test_image_tags_follow_pandora_version():
    v = pandora.__version__
    c = images.compatible_version(v)
    assert images.FIREWALL_TAG == f"ghcr.io/andypondering/pandora-fw:{v}"
    assert images.DEFAULT_TAG == f"ghcr.io/andypondering/pandora:{c}"  # what init writes


@pytest.mark.parametrize(
    ("variant", "names"),
    [
        ("debian", ["{v}", "{v}-debian", "{c}", "{c}-debian"]),  # the default: bare too
        ("arch", ["{v}-arch", "{c}-arch"]),
    ],
)
def test_base_build_argv(variant, names):
    v = pandora.__version__
    c = images.compatible_version(v)
    tags = [a for n in names for a in ("-t", f"{REPO}:" + n.format(v=v, c=c))]
    data = images.data_dir()
    assert images.base_build_argv(variant) == [
        "docker", "build", "--provenance=false", "--pull", *tags,
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


@pytest.mark.parametrize("variant", ["debian", "arch"])
def test_build_base_returns_release_tag(variant, monkeypatch):
    monkeypatch.setattr(images.docker, "build", lambda what, argv: None)
    assert images.build_base(variant) == f"{REPO}:{pandora.__version__}-{variant}"


REPO = "ghcr.io/andypondering/pandora"


def test_unknown_base_variant_is_refused():
    with pytest.raises(Error, match="unknown base image variant 'alpine'"):
        images.base_build_argv("alpine")


def test_base_context_keeps_agent_data_out():
    ignored = (images.data_dir() / ".dockerignore").read_text().split()
    for kind in ("agents", "extensions"):
        assert f"{kind}/*/*" in ignored
        assert f"!{kind}/*/install.sh" in ignored  # the only file of theirs the image gets


def test_extensions_have_an_install_script_and_no_agents_name():
    # pandora-install looks a name up in both dirs, agents first
    names = images.extension_names()
    assert "podman" in names
    for name in names:
        assert (images.data_dir() / "extensions" / name / "install.sh").is_file()
    assert not set(names) & set(agents.names())


# Project Dockerfile


def test_project_dockerfile_enables_chosen_agents():
    assert images.project_dockerfile("pandora:0.1-arch", ["agy"]) == (
        "FROM pandora:0.1-arch\n"
        "\n"
        "# Agents: uncomment an agent's line to install it, then run `pandora up`.\n"
        "RUN pandora-install agy:latest\n"
        "# RUN pandora-install claude:latest\n"
        "# RUN pandora-install codex:latest\n"
        "# RUN pandora-install copilot:latest\n"
        "# RUN pandora-install kimi:latest\n"
        "# RUN pandora-install opencode:latest\n"
        "# RUN pandora-install pi:latest\n"
        "# RUN pandora-install qwen:latest\n"
        "\n"
        "# Extensions: uncomment a line to install it, then run `pandora up`.\n"
        "# RUN pandora-install podman\n"
        "\n"
        "# Project build steps\n"
    )


def test_project_dockerfile_comments_out_other_agents():
    text = images.project_dockerfile("pandora:0.1", [])
    assert text.startswith("FROM pandora:0.1\n")
    assert "\n# RUN pandora-install agy:latest\n" in text


def test_project_dockerfile_refuses_unknown_agent():
    with pytest.raises(Error, match="unknown agent 'nope'"):
        images.project_dockerfile("pandora:0.1", ["nope"])


# Project image build


def project_with_dockerfile(tmp_path, text: str = f"FROM {REPO}:0.1\n") -> Project:
    """A project in tmp_path whose `.pandora/Dockerfile` is `text`."""
    p = project(str(tmp_path / "proj"))
    (p.main_worktree / ".pandora").mkdir(parents=True)
    (p.main_worktree / ".pandora" / "Dockerfile").write_text(text)
    return p


def test_project_build_argv(tmp_path):
    p = project_with_dockerfile(tmp_path)
    ctx = p.main_worktree / ".pandora"
    assert images.project_build_argv(p) == [  # no --build-arg: the Dockerfile's ARGs rule
        "docker", "build", "--provenance=false", "-t", p.image,
        "--label", f"pandora.project={p.main_worktree}",
        "-f", str(ctx / "Dockerfile"), str(ctx),
    ]  # fmt: skip


def test_project_build_argv_from_config_root(tmp_path):
    main, wt = tmp_path / "proj", tmp_path / "wt"
    (wt / ".pandora").mkdir(parents=True)
    (wt / ".pandora" / "Dockerfile").write_text("FROM x\n")
    p = Project(main_worktree=main, here=wt, key="k", state_dir=tmp_path, worktree=True)
    ctx = wt / ".pandora"
    assert images.project_build_argv(p)[-3:] == ["-f", str(ctx / "Dockerfile"), str(ctx)]
    assert f"pandora.project={main}" in images.project_build_argv(p)


def test_project_build_argv_custom_dockerfile_and_instance_label(tmp_path):
    p = project_with_dockerfile(tmp_path)
    inst = Project(p.main_worktree, p.here, "k-codex", p.state_dir, instance="codex")
    custom = p.main_worktree / ".pandora" / "Dockerfile.codex"
    custom.write_text(f"FROM {REPO}:0.1\n")
    argv = images.project_build_argv(inst, dockerfile=custom)
    assert "pandora.instance=codex" in argv
    assert argv[-3:] == ["-f", str(custom), str(p.main_worktree / ".pandora")]
    assert images._from_image(inst, dockerfile=custom) == f"{REPO}:0.1"


def test_project_build_refuses_missing_dockerfile(tmp_path):
    p = project(str(tmp_path / "proj"))
    with pytest.raises(Error, match=r"no .*\.pandora/Dockerfile"):
        images.project_build_argv(p)


def test_project_build_argv_no_cache(tmp_path):
    p = project_with_dockerfile(tmp_path)
    assert images.project_build_argv(p, no_cache=True)[:4] == [
        "docker", "build", "--provenance=false", "--no-cache",
    ]  # fmt: skip


def test_build_project_then_uid_image(tmp_path, monkeypatch):
    p = project_with_dockerfile(tmp_path)
    monkeypatch.setattr(images, "host_ids", lambda: (1001, 1001))
    built: list[list[str]] = []
    monkeypatch.setattr(
        images.docker, "build", lambda what, argv, df=None: built.append(argv)
    )
    assert images.build_project(p) == p.uid_image
    assert built == [
        images.project_build_argv(p),
        uid_build_argv(p, (1001, 1001)),
    ]


def test_firewall_build_argv():
    d = images.data_dir() / "images" / "firewall"
    assert images.firewall_build_argv() == [  # its dir is the context: the entrypoint script
        "docker", "build", "--provenance=false", "--pull", "-t", images.FIREWALL_TAG, str(d),
    ]  # fmt: skip


def test_build_argv_without_pull():
    assert "--pull" not in images.base_build_argv("debian", pull=False)
    assert "--pull" not in images.firewall_build_argv(pull=False)


@pytest.fixture(autouse=True)
def unpinned(monkeypatch):
    """No pinned digests, as a source checkout; a release's package pins them."""
    monkeypatch.setattr(images, "DIGESTS", {})


class FakeImages:
    """Stands in for docker's image calls: images present; builds, pulls and tags recorded."""

    def __init__(self, monkeypatch, present: set[str], repo_digests=None, labels=None):
        self.present = present
        self.repo_digests: dict[str, list[str]] = repo_digests or {}
        self.labels: dict[str, dict[str, str]] = labels or {}
        self.built: list[list[str]] = []
        self.pulled: list[str] = []
        self.tagged: list[tuple[str, str]] = []
        monkeypatch.setattr(images.docker, "inspect_image", self.inspect_image)
        monkeypatch.setattr(
            images.docker, "build", lambda what, argv, df=None: self.built.append(argv)
        )
        monkeypatch.setattr(images.docker, "pull", self.pull)
        monkeypatch.setattr(
            images.docker, "tag", lambda src, dst: self.tagged.append((src, dst))
        )

    def pull(self, name):
        self.pulled.append(name)
        self.present.add(name)

    def inspect_image(self, name):
        if name not in self.present:
            return None
        return {
            "Id": "sha256:1",
            "RepoDigests": self.repo_digests.get(name, []),
            "Config": {"Labels": self.labels.get(name)},
        }


V = pandora.__version__
C = images.compatible_version(V)
# Names of this release's base images a Dockerfile may use, with their variants; the tests
# run them with no image present.
MISSING = [(f"{REPO}:{C}", "debian"), (f"{REPO}:{C}-arch", "arch"), (f"{REPO}:{V}-debian", "debian")]


@pytest.mark.parametrize(("base", "variant"), MISSING)
def test_ensure_base_pulls_a_missing_release_base_and_tags_it(
    tmp_path, monkeypatch, base, variant
):
    p = project_with_dockerfile(tmp_path, f"FROM {base}\nRUN true\n")
    fake = FakeImages(monkeypatch, present=set())
    images.ensure_base(p)
    exact = f"{REPO}:{V}-{variant}"
    assert (fake.pulled, fake.built) == ([exact], [])
    argv = images.base_build_argv(variant)
    others = [argv[i + 1] for i, a in enumerate(argv) if a == "-t" and argv[i + 1] != exact]
    assert fake.tagged == [(exact, t) for t in others]  # the names a build gets


@pytest.mark.parametrize(("base", "variant"), MISSING)
def test_ensure_base_builds_a_missing_release_base_under_images_build(
    tmp_path, monkeypatch, base, variant
):
    p = project_with_dockerfile(tmp_path, f"FROM {base}\nRUN true\n")
    fake = FakeImages(monkeypatch, present=set())
    images.ensure_base(p, build=True)
    assert fake.built == [images.base_build_argv(variant, pull=False)]
    assert (fake.pulled, fake.tagged) == ([], [])


def test_ensure_base_gets_this_release_when_the_compatible_tag_is_older(
    tmp_path, monkeypatch
):
    # an earlier release's image holds <repo>:<C>; this release's own tag decides
    p = project_with_dockerfile(tmp_path, f"FROM {REPO}:{C}\n")
    fake = FakeImages(monkeypatch, present={f"{REPO}:{C}"})
    images.ensure_base(p)
    assert fake.pulled == [f"{REPO}:{V}-debian"]


@pytest.mark.parametrize(
    "dockerfile",
    [
        f"FROM {REPO}:{C}\n",  # this release's image present
        "# a comment\nFROM --platform=linux/amd64 ghcr.io/me/base:2 AS b\n",  # not Pandora's
        "FROM pandora:custom\n",  # not a version: the user's own image
        f"FROM {REPO}:custom\n",
    ],
)
def test_ensure_base_leaves_a_present_or_foreign_base(
    tmp_path, monkeypatch, dockerfile
):
    p = project_with_dockerfile(tmp_path, dockerfile)
    fake = FakeImages(monkeypatch, present={f"{REPO}:{V}-debian"})
    images.ensure_base(p)
    assert (fake.built, fake.pulled) == ([], [])


def test_ensure_base_refuses_a_dockerfile_without_from(tmp_path, monkeypatch):
    p = project_with_dockerfile(tmp_path, f"# FROM {REPO}:0.1\nRUN true\n")
    FakeImages(monkeypatch, present=set())
    with pytest.raises(Error, match="no FROM line"):
        images.ensure_base(p)


OTHER_RELEASES = [f"{REPO}:0.0", f"{REPO}:0.0-arch", f"{REPO}:0.0.9-debian"]
CONTRACT = images.CONTRACT_LABEL


@pytest.mark.parametrize("base", OTHER_RELEASES)
@pytest.mark.parametrize("label", [None, {CONTRACT: "1"}])  # None: 0.1.0, 0.2.0's images
def test_ensure_base_runs_another_releases_base_of_a_supported_contract(
    tmp_path, monkeypatch, base, label
):
    p = project_with_dockerfile(tmp_path, f"FROM {base}\n")
    fake = FakeImages(monkeypatch, present={base}, labels={base: label})
    images.ensure_base(p)
    assert (fake.pulled, fake.built, fake.tagged) == ([], [], [])


@pytest.mark.parametrize("build", [False, True])
def test_ensure_base_pulls_a_missing_other_releases_base_by_its_tag(
    tmp_path, monkeypatch, build
):
    base = f"{REPO}:0.0-arch"
    p = project_with_dockerfile(tmp_path, f"FROM {base}\n")
    fake = FakeImages(monkeypatch, present=set())
    images.ensure_base(p, build=build)  # this release builds only its own base
    assert (fake.pulled, fake.built) == ([base], [])


@pytest.mark.parametrize(
    ("contract", "why"), [("0", "can run"), ("x", "can run"), ("99", "newer Pandora")]
)
def test_ensure_base_refuses_a_contract_this_release_does_not_support(
    tmp_path, monkeypatch, contract, why
):
    base = f"{REPO}:0.0-arch"
    p = project_with_dockerfile(tmp_path, f"FROM {base}\n")
    FakeImages(monkeypatch, present={base}, labels={base: {CONTRACT: contract}})
    with pytest.raises(Error, match=rf"FROM {base} .*{why}.* FROM {REPO}:{C}-arch\b"):
        images.ensure_base(p)


@pytest.mark.parametrize("base", [f"pandora:{C}", "pandora:0.0-arch"])
def test_ensure_base_refuses_a_bare_pandora_base(tmp_path, monkeypatch, base):
    # the names before the registry: bare `pandora:` resolves to docker.io/library
    p = project_with_dockerfile(tmp_path, f"FROM {base}\n")
    FakeImages(monkeypatch, present={base})
    want = f"{REPO}:{C}-arch" if base.endswith("-arch") else f"{REPO}:{C}"
    with pytest.raises(Error, match=rf"FROM {base} .* {want}\b"):
        images.ensure_base(p)


def test_base_images_carry_a_supported_contract_label():
    for variant in images.VARIANTS:
        df = (images.data_dir() / "images" / variant / "Dockerfile").read_text()
        want = f"LABEL {CONTRACT}={max(images.BASE_CONTRACTS)}"
        assert want in df.splitlines()


@pytest.mark.parametrize(("build", "pulled", "built"), [(False, 1, 0), (True, 0, 1)])
def test_ensure_firewall_gets_it_only_when_missing(monkeypatch, build, pulled, built):
    fake = FakeImages(monkeypatch, present=set())
    assert images.ensure_firewall(build=build) == images.FIREWALL_TAG
    assert fake.pulled == [images.FIREWALL_TAG] * pulled
    assert fake.built == [images.firewall_build_argv(pull=False)] * built
    fake.present.add(images.FIREWALL_TAG)
    images.ensure_firewall(build=build)
    assert len(fake.pulled) + len(fake.built) == 1


FW_REPO = images.FIREWALL_TAG.rpartition(":")[0]
PINNED = "sha256:" + "a" * 64


def test_the_packaged_digests_map_tags_to_digests():
    for tag, digest in images.load_digests().items():
        assert tag in (images.FIREWALL_TAG, *images.BASE_TAGS.values())
        assert digest.startswith("sha256:")


@pytest.mark.parametrize("held", [None, [f"{FW_REPO}@sha256:{'b' * 64}"]])
def test_ensure_firewall_pulls_the_pinned_digest_unless_held(monkeypatch, held):
    # held: the local tag's RepoDigests; None: no such local image
    monkeypatch.setattr(images, "DIGESTS", {images.FIREWALL_TAG: PINNED})
    present = set() if held is None else {images.FIREWALL_TAG}
    fake = FakeImages(monkeypatch, present, {images.FIREWALL_TAG: held or []})
    assert images.ensure_firewall() == images.FIREWALL_TAG
    assert fake.pulled == [f"{FW_REPO}@{PINNED}"]
    assert fake.tagged == [(f"{FW_REPO}@{PINNED}", images.FIREWALL_TAG)]


def test_ensure_firewall_keeps_a_local_image_of_the_pinned_digest(monkeypatch):
    monkeypatch.setattr(images, "DIGESTS", {images.FIREWALL_TAG: PINNED})
    held = {images.FIREWALL_TAG: [f"{FW_REPO}@{PINNED}"]}
    fake = FakeImages(monkeypatch, {images.FIREWALL_TAG}, held)
    images.ensure_firewall()
    assert (fake.pulled, fake.built, fake.tagged) == ([], [], [])


def test_ensure_firewall_under_images_build_ignores_the_digest(monkeypatch):
    monkeypatch.setattr(images, "DIGESTS", {images.FIREWALL_TAG: PINNED})
    fake = FakeImages(monkeypatch, {images.FIREWALL_TAG})  # a local build: no RepoDigests
    images.ensure_firewall(build=True)
    assert (fake.pulled, fake.built) == ([], [])


def test_ensure_base_pulls_the_pinned_digest_when_the_from_tag_lacks_it(
    tmp_path, monkeypatch
):
    exact = f"{REPO}:{V}-debian"
    monkeypatch.setattr(images, "DIGESTS", {exact: PINNED})
    p = project_with_dockerfile(tmp_path, f"FROM {REPO}:{C}\n")
    # the exact tag is pinned, the FROM tag (compatible) points elsewhere
    held = {exact: [f"{REPO}@{PINNED}"]}
    fake = FakeImages(monkeypatch, {exact, f"{REPO}:{C}"}, held)
    images.ensure_base(p)
    assert fake.pulled == [f"{REPO}@{PINNED}"]
    assert fake.tagged[0] == (f"{REPO}@{PINNED}", exact)
    assert (exact, f"{REPO}:{C}") in fake.tagged


def test_ensure_base_keeps_a_from_tag_of_the_pinned_digest(tmp_path, monkeypatch):
    exact = f"{REPO}:{V}-debian"
    monkeypatch.setattr(images, "DIGESTS", {exact: PINNED})
    p = project_with_dockerfile(tmp_path, f"FROM {REPO}:{C}\n")
    fake = FakeImages(monkeypatch, {f"{REPO}:{C}"}, {f"{REPO}:{C}": [f"{REPO}@{PINNED}"]})
    images.ensure_base(p)
    assert (fake.pulled, fake.built) == ([], [])


def test_installed_extensions_reads_the_image_and_takes_none_from_an_older_base(
    monkeypatch,
):
    calls = []

    def run(argv):
        calls.append(argv)
        return "podman\n"

    monkeypatch.setattr(images.docker, "run", run)
    assert images.installed_extensions("img") == ("podman",)
    assert calls == [
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", "img",
         "-c", "cat /etc/pandora/extensions 2>/dev/null || true"],
    ]  # fmt: skip


def test_privileged_files_reads_setuid_bits_and_setuid_caps_as_root(monkeypatch):
    calls = []

    def run(argv):
        calls.append(argv)
        return (
            "mode /usr/bin/sudo\n"
            "/usr/bin/newuidmap cap_setuid=ep\n"
            "/usr/bin/newgidmap cap_setgid=ep\n"
            "/opt/newuidmap cap_setuid=ep\n"
            "/usr/bin/ping cap_net_raw=ep\n"
            "/opt/tool cap_net_admin,cap_setgid=ep\n"
            "/opt/my tool = cap_setuid+ep\n"
            "/opt/all =ep\n"
        )

    monkeypatch.setattr(images.docker, "run", run)
    assert images.privileged_files("img") == (
        "/usr/bin/sudo", "/opt/newuidmap", "/opt/tool", "/opt/my tool", "/opt/all",
    )  # fmt: skip
    assert calls == [
        ["docker", "run", "--rm", "--network", "none", "-u", "0", "--entrypoint", "sh",
         "img", "-c", images.PRIVILEGED_SCRIPT],
    ]  # fmt: skip


def test_installed_agents_reads_the_image(monkeypatch):
    calls = []

    def run(argv):
        calls.append(argv)
        return "agy\n"

    monkeypatch.setattr(images.docker, "run", run)
    assert [a.name for a in images.installed_agents("img")] == ["agy"]
    assert calls == [
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "cat",
         "img", "/etc/pandora/agents"],
    ]  # fmt: skip


DATA = Path(__file__).resolve().parent.parent / "src" / "pandora" / "data"
ROOT = DATA.parent.parent.parent


@pytest.mark.parametrize(
    "script",
    [
        *sorted((DATA / "bin").iterdir()),
        DATA / "images" / "firewall" / "pandora-firewall",
    ],
    ids=lambda p: p.name,
)
def test_image_scripts_are_bash(script):
    # every image Pandora builds is Debian or Arch: bash is always there
    assert script.read_text().startswith("#!/bin/bash\n")


@pytest.mark.parametrize("wrapper", ["pandora", "git-remote-pandora"])
def test_host_wrappers_are_bash(wrapper):
    # env: bash isn't at /bin/bash on every host (NixOS)
    assert (ROOT / wrapper).read_text().startswith("#!/usr/bin/env bash\n")


def test_package_installs_both_wrappers():
    # a pip/pipx/uv tool install needs git-remote-pandora too, or `up` refuses
    with open(ROOT / "pyproject.toml", "rb") as f:
        scripts = tomllib.load(f)["project"]["scripts"]
    assert scripts == {
        "pandora": "pandora.cli:main",
        "git-remote-pandora": "pandora.remote:main",
    }


def test_uid_dockerfile_runs_bash():
    text = (DATA / "images" / "uid.Dockerfile").read_text()
    assert 'SHELL ["/bin/bash", "-c"]' in text
