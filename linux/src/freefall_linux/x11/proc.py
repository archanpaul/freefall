"""Process identity on Linux: a pid plus its start time from /proc, so a
reused pid never passes as the bound target (port of proc.rs)."""

from __future__ import annotations

import os


def start_time_from_stat(stat: str) -> int | None:
    """Field 22 (starttime, clock ticks since boot) of /proc/PID/stat. The
    command name (field 2) is in parentheses and may hold spaces or ')', so
    parse after the last ')'."""
    i = stat.rfind(")")
    if i < 0:
        return None
    # The rest starts at field 3 (state); starttime is field 22, index 19 here.
    rest = stat[i + 1 :].split()
    if len(rest) <= 19 or not rest[19].isdigit():
        return None
    return int(rest[19])


class ProcProbe:
    """Reads /proc."""

    def __init__(self, root: str = "/proc") -> None:
        self.root = root

    def start_time(self, pid: int) -> int | None:
        try:
            with open(f"{self.root}/{int(pid)}/stat", encoding="utf-8", errors="replace") as f:
                return start_time_from_stat(f.read())
        except OSError:
            return None


def exe_name(path: str) -> str | None:
    """File name of an executable path; drops the " (deleted)" suffix /proc adds."""
    path = path.removesuffix(" (deleted)")
    name = path.rsplit("/", 1)[-1]
    return name or None


def names(pid: int, root: str = "/proc") -> list[str]:
    """The names a process answers to for `--private`: /proc/PID/comm and the
    file name of /proc/PID/exe."""
    out: list[str] = []
    try:
        with open(f"{root}/{int(pid)}/comm", encoding="utf-8", errors="replace") as f:
            out.append(f.read().strip())
    except OSError:
        pass
    try:
        name = exe_name(os.readlink(f"{root}/{int(pid)}/exe"))
        if name and name not in out:
            out.append(name)
    except OSError:
        pass
    return [n for n in out if n]
