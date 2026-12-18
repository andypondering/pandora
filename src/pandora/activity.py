"""Pandora's activity log: what the agent and Pandora did, in <log.dir>/<key>/activity.log.

Lines are `YYYY-MM-DD HH:MM:SS source: message`, in UTC like the firewall's log, with
control characters escaped: they carry the agent's text. firewall.log beside it holds the
output of each firewall Pandora removed. Both rotate as Docker's `local` log driver, sized
by the config's [log]; `pandora logs` shows them merged, as `docker compose logs` shows
services.
"""

import calendar
import datetime
import fcntl
import heapq
import json
import os
import re
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, BinaryIO, TextIO, TypeVar

from pandora import Error, config
from pandora.project import Project

LOG = "activity.log"
FIREWALL_LOG = "firewall.log"  # saved before Pandora removes a firewall
LOCK = ".activity.lock"  # held while appending or rotating either log
# control characters, bidi/invisible controls, and every separator str.splitlines() breaks on
_CONTROL = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]"
)
_NAMED = {"\n": r"\n", "\r": r"\r", "\t": r"\t"}
_UNESCAPE_NAMED = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
_STAMP = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")  # both logs' lines start so
_TS_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.(\d+))?(?:\s+(.*))?$")
_DURATION_SPEC = re.compile(r"(?:\d+(?:ns|us|µs|μs|ms|s|m|h|d|w))+")
_DURATION_PART = re.compile(r"(\d+)(ns|us|µs|μs|ms|s|m|h|d|w)")
_DURATION_UNIT = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "μs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
    "w": 604800.0,
}
_ISO_SPEC = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?)?"
)
_EPOCH_SPEC = re.compile(r"\d+(?:\.\d+)?")
_FAILED_EVENTS = frozenset(
    {
        "failed",
        "session_failed",
        "fetch_failed",
        "post_start_failed",
        "bind_failed",
        "connect_failed",
        "error",
    }
)
_T = TypeVar("_T")
# as compose's `service |`
PREFIX = {
    "firewall": "firewall | ",
    "pandora": "pandora  | ",
}


def write(project: Project, source: str, message: str) -> None:
    """Append source's message to project's log."""
    _append_by_config(project, line(source, message, time.gmtime()), LOG)


def write_event(project: Project, source: str, event: str, **fields: object) -> None:
    """Append a structured `source: event key=value ...` line to project's log."""
    formatted = format_fields(**fields)
    write(project, source, f"{event} {formatted}" if formatted else event)


def format_fields(**fields: object) -> str:
    """Format non-None fields as `key=value` tokens; quote and escape values that are
    empty or hold spaces, quotes, `=`, backslashes, or control characters."""
    parts: list[str] = []
    for key, value in fields.items():
        if value is None:
            continue
        raw = str(value)
        if (
            raw == ""
            or any(ch.isspace() or ch in '"=\\' for ch in raw)
            or _CONTROL.search(raw)
        ):
            safe = escape(raw.replace("\\", "\\\\").replace('"', '\\"'))
            parts.append(f'{key}="{safe}"')
        else:
            parts.append(f"{key}={raw}")
    return " ".join(parts)


def parse_fields(text: str) -> dict[str, str]:
    """Parse `key=value` tokens formatted by `format_fields` (or bare tokens)."""
    fields: dict[str, str] = {}
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        eq = text.find("=", i)
        if eq == -1 or any(ch.isspace() for ch in text[i:eq]):
            break
        key = text[i:eq]
        i = eq + 1
        if i < n and text[i] == '"':
            val, i = _read_quoted(text, i + 1)
        else:
            end = i
            while end < n and not text[end].isspace():
                end += 1
            val, i = text[i:end], end
        fields[key] = val
    return fields


def _read_quoted(text: str, i: int) -> tuple[str, int]:
    out: list[str] = []
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch == "\\" and i + 1 < n:
            esc = text[i + 1]
            if esc in _UNESCAPE_NAMED:
                out.append(_UNESCAPE_NAMED[esc])
                i += 2
                continue
            if esc == "x" and i + 3 < n:
                out.append(chr(int(text[i + 2 : i + 4], 16)))
                i += 4
                continue
            if esc == "u" and i + 5 < n:
                out.append(chr(int(text[i + 2 : i + 6], 16)))
                i += 6
                continue
        out.append(ch)
        i += 1
    return "".join(out), i


