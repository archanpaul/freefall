"""`freefall-linux`: the client's entry point.

`--fake` runs the fake backends anywhere (nothing is captured or touched).
Without it, the real backends run: X11, or the desktop portals on Wayland,
and AT-SPI.
"""

from __future__ import annotations

import signal
import sys

from . import real, runner
from .ask import TerminalAsk
from .transport import TransportError


def exit_on_signals() -> None:
    """End through the normal cleanup on `kill` and on a closed terminal, as
    on Ctrl+C: the portal session closes and the frame reader stops."""

    def leave(sig, _frame) -> None:
        raise SystemExit(128 + sig)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, leave)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    exit_on_signals()
    try:
        a = runner.parse_args(argv)
    except runner.UsageError as e:
        print(e, file=sys.stderr)
        return 2
    r = None
    try:
        if a.fake:
            backends, hooks = runner.fake_backends(a), runner.RunHooks()
        else:
            r = real.build(a.mode, a.private, lambda line: print(line, file=sys.stderr, flush=True))
            backends, hooks = r.backends, r.hooks(a.mode)
            print(runner.disclosure(a, r.how_to_stop), file=sys.stderr)
        hooks.asker = TerminalAsk()
    except RuntimeError as e:
        if r is not None:
            r.close()
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        runner.run_with_output(a, backends, hooks, lambda line: print(line, flush=True))
    except (runner.RunError, TransportError, RuntimeError) as e:
        # Lines already went to stdout, so a failed task still shows its results.
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        if r is not None:
            r.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
