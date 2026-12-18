"""Tests for Pandora's activity log: line format, escaping, rotation, reading."""

import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pandora import Error, activity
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


def test_escape_covers_bidi_and_invisible_characters():
    text = "a\u00ad\u061c\u200b\u200f\u202a\u202e\u2060\u2066\u2069\ufeffb"
    escaped = activity.escape(text)
    assert escaped == (
        r"a\xad\u061c\u200b\u200f\u202a\u202e\u2060\u2066\u2069\ufeffb"
    )


def test_format_and_parse_fields_round_trip():
    fields = {
        "repo": "proj",
        "empty": "",
        "msg": 'hello "world" \\ line\nnext\u202e',
        "eq": "a=b",
        "skip": None,
        "exit": 0,
    }
    formatted = activity.format_fields(**fields)
    assert "skip=" not in formatted
    assert "repo=proj " in formatted
    assert 'empty=""' in formatted
    assert activity.parse_fields(formatted) == {
        "repo": "proj",
        "empty": "",
        "msg": 'hello "world" \\ line\nnext\u202e',
        "eq": "a=b",
        "exit": "0",
    }


def test_write_event_writes_structured_line(project):
    activity.write_event(project, "git_push", "ended", repo="proj", remote="pandora", exit=0)
    lines = (activity.log_dir(project) / activity.LOG).read_text().splitlines()
    assert len(lines) == 1
    assert lines[0][20:] == "git_push: ended repo=proj remote=pandora exit=0"


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("30s", 1700000000.0 - 30),
        ("42m", 1700000000.0 - 42 * 60),
        ("1h30m", 1700000000.0 - 5400),
        ("2d", 1700000000.0 - 2 * 86400),
        ("1w", 1700000000.0 - 7 * 86400),
        ("500ms", 1700000000.0 - 0.5),
        ("1000us", 1700000000.0 - 0.001),
        ("1000µs", 1700000000.0 - 0.001),
        ("1000000ns", 1700000000.0 - 0.001),
        ("1700000000", 1700000000.0),
        ("1700000000.25", 1700000000.25),
        ("2026-12-18T07:00:00Z", datetime(2026, 12, 18, 7, 0, 0, tzinfo=timezone.utc).timestamp()),
        ("2026-12-18T07:00:00.123456789Z", datetime(2026, 12, 18, 7, 0, 0, 123456, tzinfo=timezone.utc).timestamp()),
        ("2026-12-18T09:00:00+02:00", datetime(2026, 12, 18, 7, 0, 0, tzinfo=timezone.utc).timestamp()),
    ],
)
def test_parse_time_spec_formats(spec, expected):
    assert activity.parse_time_spec(spec, now=1700000000.0) == pytest.approx(expected)


def test_parse_time_spec_naive_iso_uses_local_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "JST-9")
    time.tzset()
    try:
        got = activity.parse_time_spec("2026-12-18 16:00:00")
        want = datetime(2026, 12, 18, 7, 0, 0, tzinfo=timezone.utc).timestamp()
        assert got == pytest.approx(want)
        got_date = activity.parse_time_spec("2026-12-18")
        want_date = datetime(2026, 12, 17, 15, 0, 0, tzinfo=timezone.utc).timestamp()
        assert got_date == pytest.approx(want_date)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


@pytest.mark.parametrize("spec", ["", "nope", "-5m", "10x", "2026-13-45"])
def test_parse_time_spec_rejects_invalid(spec):
    with pytest.raises(Error, match="invalid time"):
        activity.parse_time_spec(spec)


def test_line_timestamp_and_filter_lines_inherits_legacy_stamps():
    t0 = activity.parse_time_spec("2026-12-18T07:00:00Z")
    t1 = activity.parse_time_spec("2026-12-18T07:00:05Z")
    lines = [
        "2026-12-18 06:59:59 dns: allowed host=ok.com qtype=A",
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A",
        "pandora relay: 127.0.0.1:1 tls {-}",
        "2026-12-18 07:00:06 packet: allowed IP 10.0.0.2.1 > 1.2.3.4.443: tcp 0",
    ]
    assert activity.filter_lines(lines, source="firewall", since=t0, until=t1) == [
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A",
        "pandora relay: 127.0.0.1:1 tls {-}",
    ]
    assert activity.filter_lines(lines, source="firewall", blocked_only=True) == [
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A",
        "pandora relay: 127.0.0.1:1 tls {-}",
    ]


