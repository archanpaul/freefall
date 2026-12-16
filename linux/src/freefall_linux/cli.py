"""`freefall-linux`: the client's entry point.

`--fake` runs the fake backends anywhere (nothing is captured or touched).
Without it, the real X11 and AT-SPI backends run; on Wayland the client
refuses with a pointer to a nested X server.
"""

from __future__ import annotations

import sys

from . import runner
from .display import require_x11
from .transport import TransportError


def real_hooks_and_backends(a: runner.Args):
    """The real Linux backends for this run (X11 session only)."""
    require_x11()
    raise RuntimeError("the real X11 backends are not built yet; use --fake (see linux/README.md)")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        a = runner.parse_args(argv)
    except runner.UsageError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        if a.fake:
            backends, hooks = runner.fake_backends(a), runner.RunHooks()
        else:
            backends, hooks = real_hooks_and_backends(a)
            print(runner.disclosure(a), file=sys.stderr)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        runner.run_with_output(a, backends, hooks, lambda line: print(line, flush=True))
    except (runner.RunError, TransportError, RuntimeError) as e:
        # Lines already went to stdout, so a failed task still shows its results.
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
