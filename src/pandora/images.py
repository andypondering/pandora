"""Pandora's images: getting the base and firewall images, building the project images.

Three layers: a base image; the project image `pandora-<key>`, built from the project's
`.pandora/Dockerfile` with no build args; and, on top, the `-uid` image with user `agent` at
the host's UID/GID. Base and firewall images are pulled by this release's exact version at
the digest it pinned in `data/images/digests.json`, or built from `data/` under
`images.build` (Pandora's developers); a FROM of another release's base runs when its
contract label is one this release supports.
"""

import json
import os
import re
from collections.abc import Iterable
from importlib.resources import files
from pathlib import Path
from typing import NoReturn

from pandora import Error, __version__, agents, docker
from pandora.project import Project

BASE_IDS = (1000, 1000)  # agent's UID/GID in the base images


def compatible_version(release: str) -> str:
    """The SemVer-compatible part of release, as Cargo's caret: `0.Y` in 0.x, else `X`."""
    major, minor = release.split(".")[:2]
    return f"0.{minor}" if major == "0" else major


# NOTE: tags follow Pandora's version: every release tags its images, changed or not, so an
# upgrade never runs a stale local image; users write the compatible tag, moved to each
# release's image. Not an image version of its own (`:1`): that takes a "did it change"
# judgement per release, and leaves stale local images.
COMPATIBLE = compatible_version(__version__)
# OS bases only, not language variants (node, python, ...): a language x version x distro x
# arch matrix adds upkeep, polyglot repos still add runtimes, and .pandora/Dockerfile owns
# toolchains.
VARIANTS = ("debian", "arch")
DEFAULT_VARIANT = "debian"
REGISTRY = "ghcr.io/andypondering"  # release.yml pushes here, and to Docker Hub
BASE_REPO = f"{REGISTRY}/pandora"
# this release's own, by variant
BASE_TAGS = {v: f"{BASE_REPO}:{__version__}-{v}" for v in VARIANTS}
DEFAULT_TAG = f"{BASE_REPO}:{COMPATIBLE}"  # `init` writes FROM it
FIREWALL_TAG = f"{REGISTRY}/pandora-fw:{__version__}"
# The base contract: what Pandora needs from a base (agent 1000:1000, its dirs,
# pandora-origin's protocol, pandora-install and /etc/pandora/*). A FROM of another
# release's base runs when its contract is in BASE_CONTRACTS. Not refusing other releases'
# tags: in 0.x, where a breaking change bumps the minor, each minor would make every project
# edit its Dockerfile, though 0.1.0's base ran unchanged under 0.2.0. Bump the label in
# data/images/*/Dockerfile on an incompatible change, and the range when this release drops
# or adds one.
# Not injecting the contract in -uid to accept arbitrary FROM: pandora-install and agent
# install.sh run earlier in .pandora/Dockerfile and assume agent, glibc, and
# apt-get/pacman; existing project images can run under nested_containers or beside the
# sandbox on Docker.
CONTRACT_LABEL = "io.github.andypondering.pandora.base-contract"
BASE_CONTRACTS = range(1, 2)
UNLABELLED_CONTRACT = "1"  # 0.1.0 and 0.2.0's images carry no label
# bare `pandora:<version>` too, from Dockerfiles that predate the registry: so up refuses it
# naming the tag to write
_VERSION_TAG = re.compile(rf"(?:{re.escape(BASE_REPO)}|pandora):\d+(\.\d+)*(-[a-z]+)?")
# WARN: keep --provenance=false while building with BuildKit. On the containerd image store
# its default provenance attestation holds the build time, so every rebuild gets a new image
# ID, and up (which compares IDs) recreates unchanged agents.
BUILD = ["docker", "build", "--provenance=false"]


def _base_tags(variant: str) -> list[str]:
    """Every tag a variant's build gets: exact and compatible, bare too for the default."""
    suffixes = ["", f"-{variant}"] if variant == DEFAULT_VARIANT else [f"-{variant}"]
    return [f"{BASE_REPO}:{v}{s}" for v in (__version__, COMPATIBLE) for s in suffixes]


_VARIANT_OF = {t: v for v in VARIANTS for t in _base_tags(v)}


def data_dir() -> Path:
    """The package data: the base images' build context."""
    return Path(str(files("pandora") / "data"))


def load_digests() -> dict[str, str]:
    """{exact tag: digest} the release pushed; empty in a source checkout (tags unpinned)."""
    return json.loads((data_dir() / "images" / "digests.json").read_text())


DIGESTS = load_digests()  # release.yml writes the file before it builds the package


def _repo(tag: str) -> str:
    return tag.rpartition(":")[0]


