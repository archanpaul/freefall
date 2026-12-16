"""Ask the user, in the terminal the client runs in, to approve one action.

The brain asks before a risky action (text with a line break may send a
message). Only a typed `y` or `yes` approves. Everything else declines: any
other answer, the end of input, no answer in time, no terminal."""

from __future__ import annotations

import os
import select
import sys
import termios
import time
from collections.abc import Callable

MAX_SHOWN = 2000
# The brain gives up at its own countdown: answer before that.
MARGIN_S = 1.0

YES = "yes"
NO = "you declined it"
NO_ANSWER = "no answer in time"
NO_TERMINAL = "no terminal to ask in"
STOPPED = "the run ended first"


def printable(text: str) -> str:
    """One line that cannot move the cursor, reorder text or fake a prompt."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text)


def shown(summary: str) -> str:
    s = printable(summary)
    if len(s) <= MAX_SHOWN:
        return s
    return f"{s[:MAX_SHOWN]}… ({len(s) - MAX_SHOWN} more characters not shown)"


class TerminalAsk:
    """One question at a time. `poll` never blocks, so the run goes on."""

    def __init__(self, fd: int | None = None, write: Callable[[str], None] | None = None) -> None:
        if fd is None:
            try:
                fd = sys.stdin.fileno()
            except (OSError, ValueError, AttributeError):
                fd = -1
        self.fd = fd
        self.write = write or (lambda s: print(s, end="", file=sys.stderr, flush=True))
        self.deadline = 0.0
        self.typed = b""

    def usable(self) -> bool:
        """A terminal that this process may read from right now. Reading from
        the background of a shell would stop the process instead."""
        try:
            return os.isatty(self.fd) and os.tcgetpgrp(self.fd) == os.getpgrp()
        except OSError:
            return False

    def ask(self, summary: str, seconds: float) -> str | None:
        """Put the question. The answer at once when it cannot be asked."""
        if not self.usable():
            return NO_TERMINAL
        left = max(0.0, seconds - MARGIN_S)
        try:
            # What was typed before the question is not an answer to it.
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except termios.error:
            return NO_TERMINAL
        self.typed = b""
        self.deadline = time.monotonic() + left
        self.write(f"\nFreefall wants to: {shown(summary)}\nAllow it? Type y, then Enter ({left:.0f} s) [y/N] ")
        return None

    def poll(self) -> str | None:
        """YES, or why not; None while there is no answer yet."""
        if not self.usable():
            return self._end(NO_TERMINAL)
        if time.monotonic() >= self.deadline:
            return self._end(NO_ANSWER)
        if not select.select([self.fd], [], [], 0)[0]:
            return None
        try:
            data = os.read(self.fd, 1024)
        except OSError:
            return self._end(NO_TERMINAL)
        self.typed += data
        if data and b"\n" not in self.typed:
            return None
        line, newline, _ = self.typed.partition(b"\n")
        return YES if newline and line.strip().lower() in (b"y", b"yes") else NO

    def cancel(self) -> None:
        self._end(STOPPED)

    def _end(self, why: str) -> str:
        self.write(f"\n({why})\n")
        return why
