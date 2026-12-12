"""Tests for Pandora's activity log: line format, escaping, rotation, reading."""

import time
from pathlib import Path

import pytest

from pandora import activity
from pandora.project import Project

NOON = time.struct_time((2026, 12, 12, 12, 0, 5, 5, 346, 0))


@pytest.fixture
def project(tmp_path) -> Project:
    return Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "state"
    )


def test_line_format():
    assert activity.line("agent fetch", "served", NOON) == (
        "2026-12-12 12:00:05 agent fetch: served\n"
    )


def test_line_escapes_control_characters():
    """A ref name or git's stderr can't forge a line or drive the terminal."""
    line = activity.line("agent push", "a\nb\r\t\x1b[31m\x7f\x9bc\\d é", NOON)
    assert line.endswith(r"agent push: a\nb\r\t\x1b[31m\x7f\x9bc\d é" + "\n")
    assert line.count("\n") == 1


def test_write_appends_in_utc(project, monkeypatch):
    monkeypatch.setenv("TZ", "JST-9")  # POSIX form: no tzdata needed
    time.tzset()
    try:
        activity.write(project, "up", "create firewall")
        activity.write(project, "up", "create agent")
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    lines = (project.state_dir / activity.LOG).read_text().splitlines()
    assert [ln[20:] for ln in lines] == ["up: create firewall", "up: create agent"]
    stamp = time.strptime(lines[0][:19], "%Y-%m-%d %H:%M:%S")
    assert abs(time.mktime(stamp) - time.mktime(time.gmtime())) < 60


def machine_config(text: str, tmp_path: Path, monkeypatch) -> None:
    d = tmp_path / "machine"
    d.mkdir()
    (d / "config.toml").write_text(text)
    monkeypatch.setenv("PANDORA_CONFIG_DIR", str(d))


def test_write_rotates_by_the_machine_config(project, tmp_path, monkeypatch):
    machine_config('[log]\nmax_size = "100"\nmax_file = 3', tmp_path, monkeypatch)
    for i in range(10):
        activity.write(project, "s", f"message {i}")  # 32 bytes a line: 3 a file
    d = project.state_dir
    assert sorted(p.name for p in d.iterdir()) == [
        ".activity.lock", "activity.log", "activity.log.1", "activity.log.2"
    ]  # fmt: skip
    assert [ln[23:] for ln in activity.read(d)] == [f"message {i}" for i in range(3, 10)]


def test_append_rotates_before_passing_max_size(tmp_path):
    for i in range(4):
        activity.append(tmp_path, f"{i}234\n", max_size=10, max_file=5)
    assert (tmp_path / "activity.log").read_text() == "2234\n3234\n"
    assert (tmp_path / "activity.log.1").read_text() == "0234\n1234\n"


def test_append_one_file_truncates(tmp_path):
    for i in range(3):
        activity.append(tmp_path, f"{i}234\n", max_size=5, max_file=1)
    assert [p.name for p in tmp_path.glob("activity.log*")] == ["activity.log"]
    assert (tmp_path / "activity.log").read_text() == "2234\n"


def test_append_unlimited_never_rotates(tmp_path):
    for i in range(3):
        activity.append(tmp_path, "x" * 100 + "\n", max_size=None, max_file=1)
    assert len((tmp_path / "activity.log").read_text()) == 303


def test_append_keeps_a_line_longer_than_max_size(tmp_path):
    activity.append(tmp_path, "x" * 20 + "\n", max_size=10, max_file=2)
    assert len((tmp_path / "activity.log").read_text()) == 21


def test_read_oldest_first_and_missing(tmp_path):
    assert activity.read(tmp_path) == []
    (tmp_path / "activity.log").write_text("c\n")
    (tmp_path / "activity.log.1").write_text("b\n")
    (tmp_path / "activity.log.10").write_text("a\n")  # left by a larger max_file
    assert activity.read(tmp_path) == ["a", "b", "c"]
