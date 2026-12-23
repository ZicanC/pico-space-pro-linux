#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""The application of the end-to-end test: runs in a terminal window, fills it with four coloured fields and writes
down what the terminal tells it: its size, the mouse (in pixels), the keys. One JSON object per line.

    foot -e python3 probe.py /tmp/probe.jsonl
"""
import fcntl, json, os, re, select, signal, struct, sys, termios, tty

FIELDS = ((178, 60, 54), (44, 132, 86), (52, 96, 182), (196, 160, 60))  # upper left, upper right, lower left, lower right
log = open(sys.argv[1], "a", buffering=1)


def say(**what):
    log.write(json.dumps(what) + "\n")


def draw(*_):
    rows, cols, w, h = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))
    left = cols // 2
    lines = []
    for r in range(rows):
        a, b = FIELDS[:2] if r < rows // 2 else FIELDS[2:]
        lines.append("\033[%d;1H\033[48;2;%d;%d;%dm%s\033[48;2;%d;%d;%dm%s" % (r + 1, *a, " " * left, *b, " " * (cols - left)))
    sys.stdout.write("\033[?25l" + "".join(lines) + "\033[0m")
    sys.stdout.flush()
    say(type="size", rows=rows, cols=cols, w=w, h=h)


def text_field(*_):
    """SIGUSR1: from now on (or no longer) this is a place to write: the input method is told, and what arrives is shown."""
    global writing
    writing = not writing
    sys.stdout.write("\033[?737769h\033[?25h\033[8;12H" if writing else "\033[?737769l\033[?25l")
    sys.stdout.flush()


writing = False
old = termios.tcgetattr(0)
tty.setraw(0)
signal.signal(signal.SIGWINCH, draw)
signal.signal(signal.SIGUSR1, text_field)
# The title; all mouse events, in pixels; no input method, so that the keyboard of the shell only comes when it is called.
sys.stdout.write("\033]2;Probe\007\033[?1003h\033[?1006h\033[?1016h\033[?737769l")
draw()
buf = b""
mouse = re.compile(rb"\033\[<(\d+);(-?\d+);(-?\d+)([Mm])")
try:
    while True:
        if not select.select([0], [], [])[0]:
            continue
        got = os.read(0, 4096)
        if not got:
            break
        buf += got
        while buf:
            m = mouse.match(buf)
            if m:
                say(type="mouse", button=int(m[1]), x=int(m[2]), y=int(m[3]), down=m[4] == b"M")
                buf = buf[m.end():]
            elif buf.startswith(b"\033[<") and len(buf) < 32:
                break  # the rest is still to come
            else:
                say(type="key", bytes=buf[:1].decode("latin-1"))
                if writing:
                    sys.stdout.buffer.write(buf[:1])
                    sys.stdout.flush()
                buf = buf[1:]
finally:
    termios.tcsetattr(0, termios.TCSADRAIN, old)
