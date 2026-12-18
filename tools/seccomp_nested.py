"""Writes src/pandora/data/seccomp/nested.json, the agent's seccomp profile with
nested_containers: Docker's default profile (moby/profiles at COMMIT) plus one rule that
allows the namespace and mount syscalls a rootless runtime needs without CAP_SYS_ADMIN.
Run from the repo root: python3 tools/seccomp_nested.py

WARN: the rest of the default's blocks (keyctl, bpf, io_uring, perf_event_open,
userfaultfd) are part of what nested_containers rests on (docs/explanation/docker-in-docker.md).
"""

import json
import urllib.request
from pathlib import Path

COMMIT = "9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae"  # 2026-11-10
URL = f"https://raw.githubusercontent.com/moby/profiles/{COMMIT}/seccomp/default.json"
OUT = Path("src/pandora/data/seccomp/nested.json")
# clone3 stays ENOSYS (the default's rule without CAP_SYS_ADMIN): runtimes fall back to clone
NESTED = [
    "unshare", "clone", "setns", "mount", "umount", "umount2", "pivot_root", "chroot",
    "mount_setattr", "move_mount", "open_tree", "fsopen", "fsconfig", "fsmount", "fspick",
    "sethostname", "setdomainname",
]  # fmt: skip


def main() -> None:
    with urllib.request.urlopen(URL, timeout=30) as r:
        profile = json.load(r)
    profile["syscalls"].append({"names": NESTED, "action": "SCMP_ACT_ALLOW"})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(profile, indent=1) + "\n")


if __name__ == "__main__":
    main()
