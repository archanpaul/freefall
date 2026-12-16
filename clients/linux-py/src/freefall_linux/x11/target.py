"""`--private NAME` to one app instance (pid plus /proc start time); port of
target.rs.

Candidates are the processes that own a top-level window (X11) or an AT-SPI
application. NAME matches the process name (/proc/PID/comm), its
executable's file name, its X11 WM_CLASS or its AT-SPI application name,
case-insensitively; `pid:N` names one process. More than one instance is
refused: the user must pick one."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..privacy import TargetBinding


@dataclass
class Candidate:
    binding: TargetBinding
    names: list[str] = field(default_factory=list)


class TargetError(ValueError):
    pass


def resolve(query: str, candidates: list[Candidate]) -> TargetBinding:
    q = query.strip()
    if not q:
        raise TargetError("--private needs an app name")
    if q.startswith("pid:"):
        n = q[4:]
        if not n.isdigit():
            raise TargetError("pid:N needs a number")
        hits = {c.binding for c in candidates if c.binding.pid == int(n)}
    else:
        q = q.lower()
        hits = {c.binding for c in candidates if any(n.strip().lower() == q for n in c.names)}
    found = sorted(hits, key=lambda b: (b.pid, b.start_time))
    if len(found) == 1:
        return found[0]
    if not found:
        raise TargetError(f"--private {q}: no app with a window or accessibility tree has that name")
    pids = ", ".join(str(b.pid) for b in found)
    raise TargetError(f"--private {q}: {len(found)} running instances; pick one with --private pid:N ({pids})")


def merge(candidates: list[Candidate]) -> list[Candidate]:
    """Merge candidates of the same instance, keeping every name."""
    out: list[Candidate] = []
    for c in sorted(candidates, key=lambda c: (c.binding.pid, c.binding.start_time)):
        if out and out[-1].binding == c.binding:
            out[-1].names.extend(n for n in c.names if n not in out[-1].names)
        else:
            out.append(Candidate(c.binding, list(c.names)))
    return out
