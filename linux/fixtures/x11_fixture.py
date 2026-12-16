"""Raw X11 windows for the Private-mode end-to-end tests: apps that, unlike a
toolkit, leave parts of their windows undrawn.

    python x11_fixture.py undrawn|child|corners|two|other

Prints its pid once the windows are mapped. Commands on stdin, each answered
with "ok": `draw` fills every window, `resize` grows the first one, `destroy`
destroys the first one. Exits when stdin closes. Runs in the client's venv (xcffib).
"""

import os
import sys

import xcffib
import xcffib.xproto as xp

BLUE, GREEN, RED = 0x2050C0, 0x20C020, 0xE02020


def main():
    c = xcffib.connect()
    screen = c.get_setup().roots[c.pref_screen]
    pid_atom = c.core.InternAtom(False, 11, "_NET_WM_PID").reply().atom
    wins = []  # (id, width, height)

    def window(parent, x, y, w, h, background=None):
        i = c.generate_id()
        mask, values = (0, []) if background is None else (xp.CW.BackPixel, [background])
        c.core.CreateWindow(0, i, parent, x, y, w, h, 0, xp.WindowClass.InputOutput, screen.root_visual, mask, values)
        if parent == screen.root:
            c.core.ChangeProperty(xp.PropMode.Replace, i, pid_atom, xp.Atom.CARDINAL, 32, 1, [os.getpid()])
        c.core.MapWindow(i)
        wins.append((i, w, h))
        return i

    def fill(win, x, y, w, h):
        gc = c.generate_id()
        c.core.CreateGC(gc, win, xp.GC.Foreground, [BLUE])
        c.core.PolyFillRectangle(win, gc, 1, [xp.RECTANGLE.synthetic(x, y, w, h)])
        c.core.FreeGC(gc)

    kind = sys.argv[1]
    if kind in ("undrawn", "corners"):  # never draws, or only on `draw`
        window(screen.root, 600, 400, 300, 200)
    elif kind == "child":  # draws the window, not the child inside it
        window(window(screen.root, 600, 400, 300, 200, BLUE), 50, 50, 200, 100)
    elif kind == "two":  # a small window, and a large one over it
        window(screen.root, 700, 450, 100, 80, GREEN)
        window(screen.root, 600, 400, 300, 200, BLUE)
    elif kind == "other":  # another app, over the middle of the windows above
        window(screen.root, 690, 460, 120, 80, RED)
    else:
        sys.exit(f"unknown kind {kind}")
    c.core.GetInputFocus().reply()
    print(os.getpid(), flush=True)

    for line in sys.stdin:
        command = line.strip()
        if command == "draw" and kind == "corners":
            fill(wins[0][0], 0, 0, 20, 20)
            fill(wins[0][0], 280, 180, 20, 20)
        elif command == "draw":
            for win, w, h in wins:
                fill(win, 0, 0, w, h)
        elif command == "resize":
            win, w, h = wins[0]
            wins[0] = (win, w + 40, h + 40)
            c.core.ConfigureWindow(win, xp.ConfigWindow.Width | xp.ConfigWindow.Height, [w + 40, h + 40])
        elif command == "destroy":
            c.core.DestroyWindow(wins.pop(0)[0])
        c.core.GetInputFocus().reply()
        print("ok", flush=True)


if __name__ == "__main__":
    main()
