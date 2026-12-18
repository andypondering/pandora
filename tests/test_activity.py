"""Tests for Pandora's activity log: line format, escaping, rotation, reading."""

import time
from pathlib import Path

import pytest

from pandora import activity
from pandora.project import Project

NOON = time.struct_time((2026, 12, 12, 12, 0, 5, 5, 346, 0))


@pytest.fixture
def project(tmp_path) -> Project:
    """A project in tmp; its state dir (the activity log's home) is not created."""
    return Project(
        main_worktree=tmp_path, here=tmp_path, key="k", state_dir=tmp_path / "state"
    )


def test_line_format():
    assert activity.line("agent fetch", "served", NOON) == (
        "2026-12-12 12:00:05 agent fetch: served\n"
    )


def test_line_escapes_control_characters():
    """A ref name or git's stderr can't forge a line or drive the terminal."""
    line = activity.line("agent push", "a\nb\r\t\x1b[31m\x7f\x9bc\\d é\u2028", NOON)
    assert line.endswith(r"agent push: a\nb\r\t\x1b[31m\x7f\x9bc\d é\u2028" + "\n")
    assert line.splitlines() == [line[:-1]]


def test_write_appends_in_utc(project, monkeypatch):
    monkeypatch.setenv("TZ", "JST-9")  # POSIX form: no tzdata needed
    time.tzset()
    try:
        activity.write(project, "up", "create firewall")
        activity.write(project, "up", "create agent")
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    lines = (activity.log_dir(project) / activity.LOG).read_text().splitlines()
    assert [ln[20:] for ln in lines] == ["up: create firewall", "up: create agent"]
    stamp = time.strptime(lines[0][:19], "%Y-%m-%d %H:%M:%S")
    assert abs(time.mktime(stamp) - time.mktime(time.gmtime())) < 60


def user_config(text: str, tmp_path: Path, monkeypatch) -> None:
    """Make `text` the user config file for the rest of the test."""
    d = tmp_path / "user"
    d.mkdir()
    (d / "config.toml").write_text(text)
    monkeypatch.setenv("PANDORA_CONFIG_DIR", str(d))


def test_write_rotates_by_the_user_config(project, tmp_path, monkeypatch):
    user_config('[log]\nmax_size = "100"\nmax_file = 3', tmp_path, monkeypatch)
    for i in range(10):
        activity.write(project, "s", f"message {i}")  # 32 bytes a line: 3 a file
    d = activity.log_dir(project)
    assert sorted(p.name for p in d.iterdir()) == [
        ".activity.lock", "activity.log", "activity.log.1", "activity.log.2"
    ]  # fmt: skip
    assert [ln[23:] for ln in activity.read(d)] == [
        f"message {i}" for i in range(3, 10)
    ]


def test_write_goes_to_the_projects_log_dir(project, tmp_path):
    project_file = project.main_worktree / ".pandora" / "config.toml"
    project_file.parent.mkdir()
    project_file.write_text('log.dir = "logs"')
    activity.write(project, "up", "create agent")
    log = tmp_path / "logs" / project.key / activity.LOG
    assert log.read_text().endswith(" up: create agent\n")


def test_write_with_worktree_follows_its_log_dir(tmp_path):
    main, wt = tmp_path / "proj", tmp_path / "wt"
    project_file = wt / ".pandora" / "config.toml"
    project_file.parent.mkdir(parents=True)
    project_file.write_text('log.dir = "logs"')
    p = Project(main_worktree=main, here=wt, key="k", state_dir=tmp_path, worktree=True)
    activity.write(p, "up", "create agent")
    assert (wt / "logs" / "k" / activity.LOG).read_text().endswith(" create agent\n")


def test_append_keeps_the_log_private(tmp_path):
    """Owner-only dir and files, an existing dir made so too."""
    d = tmp_path / "logs" / "k"
    d.mkdir(parents=True, mode=0o755)
    activity.append(d, "a\nb\n", max_size=2, max_file=3)
    assert d.stat().st_mode & 0o777 == 0o700
    for f in d.iterdir():
        assert f.stat().st_mode & 0o777 == 0o600, f.name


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
    for _ in range(3):
        activity.append(tmp_path, "x" * 100 + "\n", max_size=None, max_file=1)
    assert len((tmp_path / "activity.log").read_text()) == 303


