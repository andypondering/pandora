"""install.sh against a fake GitHub release tree served over file://: latest and pinned
installs, checksum and foreign-file refusals, reinstall and old-version cleanup."""

import hashlib
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "install.sh"


def make_release(releases: Path, version: str, *, latest: bool = True) -> None:
    """A release of a tiny wheel whose `pandora` and `pandora.remote` print their name,
    version and argv, under GitHub's `download/v<V>/` and (if latest) `latest/download/`."""
    wheel = f"pandora_agentbox-{version}-py3-none-any.whl"
    tag_dir = releases / "download" / f"v{version}"
    tag_dir.mkdir(parents=True)
    show = "import sys; print('{}', '" + version + "', *sys.argv[1:])"
    with zipfile.ZipFile(tag_dir / wheel, "w") as zf:
        zf.writestr("pandora/__init__.py", "")
        zf.writestr("pandora/__main__.py", show.format("pandora"))
        zf.writestr("pandora/remote.py", show.format("remote"))
        tool = zipfile.ZipInfo("pandora/data/tool.sh")
        tool.external_attr = 0o100755 << 16
        zf.writestr(tool, "#!/bin/sh\n")
        zf.writestr(
            f"pandora_agentbox-{version}.dist-info/METADATA", "Name: pandora-agentbox\n"
        )
    digest = hashlib.sha256((tag_dir / wheel).read_bytes()).hexdigest()
    (tag_dir / "SHA256SUMS").write_text(f"{digest}  {wheel}\n")
    if latest:
        latest_dir = releases / "latest" / "download"
        latest_dir.mkdir(parents=True, exist_ok=True)
        (latest_dir / "SHA256SUMS").write_bytes((tag_dir / "SHA256SUMS").read_bytes())


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    """HOME, data and bin dirs in tmp; downloads from the fake release tree."""
    (tmp_path / "home").mkdir()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_BIN_HOME": str(tmp_path / "bin"),
        "PANDORA_DOWNLOAD_URL": f"file://{tmp_path / 'releases'}",
    }


def install(env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    """Run install.sh with `args` under POSIX sh; doesn't check its exit code."""
    return subprocess.run(
        ["sh", str(SCRIPT), *args], env=env, check=False, capture_output=True, text=True
    )


def run_bin(env: dict[str, str], name: str, *args: str) -> str:
    """Run the installed command `name`; its stdout, stripped."""
    out = subprocess.run(
        [f"{env['XDG_BIN_HOME']}/{name}", *args], env=env, check=False, capture_output=True
    )
    return out.stdout.decode().strip()


def test_installs_latest(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0", latest=False)
    make_release(tmp_path / "releases", "0.2.0")
    result = install(env)
    assert result.returncode == 0, result.stderr
    assert run_bin(env, "pandora", "a b") == "pandora 0.2.0 a b"
    assert run_bin(env, "git-remote-pandora", "origin") == "remote 0.2.0 origin"
    assert (tmp_path / "bin" / "pandora").is_symlink()
    assert "0.2.0" in result.stdout


def test_keeps_exec_bits(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    assert install(env).returncode == 0
    lib = tmp_path / "data" / "pandora" / "0.1.0" / "lib" / "pandora"
    assert os.access(lib / "data" / "tool.sh", os.X_OK)
    assert not os.access(lib / "__main__.py", os.X_OK)


def test_pins_version(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0", latest=False)
    make_release(tmp_path / "releases", "0.2.0")
    assert install(env, "--version", "0.1.0").returncode == 0
    assert run_bin(env, "pandora") == "pandora 0.1.0"


def test_wrapper_pins_install_time_python(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    assert install(env).returncode == 0
    wrapper = (tmp_path / "data" / "pandora" / "0.1.0" / "bin" / "pandora").read_text()
    real = subprocess.run(
        ["python3", "-c", "import sys; print(sys.executable)"],
        check=False, capture_output=True,
        text=True,
    )
    assert real.stdout.strip() in wrapper


def test_switch_removes_other_versions(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0", latest=False)
    make_release(tmp_path / "releases", "0.2.0")
    assert install(env, "--version", "0.1.0").returncode == 0
    assert install(env).returncode == 0
    assert sorted(p.name for p in (tmp_path / "data" / "pandora").iterdir()) == [
        "0.2.0"
    ]
    assert run_bin(env, "pandora") == "pandora 0.2.0"


def test_reinstalls_same_version(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    assert install(env).returncode == 0
    (tmp_path / "data" / "pandora" / "0.1.0" / "bin" / "pandora").unlink()
    assert install(env).returncode == 0
    assert run_bin(env, "pandora") == "pandora 0.1.0"


def test_refuses_bad_checksum(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    sums = tmp_path / "releases" / "download" / "v0.1.0" / "SHA256SUMS"
    sums.write_text("0" * 64 + sums.read_text()[64:])
    result = install(env, "--version", "0.1.0")
    assert result.returncode != 0
    assert "checksum" in result.stderr
    assert not (tmp_path / "bin" / "pandora").exists()
    assert not (tmp_path / "data" / "pandora" / "0.1.0").exists()


def test_accepts_dist_prefix_in_sums(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0", latest=False)
    sums = tmp_path / "releases" / "download" / "v0.1.0" / "SHA256SUMS"
    sums.write_text(sums.read_text().replace("  ", "  dist/"))
    assert install(env, "--version", "0.1.0").returncode == 0


def test_unknown_version(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    result = install(env, "--version", "9.9.9")
    assert result.returncode != 0
    assert "9.9.9" in result.stderr


@pytest.mark.parametrize("name", ["pandora", "git-remote-pandora"])
def test_refuses_foreign_file(tmp_path, env, name) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / name).write_text("mine")
    result = install(env)
    assert result.returncode != 0
    assert str(tmp_path / "bin" / name) in result.stderr
    assert (tmp_path / "bin" / name).read_text() == "mine"


def test_refuses_checkout_symlink(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "pandora").symlink_to(tmp_path / "checkout" / "pandora")
    result = install(env)
    assert result.returncode != 0
    assert "remove" in result.stderr


def test_refuses_old_python(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "python3").write_text("#!/bin/sh\nexit 1\n")
    (fake / "python3").chmod(0o755)
    env["PATH"] = f"{fake}:{env['PATH']}"
    result = install(env)
    assert result.returncode != 0
    assert "3.11" in result.stderr
    assert not (tmp_path / "bin").exists()


def test_prints_path_hint(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    result = install(env)
    assert f'export PATH="{tmp_path / "bin"}:$PATH"' in result.stdout
    env["PATH"] = f"{tmp_path / 'bin'}:{env['PATH']}"
    assert "export PATH" not in install(env).stdout


def test_help(env) -> None:
    result = install(env, "--help")
    assert result.returncode == 0
    assert "--version" in result.stdout


def test_cut_off_script_runs_nothing(tmp_path, env) -> None:
    make_release(tmp_path / "releases", "0.1.0")
    text = SCRIPT.read_text()
    cut = text[: text.rindex("\n", 0, len(text) - 1)]  # drop the last line: the call
    result = subprocess.run(["sh"], input=cut, env=env, check=False, capture_output=True, text=True)
    assert result.returncode == 0
    assert not (tmp_path / "data").exists()

