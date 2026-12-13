#!/usr/bin/env python3
"""Minimal QMP client for run-guest.sh (Python 3 standard library only).

    qmp.py <socket> screendump <file.ppm>
    qmp.py <socket> powerdown
"""
import json
import socket
import sys


def cmd(sock, f, name, args=None):
    msg = {"execute": name}
    if args:
        msg["arguments"] = args
    sock.sendall((json.dumps(msg) + "\n").encode())
    while True:
        line = f.readline()
        if not line:
            raise SystemExit("QMP closed")
        r = json.loads(line)
        if "return" in r or "error" in r:
            return r


def main():
    path, what = sys.argv[1], sys.argv[2]
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(30)
    s.connect(path)
    f = s.makefile("r")
    f.readline()                                  # greeting
    cmd(s, f, "qmp_capabilities")
    if what == "screendump":
        r = cmd(s, f, "screendump", {"filename": sys.argv[3]})
    elif what == "powerdown":
        r = cmd(s, f, "system_powerdown")
    else:
        raise SystemExit("unknown command " + what)
    print(json.dumps(r))
    return 0 if "return" in r else 1


if __name__ == "__main__":
    sys.exit(main())
