"""Pandora's images: the base images, the project Dockerfile, the `-uid` and firewall images.

Base images: build from `data/`.

Downstream project `.pandora/Dockerfile` seeded at project init, with commented out
ARG/RUN pair per known agent. Version ARG passthrough to agent installer -> Docker cache.

Project image `pandora-<key>` builds from `.pandora/`.

`-uid` image caches user `agent` at host's UID/GID.
"""

import os
from collections.abc import Iterable
from importlib.resources import files
from pathlib import Path

from pandora import Error, agents, docker
from pandora.project import Project

BASE_IDS = (1000, 1000)  # agent's UID/GID in the base images
IMAGE_VERSION = 1  # moves with Pandora's releases; `init` writes FROM its DEFAULT_TAG
BASE_TAGS = {v: f"pandora:{IMAGE_VERSION}-{v}" for v in ("debian", "arch")}
DEFAULT_VARIANT, DEFAULT_TAG = "debian", f"pandora:{IMAGE_VERSION}"
FIREWALL_TAG = f"pandora-fw:{IMAGE_VERSION}"
# WARN: keep --provenance=false while building with BuildKit. On the containerd image store
# its default provenance attestation holds the build time, so every rebuild gets a new image
# ID, and up (which compares IDs) recreates unchanged agents.
BUILD = ["docker", "build", "--provenance=false"]
_VARIANT_OF = {DEFAULT_TAG: DEFAULT_VARIANT} | {t: v for v, t in BASE_TAGS.items()}


def data_dir() -> Path:
    """The package data: the base images' build context."""
    return Path(str(files("pandora") / "data"))