def _usable(name: str, digest: str | None) -> bool:
    """Whether the local image name exists and, given a digest, was pulled at it."""
    data = docker.inspect_image(name)
    if data is None or digest is None:
        return data is not None
    return f"{_repo(name)}@{digest}" in (data.get("RepoDigests") or [])


def _pull(tag: str) -> None:
    """Pull tag, at its pinned digest when the release pinned one (docker checks it)."""
    digest = DIGESTS.get(tag)
    if digest is None:
        docker.pull(tag)
        return
    pinned = f"{_repo(tag)}@{digest}"
    docker.pull(pinned)
    docker.tag(pinned, tag)


def base_build_argv(variant: str, *, pull: bool = True) -> list[str]:
    """`docker build` of a base image; pull to get the distro's updates."""
    if variant not in BASE_TAGS:
        raise Error(
            f"unknown base image variant {variant!r} (known: {', '.join(BASE_TAGS)})"
        )
    data = data_dir()
    return [
        *BUILD, *(["--pull"] if pull else []),
        *(a for t in _base_tags(variant) for a in ("-t", t)),
        "-f", str(data / "images" / variant / "Dockerfile"), str(data),
    ]  # fmt: skip


def build_base(variant: str, *, pull: bool = True) -> str:
    """Build a base image; return its explicit tag."""
    docker.build(
        f"base image {BASE_TAGS[variant]}", base_build_argv(variant, pull=pull)
    )
    return BASE_TAGS[variant]


def pull_base(variant: str) -> None:
    """Pull this release's base image, then give it the names a build gives."""
    exact = BASE_TAGS[variant]
    _pull(exact)
    for t in _base_tags(variant):
        if t != exact:
            docker.tag(exact, t)


def ensure_base(
    project: Project, *, build: bool = False, dockerfile: Path | None = None
) -> None:
    """Get this release's base the project Dockerfile names, when missing or (unless build)
    not at the pinned digest: pulled, or built (no `--pull`) when build. Another release's
    base: pulled when missing, refused unless its contract is supported.

    Call it before building the project image: else docker build would use an older
    release's compatible tag, or pull it."""
    image = _from_image(project, dockerfile=dockerfile)
    variant = _VARIANT_OF.get(image)
    if variant is None:
        _check_other_base(image)
        return
    exact = BASE_TAGS[variant]
    digest = None if build else DIGESTS.get(exact)
    # pinned: the FROM tag itself must hold the digest; unpinned, an older release's image
    # may hold the compatible tag, so this release's exact tag decides
    if _usable(image if digest else exact, digest):
        return
    if build:
        build_base(variant, pull=False)
    else:
        pull_base(variant)


def _check_other_base(image: str) -> None:
    """Refuse a version-shaped base tag this release can't run; any other image is the
    user's own."""
    if not _VERSION_TAG.fullmatch(image):
        return
    if not image.startswith(f"{BASE_REPO}:"):
        _refuse(image)
    data = docker.inspect_image(image)
    if data is None:  # by tag, as docker build would: this release pins only its own
        docker.pull(image)
        data = docker.inspect_image(image) or {}
    labels = (data.get("Config") or {}).get("Labels") or {}
    contract = labels.get(CONTRACT_LABEL, UNLABELLED_CONTRACT)
    if contract.isdigit() and int(contract) in BASE_CONTRACTS:
        return
    _refuse(image, newer=contract.isdigit() and int(contract) > BASE_CONTRACTS[-1])


def _refuse(image: str, *, newer: bool = False) -> NoReturn:
    """Refuse FROM image, naming this release's tag of its variant to write instead."""
    suffix = image.rpartition(":")[2].partition("-")[2]
    want = DEFAULT_TAG + (f"-{suffix}" if suffix in VARIANTS[1:] else "")
    why = (
        f"needs a newer Pandora than {__version__}: upgrade Pandora, or"
        if newer
        else f"is not a base image Pandora {__version__} can run:"
    )
    raise Error(
        f"FROM {image} {why} edit .pandora/Dockerfile to FROM {want} (docs/reference/images.md)"
    )


def _from_image(project: Project, *, dockerfile: Path | None = None) -> str:
    """The first FROM's image in the project Dockerfile (flags such as --platform skipped)."""
    df = dockerfile or project.config_root / ".pandora" / "Dockerfile"
    if not df.is_file():
        raise Error(f"no {df}")
    for line in df.read_text().splitlines():
        words = line.split()
        if words[:1] and words[0].upper() == "FROM":
            return next((w for w in words[1:] if not w.startswith("--")), "")
    raise Error(f"{df}: no FROM line")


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