def test_parse_record_new_and_legacy_formats():
    assert activity.parse_record("firewall", "2026-12-18 07:00:00 firewall: started") == {
        "timestamp": "2026-12-18 07:00:00",
        "source": "firewall",
        "component": "firewall",
        "event": "started",
    }
    assert activity.parse_record(
        "firewall", "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A"
    ) == {
        "timestamp": "2026-12-18 07:00:01",
        "source": "firewall",
        "component": "dns",
        "event": "blocked",
        "verdict": "blocked",
        "host": "evil.com",
        "qtype": "A",
    }
    assert activity.parse_record(
        "firewall",
        "2026-12-18 07:00:02 relay: allowed proto=http host=github.com status=200 bytes=128",
    ) == {
        "timestamp": "2026-12-18 07:00:02",
        "source": "firewall",
        "component": "relay",
        "event": "allowed",
        "verdict": "allowed",
        "proto": "http",
        "host": "github.com",
        "status": 200,
        "bytes": 128,
        "target": "github.com",
    }
    pkt_v4 = activity.parse_record(
        "firewall",
        "2026-12-18 07:00:03.123456 packet: denied IP 172.17.0.2.54321 > 1.1.1.1.443: tcp 0",
    )
    assert pkt_v4 == {
        "timestamp": "2026-12-18 07:00:03.123456",
        "source": "firewall",
        "component": "packet",
        "event": "denied",
        "verdict": "denied",
        "src": "172.17.0.2",
        "dst": "1.1.1.1",
        "port": 443,
        "proto": "tcp",
        "target": "1.1.1.1:443",
    }
    pkt_v6 = activity.parse_record(
        "firewall",
        "2026-12-18 07:00:04.000001 packet: blocked In  Out  MAC  IP6 fd00::2.50000 > 2001:db8::1.8443: tcp 0",
    )
    assert pkt_v6["dst"] == "2001:db8::1" and pkt_v6["port"] == 8443
    assert pkt_v6["target"] == "[2001:db8::1]:8443" and pkt_v6["verdict"] == "blocked"
    # legacy dns + relay + packet
    assert activity.parse_record(
        "firewall", "2026-12-18 07:00:05 pandora dns: blocked x.com (AAAA)"
    )["host"] == "x.com"
    assert activity.parse_record(
        "firewall", "pandora relay: 127.0.0.1:1 tls {-}"
    )["verdict"] == "blocked"
    assert activity.parse_record(
        "pandora", "2026-12-18 07:00:05 claude: session_ended exit=2"
    ) == {
        "timestamp": "2026-12-18 07:00:05",
        "source": "pandora",
        "component": "claude",
        "event": "session_ended",
        "exit": 2,
        "verdict": "failed",
    }
    assert activity.parse_record(
        "pandora", "2026-12-18 07:00:06 agent push [proj]: fetched pandora: refs/heads/a 00..11"
    )["component"] == "agent_push"


def test_summarize_groups_counts():
    fw = [
        "2026-12-18 07:00:01 dns: blocked host=evil.com qtype=A",
        "2026-12-18 07:00:02 relay: blocked proto=tls host=evil.com bytes=0 state=PR",
        "2026-12-18 07:00:03 packet: denied IP 172.17.0.2.1 > 1.1.1.1.443: tcp 0",
        "2026-12-18 07:00:04 dns: allowed host=github.com qtype=A",
        "2026-12-18 07:00:05 relay: allowed proto=tls host=github.com bytes=42 state=--",
    ]
    ours = [
        "2026-12-18 07:00:00 claude: session_started",
        "2026-12-18 07:00:06 agent_fetch: served repo=proj",
        "2026-12-18 07:00:07 git_push: ended repo=proj remote=pandora exit=0",
        "2026-12-18 07:00:08 claude: session_ended exit=1",
        '2026-12-18 07:00:09 up: failed error="no image"',
    ]
    out = activity.summarize(fw, ours)
    assert "Blocked:\n" in out
    assert "2  evil.com (dns: 1, relay: 1)" in out
    assert "1  1.1.1.1:443 (packet: 1)" in out
    assert "Allowed:\n" in out
    assert "2  github.com (dns: 1, relay: 1)" in out
    assert "Git:\n" in out and "agent_fetch: 1" in out and "git_push: 1" in out
    assert "Sessions:\n" in out and "claude: 1 started, 1 ended, 1 failed" in out
    assert "Errors:\n" in out and "up: failed: 1" in out
    assert activity.summarize([], []) == "No log entries.\n"
    assert '"component":"dns"' in activity.format_json("firewall", fw[0])


def test_read_with_tail_has_no_gap_across_writes_and_rotation(tmp_path):
    activity.append(tmp_path, "line0\nline1\n", max_size=12, max_file=3)
    initial, tail = activity.read_with_tail(tmp_path)
    assert initial == ["line0", "line1"]
    activity.append(tmp_path, "line2\nline3\n", max_size=12, max_file=3)
    assert tail.read_new() == ["line2", "line3"]
    assert tail.read_new() == []


def test_activity_respects_per_instance_log_dir_override(tmp_path):
    (tmp_path / ".pandora").mkdir()
    (tmp_path / ".pandora" / "config.toml").write_text(
        '[instances.codex]\nlog.dir = "codex-logs"\n'
    )
    inst = Project(
        main_worktree=tmp_path, here=tmp_path, key="k-codex",
        state_dir=tmp_path / "state", instance="codex",
    )  # fmt: skip
    assert activity.log_dir(inst) == tmp_path / "codex-logs" / "k-codex"
    activity.write(inst, "up", "created")
    assert (tmp_path / "codex-logs" / "k-codex" / "activity.log").is_file()
