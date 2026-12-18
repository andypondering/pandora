"""Docker smoke tests for the base images, per variant: user, tools, agents, no sudo.

Installer-logic tests (refusals, tampered downloads) run on the default variant only.
"""

import base64
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from pandora import images

pytestmark = pytest.mark.docker

VARIANTS = tuple(images.BASE_TAGS)
SAFE = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]  # as the agent's


def run(
    image: str, *cmd: str, opts: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    """`docker run --rm` of `cmd` in `image` with `opts`; doesn't check its exit code."""
    return subprocess.run(
        ["docker", "run", "--rm", *opts, image, *cmd],
        check=False, capture_output=True, text=True,
    )  # fmt: skip


def out(image: str, *cmd: str, opts: tuple[str, ...] = ()) -> str:
    """As run, which must succeed: its stdout, stripped."""
    r = run(image, *cmd, opts=opts)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def image_id(tag: str) -> str:
    """The image ID of local image `tag`."""
    return subprocess.run(
        ["docker", "image", "inspect", "-f", "{{.Id}}", tag],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip


@pytest.fixture(scope="session", params=VARIANTS)
def base(request) -> str:
    """Each base image, built with --pull (fetches the distro); conftest drops all but the
    default distro without --distros."""
    return images.build_base(request.param)


@pytest.fixture(scope="session")
def with_agy(base):
    """The base image plus agy (from its release manifest), installed twice, bare and as
    agy:latest (the record keeps one line); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-agy"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "-"],
        input=f"FROM {base}\n"
        "RUN pandora-install agy && pandora-install agy:latest\n",
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


@pytest.fixture(scope="session")
def with_podman(base):
    """The base image plus the podman extension (the distro's packages); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-podman"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "-"],
        input=f"FROM {base}\nRUN pandora-install podman\n",
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


@pytest.fixture(scope="session")
def with_claude(base):
    """The base image plus claude: `latest` (bare), then pinned to the current `stable`
    release (the last install wins); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-claude"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "--build-arg", f"STABLE={stable()}", "-"],
        input=f"FROM {base}\nARG STABLE\n"
        "RUN pandora-install claude && pandora-install claude:$STABLE\n",
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


@pytest.fixture(scope="session")
def with_codex(base, tmp_path_factory):
    """The base image plus codex: `latest` (bare), then pinned to CODEX_PINNED (the last
    install wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-codex"
    ctx = tmp_path_factory.mktemp("codex")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install codex && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install codex:{CODEX_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


CODEX_PINNED = "0.176.1"  # an older release with a package (from 0.175)


@pytest.fixture(scope="session")
def with_opencode(base, tmp_path_factory):
    """The base image plus opencode: `latest` (bare), then pinned to OPENCODE_PINNED (the
    last install wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-opencode"
    ctx = tmp_path_factory.mktemp("opencode")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install opencode && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install opencode:{OPENCODE_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


OPENCODE_PINNED = "2.4.6"  # an older release, in tests/data/opencode-releases


@pytest.fixture(scope="session")
def with_copilot(base, tmp_path_factory):
    """The base image plus copilot: `latest` (bare), then pinned to COPILOT_PINNED (the last
    install wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-copilot"
    ctx = tmp_path_factory.mktemp("copilot")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install copilot && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install copilot:{COPILOT_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


COPILOT_PINNED = "1.0.124"  # an older release, in tests/data/copilot-releases
PKG = "/usr/local/lib/copilot/pkg"  # copilot's package, unpacked at build


@pytest.fixture(scope="session")
def with_qwen(base, tmp_path_factory):
    """The base image plus qwen: `latest` (bare), then pinned to QWEN_PINNED (the last
    install wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-qwen"
    ctx = tmp_path_factory.mktemp("qwen")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install qwen && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install qwen:{QWEN_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


QWEN_PINNED = "0.29.9"  # an older release, in tests/data/qwen-releases


@pytest.fixture(scope="session")
def with_kimi(base, tmp_path_factory):
    """The base image plus kimi: `latest` (bare), then pinned to KIMI_PINNED (the last install
    wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-kimi"
    ctx = tmp_path_factory.mktemp("kimi")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install kimi && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install kimi:{KIMI_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


KIMI_PINNED = "2.9.1"  # an older release, in tests/data/kimi-releases


@pytest.fixture(scope="session")
def with_pi(base, tmp_path_factory):
    """The base image plus pi: `latest` (bare), then pinned to PI_PINNED (the last install
    wins; its release metadata from FAKE_CURL); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-pi"
    ctx = tmp_path_factory.mktemp("pi")
    (ctx / "fake.sh").write_text(FAKE_CURL)
    (ctx / "Dockerfile").write_text(
        f"FROM {base}\nCOPY fake.sh /tmp/fake.sh\n"
        "RUN pandora-install pi && bash -c '. /tmp/fake.sh && "
        f"PATH=/tmp/bin:$PATH pandora-install pi:{PI_PINNED}' "
        "&& rm -rf /tmp/fake.sh /tmp/bin /tmp/releases\n"
    )
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ctx)],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


PI_PINNED = "1.9.1"  # an older release, in tests/data/pi-releases
PI_LIB = "/usr/local/lib/pi"  # pi's binary and the files it reads beside it


def stable() -> str:
    """claude's current `stable` release, from its release server."""
    return subprocess.run(
        ["curl", "-fsSL", f"{CLAUDE_RELEASES}/stable"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


CLAUDE_RELEASES = "https://downloads.claude.ai/claude-code-releases"
# codex's, opencode's, copilot's, kimi's, pi's and qwen's release metadata from GitHub's
# API, trimmed to what install.sh reads: tests other than the `latest` installs spare the
# API's rate limit (60 calls an hour per IP).
RELEASES = Path(__file__).parent / "data"


def releases_script() -> str:
    """Shell writing tests/data/<agent>-releases/*.json to /tmp/releases/<agent>/, for the
    fake curl."""
    files = [
        f"mkdir -p /tmp/releases/{d.name.removesuffix('-releases')}\n"
        f"cat > /tmp/releases/{d.name.removesuffix('-releases')}/{p.name} <<'JSON'\n"
        f"{p.read_text()}JSON\n"
        for d in sorted(RELEASES.glob("*-releases"))
        for p in sorted(d.glob("*.json"))
    ]
    return "".join(files)


FAKE_RELEASE = "9.9.9"  # a codex release made up by the test: installs with no download


def fake_release_script() -> str:
    """Shell writing a self-consistent codex release FAKE_RELEASE to /tmp/releases/codex:
    its API metadata, checksum list, package and (unchecked) signature per Linux target."""
    pkg = io.BytesIO()
    with tarfile.open(fileobj=pkg, mode="w:gz") as tar:
        for name, data in [
            ("codex-package.json", json.dumps({"version": FAKE_RELEASE}).encode()),
            ("bin/codex", b"#!/bin/sh\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    names = [f"codex-package-{t}-unknown-linux-musl.tar.gz" for t in ("x86_64", "aarch64")]
    sha = hashlib.sha256(pkg.getvalue()).hexdigest()
    sums = "".join(f"{sha}  {n}\n" for n in names).encode()
    digest = "sha256:" + hashlib.sha256(sums).hexdigest()
    assets = [{"name": "codex-package_SHA256SUMS", "digest": digest}]
    assets += [{"name": f"{n}.sigstore"} for n in names]
    meta = {"tag_name": f"rust-v{FAKE_RELEASE}", "assets": assets}
    d = f"/tmp/releases/codex/rust-v{FAKE_RELEASE}"
    files = {f"/tmp/releases/codex/{FAKE_RELEASE}.json": json.dumps(meta).encode(),
             f"{d}/codex-package_SHA256SUMS": sums}  # fmt: skip
    for n in names:
        files |= {f"{d}/{n}": pkg.getvalue(), f"{d}/{n}.sigstore": b"{}"}
    return f"mkdir -p {d}\n" + "".join(
        f"echo {base64.b64encode(data).decode()} | base64 -d > {path}\n"
        for path, data in files.items()
    )


# A curl ahead of the real one: codex's, opencode's, copilot's, kimi's, pi's and qwen's API
# calls for a tagged release get /tmp/releases' copy (404 when none), and TAMPER=ratelimit a
# refusal; codex's downloads come
# from there when it has them (FAKE_RELEASE). TAMPER=manifest edits claude's downloaded
# manifest (its signature no longer matches), TAMPER=binary serves a fake claude binary (not
# its checksum); for codex, TAMPER=sums edits the checksum list, TAMPER=package serves a fake
# package, TAMPER=signature serves the signature of another release's package (another signer
# tag too); for opencode, TAMPER=ocsums edits the checksum list, TAMPER=ocpackage serves a
# fake tarball; for copilot, TAMPER=cpsums and TAMPER=cppackage do the same; for kimi,
# TAMPER=kmpackage; for pi, TAMPER=pisums and TAMPER=pipackage; for qwen, TAMPER=qwsums and
# TAMPER=qwpackage.
FAKE_CURL = releases_script() + fake_release_script() + r"""mkdir -p /tmp/bin && cat > /tmp/bin/curl <<'EOF'
#!/bin/bash
out=$3 url=$4
case "$TAMPER:$url" in
ratelimit:https://api.github.com/*) echo '{"message":"API rate limit exceeded"}' > "$out"; printf 403 ;;
*:https://api.github.com/repos/openai/codex/releases/tags/rust-v*)
  f=/tmp/releases/codex/${url##*/rust-v}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
*:https://api.github.com/repos/anomalyco/opencode/releases/tags/v*)
  f=/tmp/releases/opencode/${url##*/v}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
*:https://api.github.com/repos/MoonshotAI/kimi-code/releases/tags/*)
  f=/tmp/releases/kimi/${url##*%40}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
*:https://api.github.com/repos/earendil-works/pi/releases/tags/v*)
  f=/tmp/releases/pi/${url##*/v}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
*:https://api.github.com/repos/QwenLM/qwen-code/releases/tags/v*)
  f=/tmp/releases/qwen/${url##*/v}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
*:https://api.github.com/repos/github/copilot-cli/releases/tags/v*)
  f=/tmp/releases/copilot/${url##*/v}.json
  if [ -e "$f" ]; then cp "$f" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
manifest:*/manifest.json) /usr/bin/curl "$@" && sed -i 's/"buildDate"/"buildDatE"/' "$out" ;;
binary:*/claude) echo fake > "$out" ;;
sums:*/codex-package_SHA256SUMS) /usr/bin/curl "$@" && echo extra >> "$out" ;;
package:*/codex-package-*.tar.gz) echo fake > "$out" ;;
signature:*.sigstore) exec /usr/bin/curl -fsSL -o "$out" "$(sed 's#/rust-v[^/]*/#/rust-v0.175.0/#' <<< "$url")" ;;
*:https://github.com/openai/codex/releases/download/*)
  f=/tmp/releases/codex/${url#*/download/}
  if [ -e "$f" ]; then exec cp "$f" "$out"; fi; exec /usr/bin/curl "$@" ;;
ocsums:*/opencode/*/SHA256SUMS) /usr/bin/curl "$@" && echo extra >> "$out" ;;
ocpackage:*/opencode-linux-*.tar.gz) echo fake > "$out" ;;
cpsums:*/copilot-cli/*/SHA256SUMS.txt) /usr/bin/curl "$@" && echo extra >> "$out" ;;
cppackage:*/copilot-linux*.tar.gz) echo fake > "$out" ;;
kmpackage:*/kimi-code-linux-*.tar.gz) echo fake > "$out" ;;
pisums:*/earendil-works/pi/*/SHA256SUMS) /usr/bin/curl "$@" && echo extra >> "$out" ;;
pipackage:*/pi-linux-*.tar.gz) echo fake > "$out" ;;
qwsums:*/qwen-code/*/SHA256SUMS) /usr/bin/curl "$@" && echo extra >> "$out" ;;
qwpackage:*/qwen-code-linux-*.tar.gz) echo fake > "$out" ;;
*) exec /usr/bin/curl "$@" ;;
esac
EOF
chmod +x /tmp/bin/curl
"""


def test_agent_user_and_workspaces(base):
    assert out(base, "id", "-un", opts=("-u", "agent")) == "agent"
    assert out(base, "bash", "-c", "id -u agent; id -g agent") == "1000\n1000"
    assert (
        out(base, "stat", "-c", "%U:%G", "/workspaces", "/home/agent").split()
        == ["agent:agent"] * 2
    )


def test_default_tag_is_debian(base):
    if base != images.BASE_TAGS[images.DEFAULT_VARIANT]:
        pytest.skip("only the default variant carries the bare tag")
    assert image_id(base) == image_id(images.DEFAULT_TAG)


def test_tools(base):
    out(base, "git", "--version")
    tools = "curl jq less man vim nano dig pdftotext ip ps unzip gpg sha512sum tar"
    tools += " socat ssh ssh-keygen ssh-add"
    out(base, "bash", "-c", f"for t in {tools}; do command -v $t || exit 1; done")
    assert out(base, "bash", "-c", "ls /usr/share/man/man1 | grep -c '^git'") != "0"


NO_SESSION = (
    "pandora-origin: origin (the user's repo) is reachable only during a `pandora`"
    " session; to get the user's latest, ask them to run `git push pandora`"
)
# A dead session's socket: its listener killed, the file left behind.
STALE_SOCKET = """mkdir -p /run/pandora
socat UNIX-LISTEN:/run/pandora/9.sock /dev/null & pid=$!
until [ -S /run/pandora/9.sock ]; do sleep 0.1; done
kill -9 $pid
"""
# The outbox's post-receive hook runs in the outbox.
IN_OUTBOX = "mkdir -p /var/lib/pandora/outbox/proj.git && cd /var/lib/pandora/outbox/proj.git\n"
# A live session socket served by a stand-in for Pandora's proxy, a stale socket newer than
# it, and a clone whose origin goes through pandora-origin. The 5 MB file makes the pack
# span many pipe and socket buffers.
FAKE_SESSION = (
    """set -e
git config --global user.name t && git config --global user.email t@example.com
git init -q -b main /srv/repo && cd /srv/repo
head -c 5000000 /dev/urandom > big && git add big && git commit -q -m first
cat > /tmp/serve <<'END'
#!/bin/sh
read -r req
case $req in
"upload-pack proj") exec git upload-pack --strict /srv/repo/.git ;;
"published proj") echo published >> /tmp/published ;;
esac
END
chmod +x /tmp/serve
mkdir -p /run/pandora
socat UNIX-LISTEN:/run/pandora/1.sock,fork EXEC:/tmp/serve &
until [ -S /run/pandora/1.sock ]; do sleep 0.1; done
"""
    + STALE_SOCKET
    + """git init -q /tmp/clone && cd /tmp/clone
git remote add origin /pandora/origin/proj
git config remote.origin.uploadpack 'pandora-origin upload-pack'
"""
)


def test_origin_script(base):
    stat = out(base, "stat", "-c", "%U %a", "/usr/local/bin/pandora-origin")
    assert stat == "root 755"


@pytest.mark.parametrize("setup", ["", STALE_SOCKET], ids=["no-socket", "stale"])
def test_origin_upload_pack_needs_a_session(base, setup):
    r = run(base, "sh", "-c", setup + "pandora-origin upload-pack /pandora/origin/proj")
    assert r.returncode == 1
    assert NO_SESSION in r.stderr


def test_origin_published_without_session_only_warns(base):
    r = run(base, "sh", "-c", STALE_SOCKET + IN_OUTBOX + "pandora-origin published")
    assert r.returncode == 0  # from post-receive: the push itself already succeeded
    assert "pandora-origin: warning: no `pandora` session" in r.stderr


def test_origin_fetches_through_the_session(base):
    script = FAKE_SESSION + "git fetch -q origin && git log --format=%s origin/main\n"
    assert out(base, "sh", "-c", script) == "first"


def test_origin_fetch_fails_fast_when_the_session_drops_it(base):
    # the session closes without serving: git must see EOF, not wait for pandora-origin
    script = FAKE_SESSION + (
        "printf '#!/bin/sh\\nexit 1\\n' > /tmp/serve\n"
        "rc=0; timeout 30 git fetch -q origin || rc=$?; echo $rc\n"
    )
    assert out(base, "sh", "-c", script) not in ("0", "124")  # 124: timed out


def test_origin_published_signals_the_session(base):
    script = FAKE_SESSION + IN_OUTBOX + (
        "pandora-origin published\n"
        "for i in $(seq 50); do [ -s /tmp/published ] && break; sleep 0.1; done\n"
        "cat /tmp/published\n"
    )
    assert out(base, "sh", "-c", script) == "published"


@pytest.mark.parametrize(
    "request_",
    [
        "pandora-origin receive-pack /pandora/origin/proj",
        "pandora-origin upload-pack /pandora/origin",  # no DEST
        "pandora-origin upload-pack /elsewhere/proj",
        "cd /tmp && pandora-origin published",  # not in an outbox
    ],
)
def test_origin_refuses_other_requests(base, request_):
    r = run(base, "sh", "-c", request_)
    assert r.returncode == 2
    assert "usage: pandora-origin upload-pack /pandora/origin/DEST" in r.stderr


def test_outbox_dir_is_owned_by_agent(base):
    assert out(base, "stat", "-c", "%U", "/var/lib/pandora/outbox") == "agent"


def test_tz_unset_is_utc_and_machine_tz_works(base):
    assert out(base, "date", "+%Z") == "UTC"
    assert out(base, "date", "+%Z", opts=("-e", "TZ=Europe/Berlin")) in ("CET", "CEST")


def test_no_sudo(base):
    assert run(base, "bash", "-c", "command -v sudo").returncode != 0


def test_agents_runtime_data_stays_out(base):
    files = out(base, "find", "/opt/pandora/agents", "-type", "f").split()
    assert sorted(files) == [
        "/opt/pandora/agents/agy/install.sh",
        "/opt/pandora/agents/claude/install.sh",
        "/opt/pandora/agents/codex/install.sh",
        "/opt/pandora/agents/copilot/install.sh",
        "/opt/pandora/agents/kimi/install.sh",
        "/opt/pandora/agents/opencode/install.sh",
        "/opt/pandora/agents/pi/install.sh",
        "/opt/pandora/agents/qwen/install.sh",
    ]
    assert out(base, "cat", "/etc/pandora/agents") == ""
    files = out(base, "find", "/opt/pandora/extensions", "-type", "f").split()
    assert files == ["/opt/pandora/extensions/podman/install.sh"]
    assert out(base, "cat", "/etc/pandora/extensions") == ""


@pytest.mark.parametrize("spec", ["nope", "nope:1.2.3"])
def test_install_agent_refuses_unknown(default_base, spec):
    r = run(default_base, "pandora-install", spec)
    assert r.returncode == 1
    assert "unknown name 'nope'" in r.stderr


def test_install_agent_refuses_an_empty_version(default_base):
    r = run(default_base, "pandora-install", "agy:")
    assert r.returncode == 2
    assert "empty version in 'agy:'" in r.stderr


def test_install_agent_takes_one_argument(default_base):
    r = run(default_base, "pandora-install", "agy", "latest")
    assert r.returncode == 2
    assert "usage: pandora-install <name>[:<version>]" in r.stderr


def test_podman_installed(with_podman):
    opts = ("-u", "agent", *SAFE)
    for cmd in (["podman", "--version"], ["docker", "--version"], ["docker-compose", "version"],
                ["nft", "--version"]):  # nft: netavark's, for Compose networks
        out(with_podman, *cmd, opts=opts)
    assert out(with_podman, "cat", "/etc/pandora/extensions") == "podman"
    assert out(with_podman, "cat", "/etc/pandora/agents") == ""
    assert out(with_podman, "grep", "^agent:", "/etc/subuid") == "agent:100000:65536"
    assert out(with_podman, "grep", "^agent:", "/etc/subgid") == "agent:100000:65536"
    storage = "/home/agent/.local/share/containers"  # containers.CONTAINERS_STORAGE
    assert out(with_podman, "stat", "-c", "%U:%G", storage) == "agent:agent"


def test_podman_id_maps_have_file_caps_not_setuid(with_podman):
    script = "for f in newuidmap newgidmap; do p=$(command -v $f); stat -c %A $p; getcap $p; done"
    lines = out(with_podman, "bash", "-c", script).splitlines()
    assert [ln[3] for ln in lines[::2]] == ["x", "x"]  # no s in the owner's execute bit
    assert "cap_setuid=ep" in lines[1] and "cap_setgid=ep" in lines[3]


def test_no_setuid_or_setgid_programs(base):
    assert out(base, "find", "/", "-xdev", "-type", "f", "-perm", "/6000") == ""


def test_podman_leaves_no_setuid_or_setgid_programs(with_podman):
    assert out(with_podman, "find", "/", "-xdev", "-type", "f", "-perm", "/6000") == ""


def test_privileged_files_finds_what_build_steps_add(with_podman):
    assert images.privileged_files(with_podman) == ()
    tag = f"{with_podman}-privileged"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "-"],
        input=f"FROM {with_podman}\n"
        "RUN chmod u+s /usr/bin/env && setcap cap_setgid=ep /usr/bin/id "
        "&& setcap cap_net_raw=ep /usr/bin/cat\n",  # net_raw: clipped, not reported
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    try:
        assert images.privileged_files(tag) == ("/usr/bin/env", "/usr/bin/id")
    finally:
        subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


def test_podman_refuses_a_version(default_base):
    r = run(default_base, "pandora-install", "podman:5")
    assert r.returncode == 1
    assert "takes no version" in r.stderr


@pytest.mark.agents
def test_agy_installed(with_agy):
    opts = ("-u", "agent", "-e", "AGY_CLI_DISABLE_AUTO_UPDATE=true", *SAFE)
    out(with_agy, "agy", "--version", opts=opts)
    assert out(with_agy, "stat", "-c", "%U %a", "/usr/local/bin/agy") == "root 755"
    assert out(with_agy, "cat", "/etc/pandora/agents") == "agy"
    owners = out(with_agy, "stat", "-c", "%U", "/home/agent/.gemini",
                 "/home/agent/.config/antigravity")  # fmt: skip
    assert owners.split() == ["agent", "agent"]


@pytest.mark.agents
def test_agy_update_cannot_replace_binary(with_agy):
    # updater left on: the root-owned binary alone must stop it
    opts = ("-u", "agent", "-e", "AGY_CLI_DISABLE_AUTO_UPDATE=false", *SAFE)
    script = "sha512sum /usr/local/bin/agy; timeout 60 agy update >&2; sha512sum /usr/local/bin/agy"
    before, after = out(with_agy, "sh", "-c", script, opts=opts).splitlines()
    assert before == after


@pytest.mark.agents
def test_claude_installed(with_claude):
    opts = ("-u", "agent", "-e", "DISABLE_AUTOUPDATER=1", *SAFE)
    version = out(with_claude, "claude", "--version", opts=opts)
    assert version.split()[0] == stable()  # the pinned install replaced latest
    assert (
        out(with_claude, "stat", "-c", "%U %a", "/usr/local/bin/claude") == "root 755"
    )
    assert out(with_claude, "cat", "/etc/pandora/agents") == "claude"
    assert out(with_claude, "stat", "-c", "%U", "/home/agent/.claude") == "agent"


def test_claude_refuses_a_missing_release(default_base):
    r = run(default_base, "pandora-install", "claude:0.0.1")
    assert r.returncode != 0
    assert "claude: no release 0.0.1" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [("manifest", "bad signature"), ("binary", "checksum mismatch")],
)
def test_claude_refuses_a_tampered_download(default_base, tamper, message):
    script = FAKE_CURL + (
        "PATH=/tmp/bin:$PATH pandora-install claude:stable; s=$?\n"
        "[ ! -e /usr/local/bin/claude ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    r = run(default_base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))
    assert r.returncode != 0
    assert f"claude: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_codex_installed(with_codex):
    version = out(with_codex, "codex", "--version", opts=("-u", "agent", *SAFE))
    assert version == f"codex-cli {CODEX_PINNED}"  # the pinned install replaced latest
    assert out(with_codex, "readlink", "-f", "/usr/local/bin/codex") == (
        "/usr/local/lib/codex/bin/codex"
    )
    owners = out(with_codex, "find", "/usr/local/lib/codex",
                 "-not", "-type", "l", "-printf", "%u %m\\n")  # fmt: skip
    assert {line.split()[0] for line in owners.splitlines()} == {"root"}
    assert all(not int(line.split()[1][-1]) & 2 for line in owners.splitlines())
    # empty, agent-owned: a user's link to their config.toml goes there
    assert out(with_codex, "stat", "-c", "%U", "/etc/codex") == "agent"
    assert out(with_codex, "ls", "-A", "/etc/codex") == ""
    assert out(with_codex, "cat", "/etc/pandora/agents") == "codex"
    assert out(with_codex, "stat", "-c", "%U", "/home/agent/.codex") == "agent"
    # cosign checked the signature at build and left nothing behind
    gone = "! command -v cosign && [ ! -e /root/.sigstore ] && echo gone"
    assert out(with_codex, "bash", "-c", gone) == "gone"


# A cosign already on PATH, which install.sh uses and keeps: it records its args.
FAKE_COSIGN = r"""mkdir -p /tmp/bin && cat > /tmp/bin/cosign <<'EOF'
#!/bin/bash
printf '%s\n' "$@" > /tmp/cosign.args
EOF
chmod +x /tmp/bin/cosign
"""


def test_codex_checks_the_exact_signer_and_keeps_a_cosign_on_path(default_base):
    script = FAKE_CURL + FAKE_COSIGN + (
        f"PATH=/tmp/bin:$PATH pandora-install codex:{FAKE_RELEASE} >&2\n"
        "cat /tmp/cosign.args; PATH=/tmp/bin:$PATH command -v cosign\n"
    )
    *args, path = out(default_base, "bash", "-c", script).splitlines()
    workflow = "https://github.com/openai/codex/.github/workflows/rust-release.yml"
    assert args[:2] == ["verify-blob", "--bundle"]
    assert args[2].endswith("/codex-package.tar.gz.sigstore")
    assert args[3:] == [
        "--certificate-identity", f"{workflow}@refs/tags/rust-v{FAKE_RELEASE}",
        "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com",
        args[2].removesuffix(".sigstore"),
    ]  # fmt: skip
    assert path == "/tmp/bin/cosign"


def codex_with_fake_curl(
    base: str, spec: str, tamper: str = ""
) -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`."""
    script = FAKE_CURL + f"PATH=/tmp/bin:$PATH pandora-install {spec}\n"
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_codex_refuses_a_release_with_no_signature(default_base):
    r = codex_with_fake_curl(default_base, "codex:0.154.0")
    assert r.returncode != 0
    assert "codex: no signature for 0.154.0 (signed from 0.155.0)" in r.stderr


def test_codex_refuses_a_missing_release(default_base):
    r = codex_with_fake_curl(default_base, "codex:0.0.1")
    assert r.returncode != 0
    assert "codex: no release 0.0.1" in r.stderr


def test_codex_tells_a_refusal_from_a_missing_release(default_base):
    r = codex_with_fake_curl(default_base, f"codex:{CODEX_PINNED}", tamper="ratelimit")
    assert r.returncode != 0
    assert "codex: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("sums", "checksum mismatch for the 0.176.1 checksum list"),
        ("package", "checksum mismatch for 0.176.1"),
        pytest.param("signature", "signature check failed for 0.176.1",
                     marks=pytest.mark.agents),  # downloads the package
    ],
)  # fmt: skip
def test_codex_refuses_a_tampered_download(default_base, tamper, message):
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install codex:{CODEX_PINNED}; s=$?\n"
        "[ ! -e /usr/local/bin/codex ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    r = run(default_base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))
    assert r.returncode != 0
    assert f"codex: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_opencode_installed(with_opencode):
    version = out(with_opencode, "opencode", "--version", opts=("-u", "agent", *SAFE))
    assert version == f"opencode v{OPENCODE_PINNED}"  # the pinned install replaced latest
    assert out(with_opencode, "stat", "-c", "%U %a", "/usr/local/bin/opencode") == "root 755"
    assert out(with_opencode, "cat", "/etc/pandora/agents") == "opencode"
    dirs = [f"/home/agent/{d}" for d in (
        ".config", ".config/opencode", ".local", ".local/share", ".local/share/opencode",
        ".local/state", ".local/state/opencode",
    )]  # fmt: skip
    assert out(with_opencode, "stat", "-c", "%U", *dirs).split() == ["agent"] * len(dirs)


def opencode_with_fake_curl(
    base: str, spec: str, tamper: str = ""
) -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`; stderr
    ends with INSTALLED if the agent's binary is there afterwards."""
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install {spec}; s=$?\n"
        "[ ! -e /usr/local/bin/opencode ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_opencode_refuses_a_missing_release(default_base):
    r = opencode_with_fake_curl(default_base, "opencode:0.0.1")
    assert r.returncode != 0
    assert "opencode: no release 0.0.1" in r.stderr


def test_opencode_tells_a_refusal_from_a_missing_release(default_base):
    r = opencode_with_fake_curl(default_base, f"opencode:{OPENCODE_PINNED}", "ratelimit")
    assert r.returncode != 0
    assert "opencode: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("ocsums", f"checksum mismatch for the {OPENCODE_PINNED} checksum list"),
        ("ocpackage", f"checksum mismatch for {OPENCODE_PINNED}"),
    ],
)
def test_opencode_refuses_a_tampered_download(default_base, tamper, message):
    r = opencode_with_fake_curl(default_base, f"opencode:{OPENCODE_PINNED}", tamper)
    assert r.returncode != 0
    assert f"opencode: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_copilot_installed(with_copilot):
    env = ("-e", "COPILOT_AUTO_UPDATE=false", "-e", f"COPILOT_CLI_DIST_DIR={PKG}")
    version = out(with_copilot, "copilot", "--version", opts=("-u", "agent", *env, *SAFE))
    # the pinned install replaced latest, and runs the package unpacked at build
    assert version.splitlines()[0] == f"GitHub Copilot CLI {COPILOT_PINNED}."
    assert out(with_copilot, "stat", "-c", "%U %a", "/usr/local/bin/copilot") == "root 755"
    assert out(with_copilot, "stat", "-c", "%U %a", PKG) == "root 755"
    writable = out(with_copilot, "find", PKG, "-perm", "/022", opts=("-u", "agent"))
    assert writable == ""
    assert out(with_copilot, "cat", "/etc/pandora/agents") == "copilot"
    assert out(with_copilot, "stat", "-c", "%U", "/home/agent/.copilot") == "agent"
    # the build's first launch kept its logs and cache out of the image
    assert run(with_copilot, "ls", "/root/.copilot", "/root/.cache/copilot").returncode != 0


def copilot_with_fake_curl(
    base: str, spec: str, tamper: str = ""
) -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`; stderr
    ends with INSTALLED if the agent's binary is there afterwards."""
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install {spec}; s=$?\n"
        "[ ! -e /usr/local/bin/copilot ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_copilot_refuses_a_missing_release(default_base):
    r = copilot_with_fake_curl(default_base, "copilot:0.0.1")
    assert r.returncode != 0
    assert "copilot: no release 0.0.1" in r.stderr


def test_copilot_refuses_a_channel(default_base):
    r = copilot_with_fake_curl(default_base, "copilot:prerelease")
    assert r.returncode != 0
    assert "copilot: bad version 'prerelease'" in r.stderr


def test_copilot_tells_a_refusal_from_a_missing_release(default_base):
    r = copilot_with_fake_curl(default_base, f"copilot:{COPILOT_PINNED}", "ratelimit")
    assert r.returncode != 0
    assert "copilot: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("cpsums", f"checksum mismatch for the {COPILOT_PINNED} checksum list"),
        ("cppackage", f"checksum mismatch for {COPILOT_PINNED}"),
    ],
)
def test_copilot_refuses_a_tampered_download(default_base, tamper, message):
    r = copilot_with_fake_curl(default_base, f"copilot:{COPILOT_PINNED}", tamper)
    assert r.returncode != 0
    assert f"copilot: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_qwen_installed(with_qwen):
    version = out(with_qwen, "qwen", "--version", opts=("-u", "agent", *SAFE))
    assert version == QWEN_PINNED  # the pinned install replaced latest
    assert out(with_qwen, "stat", "-c", "%U %a", "/usr/local/bin/qwen") == "root 755"
    # the agent can't write the install: Node and qwen's code are root's
    r = run(with_qwen, "find", "/usr/local/lib/qwen-code", "-writable", opts=("-u", "agent"))
    assert r.stdout == ""
    assert out(with_qwen, "cat", "/etc/pandora/agents") == "qwen"
    dirs = ["/home/agent/.qwen", "/etc/qwen-code"]  # the volume's mount point; the links' dir
    assert out(with_qwen, "stat", "-c", "%U", *dirs).split() == ["agent"] * len(dirs)


def qwen_with_fake_curl(base: str, spec: str, tamper: str = "") -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`; stderr
    ends with INSTALLED if the agent's binary is there afterwards."""
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install {spec}; s=$?\n"
        "[ ! -e /usr/local/bin/qwen ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_qwen_refuses_a_missing_release(default_base):
    r = qwen_with_fake_curl(default_base, "qwen:0.0.1")
    assert r.returncode != 0
    assert "qwen: no release 0.0.1" in r.stderr


def test_qwen_tells_a_refusal_from_a_missing_release(default_base):
    r = qwen_with_fake_curl(default_base, f"qwen:{QWEN_PINNED}", "ratelimit")
    assert r.returncode != 0
    assert "qwen: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("qwsums", f"checksum mismatch for the {QWEN_PINNED} checksum list"),
        ("qwpackage", f"checksum mismatch for {QWEN_PINNED}"),
    ],
)
def test_qwen_refuses_a_tampered_download(default_base, tamper, message):
    r = qwen_with_fake_curl(default_base, f"qwen:{QWEN_PINNED}", tamper)
    assert r.returncode != 0
    assert f"qwen: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_pi_installed(with_pi):
    version = out(with_pi, "pi", "--version", opts=("-u", "agent", *SAFE))
    assert version == PI_PINNED  # the pinned install replaced latest
    assert out(with_pi, "readlink", "/usr/local/bin/pi") == f"{PI_LIB}/pi"
    assert out(with_pi, "stat", "-c", "%U %a", f"{PI_LIB}/pi") == "root 755"
    writable = out(with_pi, "find", PI_LIB, "-perm", "/022", opts=("-u", "agent"))
    assert writable == ""
    assert out(with_pi, "cat", "/etc/pandora/agents") == "pi"
    assert out(with_pi, "stat", "-c", "%U", "/home/agent/.pi/agent") == "agent"
    assert out(with_pi, "stat", "-c", "%U", "/home/agent/.pandora-auth/pi") == "agent"
    # the build's smoke run kept its state out of the image
    assert run(with_pi, "ls", "/root/.pi").returncode != 0


def pi_with_fake_curl(base: str, spec: str, tamper: str = "") -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`; stderr
    ends with INSTALLED if the agent's binary is there afterwards."""
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install {spec}; s=$?\n"
        "[ ! -e /usr/local/bin/pi ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_pi_refuses_a_missing_release(default_base):
    r = pi_with_fake_curl(default_base, "pi:0.0.1")
    assert r.returncode != 0
    assert "pi: no release 0.0.1" in r.stderr


def test_pi_refuses_a_channel(default_base):
    r = pi_with_fake_curl(default_base, "pi:prerelease")
    assert r.returncode != 0
    assert "pi: bad version 'prerelease'" in r.stderr


def test_pi_tells_a_refusal_from_a_missing_release(default_base):
    r = pi_with_fake_curl(default_base, f"pi:{PI_PINNED}", "ratelimit")
    assert r.returncode != 0
    assert "pi: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [
        ("pisums", f"checksum mismatch for the {PI_PINNED} checksum list"),
        ("pipackage", f"checksum mismatch for {PI_PINNED}"),
    ],
)
def test_pi_refuses_a_tampered_download(default_base, tamper, message):
    r = pi_with_fake_curl(default_base, f"pi:{PI_PINNED}", tamper)
    assert r.returncode != 0
    assert f"pi: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr


@pytest.mark.agents
def test_kimi_installed(with_kimi):
    version = out(with_kimi, "kimi", "--version", opts=("-u", "agent", *SAFE))
    assert version == KIMI_PINNED  # the pinned install replaced latest
    assert out(with_kimi, "stat", "-c", "%U %a", "/usr/local/bin/kimi") == "root 755"
    assert out(with_kimi, "cat", "/etc/pandora/agents") == "kimi"
    assert out(with_kimi, "stat", "-c", "%U", "/home/agent/.kimi-code") == "agent"
    # the distro's ripgrep and fd, so kimi downloads neither (Debian's fd is fdfind)
    assert run(with_kimi, "rg", "--version").returncode == 0
    assert run(with_kimi, "sh", "-c", "command -v fd || command -v fdfind").returncode == 0
    # the build's smoke run kept its state out of the image
    assert run(with_kimi, "ls", "/root/.kimi-code").returncode != 0


def kimi_with_fake_curl(base: str, spec: str, tamper: str = "") -> subprocess.CompletedProcess:
    """`pandora-install spec` in `base` behind FAKE_CURL, with TAMPER=`tamper`; stderr
    ends with INSTALLED if the agent's binary is there afterwards."""
    script = FAKE_CURL + (
        f"PATH=/tmp/bin:$PATH pandora-install {spec}; s=$?\n"
        "[ ! -e /usr/local/bin/kimi ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    return run(base, "bash", "-c", script, opts=("-e", f"TAMPER={tamper}"))


def test_kimi_refuses_a_missing_release(default_base):
    r = kimi_with_fake_curl(default_base, "kimi:0.0.1")
    assert r.returncode != 0
    assert "kimi: no release 0.0.1" in r.stderr


def test_kimi_refuses_a_channel(default_base):
    r = kimi_with_fake_curl(default_base, "kimi:canary")
    assert r.returncode != 0
    assert "kimi: bad version 'canary'" in r.stderr


def test_kimi_tells_a_refusal_from_a_missing_release(default_base):
    r = kimi_with_fake_curl(default_base, f"kimi:{KIMI_PINNED}", "ratelimit")
    assert r.returncode != 0
    assert "kimi: GitHub's API refused (HTTP 403), likely its rate limit" in r.stderr


def test_kimi_refuses_a_tampered_download(default_base):
    r = kimi_with_fake_curl(default_base, f"kimi:{KIMI_PINNED}", "kmpackage")
    assert r.returncode != 0
    assert f"kimi: checksum mismatch for {KIMI_PINNED}" in r.stderr
    assert "INSTALLED" not in r.stderr