# Lists setuid/setgid files, then every file cap; GNU find (both base images).
# nested_containers (no no-new-privileges) refuses an image with any: they have no valid use,
# as setuid never works in the default mode either. Not stripping them in a last layer: that
# would be silent.
PRIVILEGED_SCRIPT = (
    "find / -xdev -type f -perm /6000 -printf 'mode %p\\n'"
    " && find / -xdev -type f -exec getcap {} +"
)
# nested_containers' own: the podman extension gives them their file caps; exact paths, so a
# copy elsewhere is still reported (Debian and Arch both install them here)
ID_MAPPERS = ("/usr/bin/newuidmap", "/usr/bin/newgidmap")


def privileged_files(image: str) -> tuple[str, ...]:
    """Files in image that would raise the agent to uid 0 without no-new-privileges: setuid
    or setgid bits, cap_setuid/cap_setgid (the bounding set clips any other file cap)."""
    out = docker.run([
        "docker", "run", "--rm", "--network", "none", "-u", "0", "--entrypoint", "sh",
        image, "-c", PRIVILEGED_SCRIPT,
    ])  # fmt: skip
    return tuple(path for line in out.splitlines() if (path := _privileged(line)))


def _privileged(line: str) -> str | None:
    """The path of a PRIVILEGED_SCRIPT line that raises privileges, else None."""
    if line.startswith("mode "):
        return line.removeprefix("mode ")
    # getcap: `path caps`; older libcap: `path = caps`; all caps: `path =ep`
    path, _, caps = line.rpartition(" ")
    path = path.removesuffix(" =")
    if not path or path in ID_MAPPERS:
        return None
    every = caps.startswith("=")
    return path if every or "cap_setuid" in caps or "cap_setgid" in caps else None


def project_dockerfile(base_image: str, enabled: Iterable[str]) -> str:
    """The project Dockerfile `init` writes: FROM base_image, a `RUN pandora-install
    <name>:latest` line per known agent (commented unless enabled) and a commented line per
    extension. Refuses an unknown enabled agent."""
    enabled = set(enabled)
    for name in enabled:
        agents.load(name)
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


def project_build_argv(
    project: Project, *, no_cache: bool = False, dockerfile: Path | None = None
) -> list[str]:
    """`docker build` of the project image from the config root's `.pandora/`."""
    pandora_dir = project.config_root / ".pandora"
    df = dockerfile or pandora_dir / "Dockerfile"
    if not df.is_file():
        raise Error(f"no {df}")
    ctx = pandora_dir if pandora_dir.is_dir() else df.parent
    return [
        *BUILD, *(["--no-cache"] if no_cache else []), "-t", project.image,
        "--label", f"{docker.PROJECT_LABEL}={project.main_worktree}",
        *docker.instance_label(project.instance),
        "-f", str(df), str(ctx),
    ]  # fmt: skip


def build_project(
    project: Project, *, no_cache: bool = False, dockerfile: Path | None = None
) -> str:
    """Build the project image, then the `-uid` image when needed; return the image to run."""
    docker.build(
        f"project image {project.image}",
        project_build_argv(project, no_cache=no_cache, dockerfile=dockerfile),
    )
    return build_uid_image(project)


def firewall_build_argv(*, pull: bool = True) -> list[str]:
    """`docker build` of the firewall image from its dir; pull for Debian's updates."""
    context = data_dir() / "images" / "firewall"
    return [*BUILD, *(["--pull"] if pull else []), "-t", FIREWALL_TAG, str(context)]


def build_firewall(*, pull: bool = True) -> str:
    """Build the firewall image; return its tag."""
    docker.build(f"firewall image {FIREWALL_TAG}", firewall_build_argv(pull=pull))
    return FIREWALL_TAG


def ensure_firewall(*, build: bool = False) -> str:
    """The firewall image, pulled first when missing or (unless build) not at the pinned
    digest; built, no `--pull`, when build. Return its tag."""
    if _usable(FIREWALL_TAG, None if build else DIGESTS.get(FIREWALL_TAG)):
        return FIREWALL_TAG
    if build:
        build_firewall(pull=False)
    else:
        _pull(FIREWALL_TAG)
    return FIREWALL_TAG


def host_ids() -> tuple[int, int]:
    """The host user's (UID, GID)."""
    return os.getuid(), os.getgid()


def run_image(project: Project, ids: tuple[int, int] | None = None) -> str:
    """The image the agent and helper containers run: the `-uid` image when one is needed."""
    return project.uid_image if _needs_uid_image(ids or host_ids()) else project.image


def uid_build_argv(project: Project, ids: tuple[int, int]) -> list[str] | None:
    """`docker build` of the `-uid` image (Dockerfile on stdin), or None when not needed."""
    # Not build args in the project image: its committed Dockerfile holds nothing
    # machine-specific; the `-uid` image is built on each machine (as dev containers'
    # updateRemoteUserUID).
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
    """The `-uid` image's Dockerfile, for uid_build_argv's stdin."""
    return (data_dir() / "images" / "uid.Dockerfile").read_text()