def test_append_keeps_a_line_longer_than_max_size(tmp_path):
    activity.append(tmp_path, "x" * 20 + "\n", max_size=10, max_file=2)
    assert len((tmp_path / "activity.log").read_text()) == 21


def test_append_many_lines_rotates_between_them(tmp_path):
    activity.append(tmp_path, "0234\n1234\n2234\n3234", max_size=10, max_file=5,
                    name="firewall.log")  # fmt: skip
    assert (tmp_path / "firewall.log").read_text() == "2234\n3234\n"
    assert (tmp_path / "firewall.log.1").read_text() == "0234\n1234\n"
    assert activity.read(tmp_path, "firewall.log") == ["0234", "1234", "2234", "3234"]
    assert activity.read(tmp_path) == []


def test_save_firewall_goes_beside_the_activity_log(project, tmp_path):
    activity.save_firewall(project, "a\nb\n")
    d = activity.log_dir(project)
    assert (d / "firewall.log").read_text() == "a\nb\n"


def test_save_firewall_escapes_control_characters(project):
    """The relay's lines carry the agent's TLS server name: it can't forge a line."""
    activity.save_firewall(project, "a\x1b[2J\rb\u2028c\nd")
    saved = (activity.log_dir(project) / "firewall.log").read_text()
    assert saved == r"a\x1b[2J\rb\u2028c" + "\nd\n"


def test_read_oldest_first_and_missing(tmp_path):
    assert activity.read(tmp_path) == []
    (tmp_path / "activity.log").write_text("c\n")
    (tmp_path / "activity.log.1").write_text("b\n")
    (tmp_path / "activity.log.10").write_text("a\n")  # left by a larger max_file
    assert activity.read(tmp_path) == ["a", "b", "c"]


# pandora logs: both logs merged, and following the activity log


def test_merged_by_time_prefixed_untimed_lines_keep_their_place():
    fw = [
        "2026-12-12 10:00:01.000001 IP 10.0.0.2.5 > 1.2.3.4.443",
        "pandora relay: 10.0.0.2:5 refused {x.com}",  # HAProxy's raw lines carry no time
        "2026-12-12 10:00:09.000001 IP 10.0.0.2.6 > 1.2.3.4.443",
    ]
    ours = [
        "2026-12-12 10:00:00 up: create firewall",
        "2026-12-12 10:00:05 fake: started",
    ]
    assert activity.merged(fw, ours) == [
        "pandora  | 2026-12-12 10:00:00 up: create firewall",
        "firewall | 2026-12-12 10:00:01.000001 IP 10.0.0.2.5 > 1.2.3.4.443",
        "firewall | pandora relay: 10.0.0.2:5 refused {x.com}",
        "pandora  | 2026-12-12 10:00:05 fake: started",
        "firewall | 2026-12-12 10:00:09.000001 IP 10.0.0.2.6 > 1.2.3.4.443",
    ]


@pytest.mark.parametrize("n, kept", [(None, ["a", "b", "c"]), (2, ["b", "c"]), (0, []),
                                     (9, ["a", "b", "c"])])  # fmt: skip
def test_last(n, kept):
    assert activity.last(["a", "b", "c"], n) == kept


def test_tail_reads_new_lines_across_a_rotation(tmp_path):
    def add(text: str) -> None:
        activity.append(tmp_path, text + "\n", max_size=8, max_file=2)

    add("old")
    tail = activity.Tail(tmp_path / activity.LOG)  # from the end, as `tail -f`
    assert tail.read_new() == []
    add("one")
    add("two")  # rotates: "one" is only in activity.log.1 now
    add("six")
    assert tail.read_new() == ["one", "two", "six"]
    assert tail.read_new() == []


def test_tail_waits_for_a_missing_log(tmp_path):
    tail = activity.Tail(tmp_path / activity.LOG)
    assert tail.read_new() == []
    activity.append(tmp_path, "first\n", max_size=None, max_file=1)
    assert tail.read_new() == ["first"]