def base_build_argv(variant: str, *, pull: bool = True) -> list[str]:
    """`docker build` of a base image; pull to get the distro's updates."""
    if variant not in BASE_TAGS:
        raise Error(
            f"unknown base image variant {variant!r} (known: {', '.join(BASE_TAGS)})"
        )
    data = data_dir()
    tags = [DEFAULT_TAG] if variant == DEFAULT_VARIANT else []
    tags.append(BASE_TAGS[variant])
    return [
        *BUILD, *(["--pull"] if pull else []),
        *(a for t in tags for a in ("-t", t)),
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


def build_base(variant: str, *, pull: bool = True) -> str:
    """Build a base image; return its explicit tag."""
    docker.build(
        f"base image {BASE_TAGS[variant]}", base_build_argv(variant, pull=pull)
    )
    return BASE_TAGS[variant]


def ensure_base(project: Project) -> None:
    """Build the project Dockerfile's base when it is a missing Pandora base (no pull)."""
    # else docker build would look for it on Docker Hub
    variant = _VARIANT_OF.get(_from_image(project))
    if variant and docker.inspect_image(_from_image(project)) is None:
        build_base(variant, pull=False)


def _from_image(project: Project) -> str:
    """The first FROM's image in the project Dockerfile (flags such as --platform skipped)."""
    dockerfile = project.config_root / ".pandora" / "Dockerfile"
    for line in dockerfile.read_text().splitlines():
        words = line.split()
        if words[:1] and words[0].upper() == "FROM":
            return next((w for w in words[1:] if not w.startswith("--")), "")
    raise Error(f"{dockerfile}: no FROM line")


def installed_agents(image: str) -> tuple[agents.Agent, ...]:
    """The agents installed in image, from its /etc/pandora/agents (pandora-install)."""
    out = docker.run([
        "docker", "run", "--rm", "--network", "none", "--entrypoint", "cat",
        image, "/etc/pandora/agents",
    ])  # fmt: skip
    return tuple(agents.load(name) for name in out.split())


def installed_extensions(image: str) -> tuple[str, ...]:
    """The extensions installed in image, from its /etc/pandora/extensions."""
    # an image from an older base has no such file: it has no extensions
    out = docker.run([
        "docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", image,
        "-c", "cat /etc/pandora/extensions 2>/dev/null || true",
    ])  # fmt: skip
    return tuple(out.split())


def project_dockerfile(base_image: str, enabled: Iterable[str]) -> str:
    """The project Dockerfile `init` writes: FROM base_image, the enabled agents uncommented."""
    enabled = set(enabled)
    for name in enabled:
        agents.load(name)  # refuses an unknown agent
    template = (data_dir() / "project" / "Dockerfile").read_text()
    blocks = "".join(_agent_block(n, n in enabled) for n in agents.names())
    extensions = "".join(f"# RUN pandora-install {n}\n" for n in extension_names())
    return template.format(base_image=base_image, agents=blocks, extensions=extensions)


def extension_names() -> list[str]:
    """The shipped extensions: data/extensions/<name>/install.sh."""
    return sorted(d.name for d in (data_dir() / "extensions").iterdir() if d.is_dir())


def _agent_block(name: str, enabled: bool) -> str:
    """The agent's install line, at its latest release; commented unless enabled."""
    return f"{'' if enabled else '# '}RUN pandora-install {name}:latest\n"


def project_build_argv(project: Project, *, no_cache: bool = False) -> list[str]:
    """`docker build` of the project image from the config root's `.pandora/`."""
    ctx = project.config_root / ".pandora"
    dockerfile = ctx / "Dockerfile"
    if not dockerfile.is_file():
        raise Error(f"no {dockerfile}")
    return [
        *BUILD, *(["--no-cache"] if no_cache else []), "-t", project.image,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        "-f", str(dockerfile), str(ctx),
    ]  # fmt: skip


def build_project(project: Project, *, no_cache: bool = False) -> str:
    """Build the project image, then the `-uid` image when needed; return the image to run."""
    docker.build(
        f"project image {project.image}",
        project_build_argv(project, no_cache=no_cache),
    )
    return build_uid_image(project)


def firewall_build_argv(*, pull: bool = True) -> list[str]:
    """`docker build` of the firewall image from its dir; pull for Debian's updates."""
    context = data_dir() / "images" / "firewall"
    return [
        *BUILD,
        *(["--pull"] if pull else []),
        "-t",
        FIREWALL_TAG,
        str(context),
    ]


def build_firewall(*, pull: bool = True) -> str:
    docker.build(f"firewall image {FIREWALL_TAG}", firewall_build_argv(pull=pull))
    return FIREWALL_TAG


def ensure_firewall() -> str:
    """The firewall image, built first when missing (no pull); return its tag."""
    if docker.inspect_image(FIREWALL_TAG) is None:
        build_firewall(pull=False)
    return FIREWALL_TAG


def host_ids() -> tuple[int, int]:
    return os.getuid(), os.getgid()


def run_image(project: Project, ids: tuple[int, int] | None = None) -> str:
    """The image the agent and helper containers run: the `-uid` image when one is needed."""
    return project.uid_image if _needs_uid_image(ids or host_ids()) else project.image


def uid_build_argv(project: Project, ids: tuple[int, int]) -> list[str] | None:
    """`docker build` of the `-uid` image (Dockerfile on stdin), or None when not needed."""
    if not _needs_uid_image(ids):
        return None
    uid, gid = ids
    return [
        *BUILD, "-t", project.uid_image,
        "--build-arg", f"BASE_IMAGE={project.image}",
        "--build-arg", f"NEW_UID={uid}",
        "--build-arg", f"NEW_GID={gid}",
        "-",
    ]  # fmt: skip


def build_uid_image(project: Project) -> str:
    """Build the `-uid` image when needed (layer cache makes a rebuild cheap); return run_image."""
    argv = uid_build_argv(project, host_ids())
    if argv:
        docker.build(f"-uid image {project.uid_image}", argv, uid_dockerfile())
    return run_image(project)


def _needs_uid_image(ids: tuple[int, int]) -> bool:
    return ids[0] != 0 and ids != BASE_IDS  # root: no change, as devcontainers


def uid_dockerfile() -> str:
    return (data_dir() / "images" / "uid.Dockerfile").read_text()