def save_firewall(project: Project, output: str) -> None:
    """Append a firewall's output (its `docker logs`) to project's firewall.log,
    escaped."""
    text = "".join(ln + "\n" for ln in output_lines(output))
    _append_by_config(project, text, FIREWALL_LOG)


def _append_by_config(project: Project, text: str, name: str) -> None:
    cfg = config.load(project.config_root, os.environ, instance=project.instance)
    d = cfg.log_dir_for(project.key)
    append(d, text, max_size=cfg.log_size(), max_file=cfg.log_files(), name=name)


def log_dir(project: Project) -> Path:
    """The dir of project's log, by its config's log.dir."""
    return config.load(project.config_root, os.environ, instance=project.instance).log_dir_for(
        project.key
    )


def line(source: str, message: str, when: time.struct_time) -> str:
    """One log line; control characters escaped, so the agent's text can't forge a line or
    drive the terminal that shows it."""
    text = escape(f"{source}: {message}")
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', when)} {text}\n"


def output_lines(output: str) -> list[str]:
    """A container's output as escaped lines, split at "\\n" only. Escaped because the
    firewall's relay logs the agent's TLS server name, which must not forge a line or drive
    the terminal."""
    if not output:
        return []
    return [escape(ln) for ln in output.removesuffix("\n").split("\n")]


def escape(text: str) -> str:
    """text with control characters and line separators written as escapes."""
    return _CONTROL.sub(_escape, text)


def _escape(m: re.Match[str]) -> str:
    c = ord(m[0])
    return _NAMED.get(m[0], f"\\x{c:02x}" if c < 0x100 else f"\\u{c:04x}")


def append(
    log_dir: Path, entry: str, *, max_size: int | None, max_file: int, name: str = LOG
) -> None:
    """Append entry's lines to the log name in log_dir, rotating first whenever the next
    line would pass max_size."""
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)  # mkdir's mode skips an existing dir; it holds the agent's activity
    path = log_dir / name
    with _open_private(log_dir / LOCK) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        size = path.stat().st_size if path.exists() else 0
        f = _open_private(path)
        try:
            for ln in entry.splitlines():
                ln += "\n"
                n = len(ln.encode())
                if max_size is not None and size and size + n > max_size:
                    f.close()
                    _rotate(path, max_file)
                    f, size = _open_private(path), 0
                f.write(ln)
                size += n
        finally:
            f.close()


