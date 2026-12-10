"""Docker smoke tests for the base images, per variant: user, tools, agents, no sudo.

Docker tests are slow: `uv run pytest -m docker` to run these.
"""

import subprocess

import pytest

from pandora import images

pytestmark = pytest.mark.docker

VARIANTS = tuple(images.BASE_TAGS)
SAFE = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]  # as the agent's


def run(
    image: str, *cmd: str, opts: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "run", "--rm", *opts, image, *cmd],
        check=False, capture_output=True, text=True,
    )  # fmt: skip


def out(image: str, *cmd: str, opts: tuple[str, ...] = ()) -> str:
    r = run(image, *cmd, opts=opts)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def image_id(tag: str) -> str:
    return subprocess.run(
        ["docker", "image", "inspect", "-f", "{{.Id}}", tag],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip


@pytest.fixture(scope="session", params=VARIANTS)
def base(request) -> str:
    """Each base image, built with --pull (fetches the distro)."""
    return images.build_base(request.param)


@pytest.fixture(scope="session")
def with_agy(base):
    """The base image plus agy (from its release manifest), installed twice, bare and as
    agy:latest (the record keeps one line); removed after."""
    tag = f"pandora-test-{base.replace(':', '-')}-agy"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, "-"],
        input=f"FROM {base}\n"
        "RUN pandora-install-agent agy && pandora-install-agent agy:latest\n",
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
        "RUN pandora-install-agent claude && pandora-install-agent claude:$STABLE\n",
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    yield tag
    subprocess.run(["docker", "rmi", tag], check=False, capture_output=True)


def stable() -> str:
    return subprocess.run(
        ["curl", "-fsSL", f"{CLAUDE_RELEASES}/stable"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


CLAUDE_RELEASES = "https://downloads.claude.ai/claude-code-releases"
# A curl ahead of the real one: TAMPER=manifest edits the downloaded manifest (its
# signature no longer matches), TAMPER=binary serves a fake binary (not its checksum).
FAKE_CURL = r"""mkdir -p /tmp/bin && cat > /tmp/bin/curl <<'EOF'
#!/bin/sh
out=$3 url=$4
case "$TAMPER:$url" in
manifest:*/manifest.json) /usr/bin/curl "$@" && sed -i 's/"buildDate"/"buildDatE"/' "$out" ;;
binary:*/claude) echo fake > "$out" ;;
*) exec /usr/bin/curl "$@" ;;
esac
EOF
chmod +x /tmp/bin/curl
"""


def test_agent_user_and_workspaces(base):
    assert out(base, "id", "-un", opts=("-u", "agent")) == "agent"
    assert out(base, "sh", "-c", "id -u agent; id -g agent") == "1000\n1000"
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
    out(base, "sh", "-c", f"for t in {tools}; do command -v $t || exit 1; done")
    assert out(base, "sh", "-c", "ls /usr/share/man/man1 | grep -c '^git'") != "0"


def test_tz_unset_is_utc_and_machine_tz_works(base):
    assert out(base, "date", "+%Z") == "UTC"
    assert out(base, "date", "+%Z", opts=("-e", "TZ=Europe/Berlin")) in ("CET", "CEST")


def test_no_sudo(base):
    assert run(base, "sh", "-c", "command -v sudo").returncode != 0


def test_agents_runtime_data_stays_out(base):
    files = out(base, "find", "/opt/pandora/agents", "-type", "f").split()
    assert sorted(files) == [
        "/opt/pandora/agents/agy/install.sh",
        "/opt/pandora/agents/claude/install.sh",
    ]
    assert out(base, "cat", "/etc/pandora/agents") == ""


@pytest.mark.parametrize("spec", ["nope", "nope:1.2.3"])
def test_install_agent_refuses_unknown(base, spec):
    r = run(base, "pandora-install-agent", spec)
    assert r.returncode == 1
    assert "unknown agent 'nope'" in r.stderr


def test_install_agent_refuses_an_empty_version(base):
    r = run(base, "pandora-install-agent", "agy:")
    assert r.returncode == 2
    assert "empty version in 'agy:'" in r.stderr


def test_install_agent_takes_one_argument(base):
    r = run(base, "pandora-install-agent", "agy", "latest")
    assert r.returncode == 2
    assert "usage: pandora-install-agent <name>[:<version>]" in r.stderr


def test_agy_installed(with_agy):
    opts = ("-u", "agent", "-e", "AGY_CLI_DISABLE_AUTO_UPDATE=true", *SAFE)
    out(with_agy, "agy", "--version", opts=opts)
    assert out(with_agy, "stat", "-c", "%U %a", "/usr/local/bin/agy") == "root 755"
    assert out(with_agy, "cat", "/etc/pandora/agents") == "agy"
    owners = out(with_agy, "stat", "-c", "%U", "/home/agent/.gemini",
                 "/home/agent/.config/antigravity")  # fmt: skip
    assert owners.split() == ["agent", "agent"]


def test_claude_installed(with_claude):
    opts = ("-u", "agent", "-e", "DISABLE_AUTOUPDATER=1", *SAFE)
    version = out(with_claude, "claude", "--version", opts=opts)
    assert version.split()[0] == stable()  # the pinned install replaced latest
    assert (
        out(with_claude, "stat", "-c", "%U %a", "/usr/local/bin/claude") == "root 755"
    )
    assert out(with_claude, "cat", "/etc/pandora/agents") == "claude"
    assert out(with_claude, "stat", "-c", "%U", "/home/agent/.claude") == "agent"


def test_claude_refuses_a_missing_release(base):
    r = run(base, "pandora-install-agent", "claude:0.0.1")
    assert r.returncode != 0
    assert "claude: no release 0.0.1" in r.stderr


@pytest.mark.parametrize(
    ("tamper", "message"),
    [("manifest", "bad signature"), ("binary", "checksum mismatch")],
)
def test_claude_refuses_a_tampered_download(base, tamper, message):
    script = FAKE_CURL + (
        "PATH=/tmp/bin:$PATH pandora-install-agent claude:stable; s=$?\n"
        "[ ! -e /usr/local/bin/claude ] || echo INSTALLED >&2\n"
        "exit $s\n"
    )
    r = run(base, "sh", "-c", script, opts=("-e", f"TAMPER={tamper}"))
    assert r.returncode != 0
    assert f"claude: {message}" in r.stderr
    assert "INSTALLED" not in r.stderr