def _open_private(path: Path) -> TextIO:
    """path opened to append, created 0600, an existing file made so."""
    f = open(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a")
    os.fchmod(f.fileno(), 0o600)
    return f


def _rotate(path: Path, max_file: int) -> None:
    """Shift <log>.N-1 -> .N ... <log> -> .1, keeping max_file files in all."""
    if max_file == 1:
        path.write_text("")
        return
    for n in range(max_file - 1, 1, -1):
        older = _rotated(path, n - 1)
        if older.exists():
            older.replace(_rotated(path, n))
    path.replace(_rotated(path, 1))


def _rotated(path: Path, n: int) -> Path:
    return path.with_name(f"{path.name}.{n}")


def read(log_dir: Path, name: str = LOG) -> list[str]:
    """Every line of the log name in log_dir, oldest first, the rotated files' included."""
    files = [log_dir / name, *_rotated_files(log_dir, name)]
    return [
        ln for p in reversed(files) if p.exists() for ln in p.read_text().splitlines()
    ]


def _rotated_files(log_dir: Path, name: str) -> list[Path]:
    return sorted(
        (p for p in log_dir.glob(f"{name}.*") if p.suffix[1:].isdigit()),
        key=lambda p: int(p.suffix[1:]),
    )


def read_with_tail(log_dir: Path, name: str = LOG) -> tuple[list[str], "Tail"]:
    """Read every line of log `name` in `log_dir` and return a `Tail` anchored at the exact
    byte offset read so follow sees no gap or duplicate lines."""
    path = log_dir / name
    active: BinaryIO | None = None
    try:
        active = path.open("rb")
    except FileNotFoundError:
        pass
    active_id: tuple[int, int] | None = None
    end = 0
    if active is not None:
        st = os.fstat(active.fileno())
        active_id = (st.st_ino, st.st_dev)
        end = active.seek(0, os.SEEK_END)
    lines: list[str] = []
    for p in reversed(_rotated_files(log_dir, name)):
        try:
            st = p.stat()
            if active_id is not None and (st.st_ino, st.st_dev) == active_id:
                continue
            lines.extend(p.read_bytes().decode(errors="replace").splitlines())
        except FileNotFoundError:
            continue
    buf = b""
    if active is not None:
        active.seek(0)
        head, buf = _split_complete(active.read(end))
        lines.extend(head)
    return lines, Tail(path, _file=active, _buf=buf)


def parse_time_spec(spec: str, *, now: float | None = None) -> float:
    """Parse a Docker/Compose `--since`/`--until` time spec into UTC epoch seconds:
    relative duration (`42m`, `1h30m`, `2d`), Unix epoch, RFC3339/RFC3339Nano, or ISO date."""
    s = spec.strip()
    if not s:
        raise Error(f"invalid time {spec!r}")
    if _DURATION_SPEC.fullmatch(s):
        total = sum(int(num) * _DURATION_UNIT[unit] for num, unit in _DURATION_PART.findall(s))
        return (time.time() if now is None else now) - total
    if _EPOCH_SPEC.fullmatch(s):
        return float(s)
    if m := _ISO_SPEC.fullmatch(s):
        date_part, time_part, frac_part, tz_part = m.groups()
        if time_part is None:
            iso = date_part
        else:
            frac = f".{(frac_part + '000000')[:6]}" if frac_part else ""
            tz = tz_part or ""
            iso = f"{date_part}T{time_part}{frac}{tz}"
        try:
            dt = datetime.datetime.fromisoformat(iso)
        except ValueError:
            raise Error(f"invalid time {spec!r}") from None
        return dt.astimezone().timestamp() if dt.tzinfo is None else dt.timestamp()
    raise Error(f"invalid time {spec!r}")


def line_timestamp(ln: str) -> float | None:
    """UTC epoch seconds of a log line's leading timestamp, or None when untimestamped."""
    m = _TS_LINE.match(ln)
    if not m:
        return None
    base = float(calendar.timegm(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")))
    return base + (float(f"0.{m[2]}") if m[2] else 0.0)


def parse_record(source: str, ln: str) -> dict[str, Any]:
    """Parse a firewall or activity log line (current or legacy) into a JSON-serializable dict."""
    m = _TS_LINE.match(ln)
    timestamp = m[1] + (f".{m[2]}" if m[2] else "") if m else None
    body = (m[3] or "") if m else ln
    rec: dict[str, Any] = {"timestamp": timestamp, "source": source}
    if source == "firewall":
        return rec | _parse_firewall_body(body)
    return rec | _parse_pandora_body(body)


def _parse_firewall_body(body: str) -> dict[str, Any]:
    if m := re.fullmatch(r"firewall:\s*(started|reloaded)", body):
        return {"component": "firewall", "event": m[1]}
    if m := re.fullmatch(r"dns:\s*(blocked|allowed|warn)(?:\s+(.*))?", body):
        verdict = m[1]
        fields = parse_fields(m[2] or "")
        out: dict[str, Any] = {"component": "dns", "event": verdict, **fields}
        if verdict in ("blocked", "allowed"):
            out["verdict"] = verdict
        elif verdict == "warn" and "DNS-rebind" in fields.get("msg", ""):
            out["verdict"] = "blocked"
        return out
    if m := re.fullmatch(r"relay:\s*(blocked|allowed|-)\s+(.*)", body):
        return _parse_relay_fields(m[1], m[2])
    if m := re.fullmatch(r"packet:\s*(blocked|denied|allowed)\s+(.*)", body):
        return _parse_packet_body(m[1], m[2])
    return _parse_legacy_firewall(body)


def _parse_relay_fields(verdict: str, rest: str) -> dict[str, Any]:
    fields: dict[str, Any] = dict(parse_fields(rest))
    for num_key in ("status", "bytes"):
        if isinstance(fields.get(num_key), str) and fields[num_key].isdigit():
            fields[num_key] = int(fields[num_key])
    if verdict == "-" and isinstance(fields.get("status"), int) and fields["status"] >= 400:
        verdict = "blocked"
    out: dict[str, Any] = {
        "component": "relay",
        "event": verdict if verdict != "-" else "connection",
        **fields,
    }
    if verdict in ("blocked", "allowed"):
        out["verdict"] = verdict
    host = fields.get("host")
    if isinstance(host, str) and host and host != "-":
        out["target"] = host
    return out


def _parse_packet_body(verdict: str, rest: str) -> dict[str, Any]:
    out: dict[str, Any] = {"component": "packet", "event": verdict, "verdict": verdict}
    m = re.search(r"\b(IP6?)\s+(\S+)\s+>\s+(\S+):\s*(.*)$", rest)
    if not m:
        out["message"] = rest
        return out
    family, src_tok, dst_tok, payload = m.groups()
    src, _ = _split_tcpdump_addr(family, src_tok)
    dst, port = _split_tcpdump_addr(family, dst_tok.strip())
    out["src"] = src
    out["dst"] = dst
    if port is not None:
        out["port"] = port
        out["target"] = f"[{dst}]:{port}" if ":" in dst else f"{dst}:{port}"
    else:
        out["target"] = dst
    low = payload.lower()
    for proto in ("tcp", "udp", "icmp6", "icmp"):
        if low.startswith(proto):
            out["proto"] = proto
            break
    return out


def _split_tcpdump_addr(family: str, token: str) -> tuple[str, int | None]:
    if family == "IP":
        parts = token.split(".")
        if len(parts) == 5 and parts[4].isdigit():
            return ".".join(parts[:4]), int(parts[4])
        return token, None
    if "." in token:
        head, tail = token.rsplit(".", 1)
        if tail.isdigit() and ("." not in head or head.count(".") == 3):
            return head, int(tail)
    return token, None


def _parse_legacy_firewall(body: str) -> dict[str, Any]:
    if m := re.match(r"pandora-firewall:\s*(started|reloaded)\b", body):
        return {"component": "firewall", "event": m[1]}
    if m := re.match(r"(?:.*\s)?pandora dns:\s*(blocked)\s+(\S+)(?:\s+\(([^)]+)\))?", body):
        out: dict[str, Any] = {
            "component": "dns",
            "event": "blocked",
            "verdict": "blocked",
            "host": m[2],
        }
        if m[3]:
            out["qtype"] = m[3]
        return out
    if body.startswith("pandora relay:"):
        out = {"component": "relay", "event": "blocked", "verdict": "blocked"}
        if m := re.search(r"\{([^}]*)\}", body):
            host = m[1]
            if host and host != "-":
                out["host"] = host
                out["target"] = host
        return out
    if m := re.match(r"dnsmasq(?:\[\d+\])?:\s*(possible DNS-rebind attack detected:.*)$", body):
        return {"component": "dns", "event": "warn", "verdict": "blocked", "msg": m[1]}
    if re.search(r"\b(IP6?)\s+\S+\s+>\s+\S+:", body):
        return _parse_packet_body("blocked", body)
    return {"component": "firewall", "event": "message", "message": body}


def _parse_pandora_body(body: str) -> dict[str, Any]:
    m = re.match(r"^([^:]+):\s*(.*)$", body)
    if not m:
        return {"component": "pandora", "event": "message", "message": body}
    comp, rest = m[1], m[2]
    if m_git := re.fullmatch(r"agent (fetch|push) \[([^\]]+)\]", comp):
        return _parse_legacy_agent_git(m_git[1], m_git[2], rest)
    if m_host := re.fullmatch(r"git (fetch|push) (\S+) \[([^\]]+)\]", comp):
        return {
            "component": f"git_{m_host[1]}",
            "event": rest,
            "remote": m_host[2],
            "repo": m_host[3],
        }
    if m_sess := _parse_legacy_session(comp, rest):
        return m_sess
    if m_ev := re.fullmatch(r"([a-z][a-z0-9_]*)(?:\s+(.*))?", rest):
        ev, tail = m_ev[1], m_ev[2]
        if tail is None or "=" in tail:
            fields: dict[str, Any] = dict(parse_fields(tail or ""))
            if isinstance(fields.get("exit"), str) and fields["exit"].isdigit():
                fields["exit"] = int(fields["exit"])
            out: dict[str, Any] = {"component": comp, "event": ev, **fields}
            if ev in _FAILED_EVENTS or (isinstance(out.get("exit"), int) and out["exit"] != 0):
                out["verdict"] = "failed"
            return out
    return {"component": comp, "event": "message", "message": rest}


def _parse_legacy_agent_git(kind: str, repo: str, rest: str) -> dict[str, Any]:
    comp = f"agent_{kind}"
    base: dict[str, Any] = {"component": comp, "repo": repo}
    if kind == "fetch":
        if rest == "served":
            return base | {"event": "served"}
        if rest == "stopped at session end":
            return base | {"event": "stopped", "reason": "session_end"}
        if rest.startswith("failed: "):
            return base | {"event": "failed", "verdict": "failed", "error": rest[8:]}
        return base | {"event": "message", "message": rest}
    if m := re.fullmatch(r"fetched (\S+): nothing new", rest):
        return base | {"event": "fetched", "remote": m[1], "status": "nothing_new"}
    if m := re.fullmatch(r"fetched (\S+): (\S+) (\S+)\.\.(\S+)", rest):
        return base | {"event": "fetched", "remote": m[1], "ref": m[2], "old": m[3], "new": m[4]}
    if rest.startswith("fetch stopped"):
        return base | {"event": "fetch_stopped", "reason": "session_end"}
    if rest.startswith("fetch failed: "):
        return base | {"event": "fetch_failed", "verdict": "failed", "error": rest[14:]}
    return base | {"event": "message", "message": rest}


def _parse_legacy_session(comp: str, rest: str) -> dict[str, Any] | None:
    if rest == "session started":
        return {"component": comp, "event": "session_started"}
    if rest.startswith("session started: "):
        return {"component": comp, "event": "session_started", "cmd": rest[17:]}
    if m := re.fullmatch(r"session ended \(exit (\d+)\)", rest):
        code = int(m[1])
        out: dict[str, Any] = {"component": comp, "event": "session_ended", "exit": code}
        if code != 0:
            out["verdict"] = "failed"
        return out
    if rest.startswith("session failed: "):
        return {"component": comp, "event": "session_failed", "verdict": "failed", "error": rest[16:]}
    return None


def is_blocked(source: str, ln: str) -> bool:
    """Whether a log line represents blocked/denied traffic, a DNS-rebind warning, or a failure."""
    rec = parse_record(source, ln)
    return rec.get("verdict") in ("blocked", "denied", "failed") or (
        source == "firewall" and rec.get("event") == "warn"
    )


def filter_lines(
    lines: Iterable[str],
    *,
    source: str = "firewall",
    since: float | None = None,
    until: float | None = None,
    blocked_only: bool = False,
) -> list[str]:
    """Filter log lines by time window (`since`/`until`) and/or `blocked_only`.
    Untimestamped legacy lines inherit the preceding line's timestamp."""
    kept: list[str] = []
    last_stamp: float | None = None
    for ln in lines:
        stamp = line_timestamp(ln)
        if stamp is not None:
            last_stamp = stamp
        else:
            stamp = last_stamp
        if since is not None and (stamp is None or stamp < since):
            continue
        if until is not None and stamp is not None and stamp > until:
            continue
        if blocked_only and not is_blocked(source, ln):
            continue
        kept.append(ln)
    return kept


def format_json(source: str, ln: str) -> str:
    """Format one log line as compact JSON."""
    return json.dumps(parse_record(source, ln), separators=(",", ":"), ensure_ascii=False)


def summarize(firewall_lines: Iterable[str], pandora_lines: Iterable[str]) -> str:
    """Summarize blocked/allowed targets, git transfers, sessions, and failures."""
    blocked: dict[str, Counter[str]] = {}
    allowed: dict[str, Counter[str]] = {}
    git: dict[str, Counter[str]] = {}
    sessions: dict[str, Counter[str]] = {}
    errors: Counter[str] = Counter()

    for ln in firewall_lines:
        rec = parse_record("firewall", ln)
        verdict = rec.get("verdict")
        if verdict in ("blocked", "denied"):
            target = _target_label(rec) or "(no host)"
            blocked.setdefault(target, Counter())[rec["component"]] += 1
        elif verdict == "allowed":
            target = _target_label(rec) or "(unknown)"
            allowed.setdefault(target, Counter())[rec["component"]] += 1

    for ln in pandora_lines:
        rec = parse_record("pandora", ln)
        comp, ev = rec["component"], rec["event"]
        if comp in ("agent_fetch", "agent_push", "git_fetch", "git_push"):
            bucket = git.setdefault(comp, Counter())
            bucket["total"] += 1
            if rec.get("verdict") == "failed":
                bucket["failed"] += 1
        if ev in ("session_started", "session_ended", "session_failed"):
            sb = sessions.setdefault(comp, Counter())
            sb[ev.removeprefix("session_")] += 1
            if ev == "session_ended" and rec.get("verdict") == "failed":
                sb["failed"] += 1
        elif rec.get("verdict") == "failed":
            errors[f"{comp}: {ev}"] += 1

    sections: list[str] = []
    if blocked:
        sections.append(_format_target_section("Blocked", blocked))
    if allowed:
        sections.append(_format_target_section("Allowed", allowed))
    if git:
        rows = []
        for comp in sorted(git):
            c = git[comp]
            suffix = f" ({c['failed']} failed)" if c["failed"] else ""
            rows.append(f"  {comp}: {c['total']}{suffix}")
        sections.append("Git:\n" + "\n".join(rows))
    if sessions:
        rows = []
        for comp in sorted(sessions):
            c = sessions[comp]
            parts = [f"{c[k]} {k}" for k in ("started", "ended", "failed") if c[k]]
            rows.append(f"  {comp}: {', '.join(parts)}")
        sections.append("Sessions:\n" + "\n".join(rows))
    if errors:
        rows = [f"  {label}: {n}" for label, n in sorted(errors.items(), key=lambda kv: (-kv[1], kv[0]))]
        sections.append("Errors:\n" + "\n".join(rows))
    return "\n\n".join(sections) + "\n" if sections else "No log entries.\n"


def _target_label(rec: dict[str, Any]) -> str | None:
    host = rec.get("host")
    if isinstance(host, str) and host and host != "-":
        return host
    target = rec.get("target")
    if isinstance(target, str) and target:
        return target
    if rec.get("event") == "warn" and isinstance(rec.get("msg"), str):
        return rec["msg"]
    return None


def _format_target_section(title: str, counts: dict[str, Counter[str]]) -> str:
    ranked = sorted(counts.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    rows = []
    for target, comp_counts in ranked:
        total = sum(comp_counts.values())
        detail = ", ".join(f"{c}: {n}" for c, n in sorted(comp_counts.items()))
        rows.append(f"  {total:>4}  {target} ({detail})")
    return f"{title}:\n" + "\n".join(rows)


def last(lines: list[_T], n: int | None) -> list[_T]:
    """The last n items; all of them for None."""
    return lines if n is None else lines[max(len(lines) - n, 0) :]


def merged_entries(firewall: Iterable[str], pandora: Iterable[str]) -> list[tuple[str, str]]:
    """Both logs as `(source, line)` pairs, in time order. Untimestamped lines keep their
    place after the line before them; on equal times firewall lines come first."""
    both = heapq.merge(
        _timed("firewall", firewall),
        _timed("pandora", pandora),
        key=lambda t: t[0],
    )
    return [(source, ln) for _, source, ln in both]


def merged(firewall: Iterable[str], pandora: Iterable[str]) -> list[str]:
    """Both logs prefixed, in time order. A line without a leading time (HAProxy's) keeps
    its place after the line before it; on equal times the firewall's come first."""
    return [PREFIX[source] + ln for source, ln in merged_entries(firewall, pandora)]


def _timed(source: str, lines: Iterable[str]) -> Iterator[tuple[str, str, str]]:
    stamp = ""
    for ln in lines:
        if m := _STAMP.match(ln):
            stamp = m[0]
        yield stamp, source, ln


def _split_complete(data: bytes) -> tuple[list[str], bytes]:
    if b"\n" not in data:
        return [], data
    idx = data.rfind(b"\n")
    return data[:idx].decode(errors="replace").split("\n"), data[idx + 1 :]


class Tail:
    """New lines of a log that rotates, as `tail -F`: from its end at creation; read_new
    returns them.

    WARN: a file rotated twice between two reads loses its lines (20m files: never)."""

    def __init__(self, path: Path, *, _file: BinaryIO | None = None, _buf: bytes = b""):
        self.path = path
        self._buf = _buf
        if _file is not None:
            self.file: BinaryIO | None = _file
        else:
            self.file = self._open()
            if self.file is not None:
                self.file.seek(0, os.SEEK_END)

    def _open(self) -> BinaryIO | None:
        try:
            return self.path.open("rb")
        except FileNotFoundError:
            return None

    def read_new(self) -> list[str]:
        """The lines written since the last call, those of a file since rotated away first."""
        data = self._buf + (self.file.read() if self.file is not None else b"")
        lines, self._buf = _split_complete(data)
        if self._replaced():
            if self._buf:
                lines.append(self._buf.decode(errors="replace"))
                self._buf = b""
            if self.file is not None:
                self.file.close()
            self.file = self._open()
            if self.file is not None:
                more, self._buf = _split_complete(self.file.read())
                lines.extend(more)
        return lines

    def _replaced(self) -> bool:
        try:
            now = self.path.stat()
        except FileNotFoundError:
            return False
        if self.file is None:
            return True
        then = os.fstat(self.file.fileno())
        return (now.st_ino, now.st_dev) != (then.st_ino, then.st_dev)
