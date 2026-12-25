"""The debugging mode of the interactive simulator (launch.py start --mode debug).

The guest runs only Arch and the desktop: no headset, no runtime, one picture of what one eye would see, and the mouse
stands for the user (desktop/src/psl-spaced/view.h). This file is the side of the developer: it builds the desktop from
the sources as they are now, hands the files to the guest (guest/debug.sh exchanges those that differ and restarts what
uses them), builds again whenever a source changes, and shows the log of the desktop in the terminal.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
PARTS = ("src", "pkgs/psl-desktop")     # of desktop/: what the package is made of
QUIET_S = 0.3                           # a source that changed last so long ago is not being written any more
ANSWER_S = 60                           # the guest exchanges files within a second or two; after so long something is said
LOG_LINE = re.compile(r"^\w{3} +\d+ [\d:.]+ (?P<who>[^\s\[:]+)(?:\[\d+\])?: (?P<text>.*)$")
# not shown in the terminal, only in results/log.txt: what always comes
DULL = {"systemd": re.compile(r"^(Starting|Started|Stopping|Stopped|Reached|Finished|Listening|Created|Closed|Removed|Reload)"
                              r"|: (Deactivated successfully|Consumed |Failed to read pids\.max )"),
        "dbus-broker-launch": re.compile(r"^(Service file |Policy to allow |Ready$)")}
# the keys of guest/debug.sh, all with Ctrl and Option: as sway calls them, as they are called here, what they do
KEYS = (("h", "H", "主页"), ("c", "C", "控制中心"), ("n", "N", "通知中心"), ("t", "T", "任务中心"),
        ("k", "K", "屏幕键盘"), ("i", "I", "换中英文"), ("w", "W", "关窗口"), ("Down", "↓", "最小化"), ("r", "R", "窗口归位"), ("s", "S", "截屏"),
        ("Up", "↑", "平行空间"), ("Left", "←", "上一个空间"), ("Right", "→", "下一个空间"), ("x", "X", "锁定"),
        ("Return", "回车", "旋钮按一下"), ("bracketleft", "[", "旋钮往回转"), ("bracketright", "]", "转旋钮"),
        ("j", "J", "功能键按一下"), ("e", "E", "功能键按四下"), ("minus", "-", "音量减"), ("equal", "=", "音量加"),
        ("l", "L", "看房间"), ("v", "V", "摘下或戴上头显"), ("y", "Y", "眼睛偏了"), ("u", "U", "眼睛又准了"),
        ("b", "B", "眼睛丢了"), ("m", "M", "手或手柄"), ("p", "P", "手心按钮"), ("o", "O", "能捏的地方画上框"),
        ("z", "Z", "放大"), ("0", "0", "头转回来"))


def keys_text():
    return "⌃⌥ 加：" + "、".join("%s %s" % (key, what) for _, key, what in KEYS)


# the largest picture a window can show whole on the screen, in pixels; 32: the title bar
SCREEN = """ObjC.import('Cocoa'); var s = $.NSScreen.mainScreen, v = s.visibleFrame.size, k = s.backingScaleFactor;
Math.floor(v.width * k) + ' ' + Math.floor((v.height - 32) * k)"""


def screen_room():
    """(width, height) for the picture in a window of QEMU on this Mac's screen, None: not known."""
    try:
        got = subprocess.run(["osascript", "-l", "JavaScript", "-e", SCREEN], capture_output=True, text=True, timeout=10)
        w, h = (int(v) for v in got.stdout.split())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return (w, h) if w > 0 and h > 0 else None


def window_size(wanted, usual, least, log):
    """The size of the picture in QEMU's own window, which is as large as the picture and stays so: what does not fit on
    the screen cannot be reached. Without a wish the usual size, or the largest of its shape that fits
    (least: what launch.py takes for a side)."""
    if not re.fullmatch(r"\d+x\d+", wanted or usual):
        return wanted                                       # check_size() says what is wrong with it
    room = screen_room()
    w, h = (int(v) for v in (wanted or usual).split("x"))
    if room is None or (w <= room[0] and h <= room[1]):
        return wanted or usual
    if wanted:
        log("%s 比这块屏幕放得下的（%dx%d）大，窗口有一截在屏幕外面，看不到也点不到。换小一点的 --size，或者用 PSLSim 的内嵌画面，"
            "它会缩放" % (wanted, *room))
        return wanted
    n = 16 * max(min(room[0], room[1] * w // h) // 16, -(-least * w // h // 16))
    size = "%dx%d" % (n, n * h // w // 2 * 2)
    log("屏幕放不下 %s 的窗口（能放 %dx%d），画面用 %s" % (usual, *room, size))
    return size


def sources(desktop):
    """{name: (time, size)} of the files the desktop is built from."""
    found = {}
    for part in PARTS:
        for folder, folders, names in os.walk(str(desktop / part)):
            folders[:] = [d for d in folders if not d.startswith((".", "__"))]
            for name in names:
                if name.startswith(".") or name.endswith(("~", ".swp", ".tmp")):
                    continue
                p = Path(folder, name)
                try:
                    st = p.stat()
                except OSError:
                    continue            # just gone
                found[str(p.relative_to(desktop))] = (st.st_mtime_ns, st.st_size)
    return found


def digest(desktop, names):
    h = hashlib.sha256()
    for name in sorted(names):
        try:
            data = (desktop / name).read_bytes()
        except OSError:
            data = b"gone"
        h.update(b"%s\0%d\0" % (name.encode(), len(data)) + data)
    return h.hexdigest()


def log_line(line):
    """A line of the guest's journal as it is shown, None: not worth it."""
    m = LOG_LINE.match(line.rstrip("\n"))
    if not m:
        return line.rstrip("\n") or None
    who, text = m["who"], m["text"]
    if who in DULL and DULL[who].search(text):
        return None
    return text if text.startswith(who + ": ") else "%s: %s" % (who, text)


def files_of(tree):
    return {"/" + str(p.relative_to(tree)): p for p in sorted(tree.rglob("*")) if p.is_file()}


def differing(new, old):
    """What to do to the tree old (None: there is none) to get new: the files that are gone, new or different."""
    has, now = files_of(old) if old else {}, files_of(new)
    return [name for name in has if name not in now] + [
        name for name, p in now.items() if name not in has or p.read_bytes() != has[name].read_bytes()
        or p.stat().st_mode != has[name].stat().st_mode]


class Desktop:
    """The sources, what has been built from them, and what the guest has of it."""

    def __init__(self, work, out, share, ctl, log, run_child):
        # the checkout the user edits: tools/workspace.py names it, else this file is in it (or in the copy that is built)
        repo = os.environ.get("PSL_ARCHIVE_REPO") or HERE.parent.parent
        self.dir = work / "desktop"
        if Path(repo, "desktop", PARTS[0]).is_dir():
            self.dir = Path(repo, "desktop")
        self.work, self.share, self.ctl, self.log, self.run_child = work, share, ctl, log, run_child
        self.built = out / "desktop"                        # built/root: the files of the package
        self.stamp = out / "desktop.sha256"
        self.n = 0                                          # what was handed over last
        self.waits = None                                   # (n, since when): the guest has not told yet
        self.late = False                                   # and that has been said
        self.guest_has = None                               # the last one it has told about
        self.seen = sources(self.dir)
        self.changed = None                                 # when a source changed that is not built yet
        self.names = set()
        self.vm_started = False
        self.why = None                                     # why it was not built, if it is not the sources
        self.log_at, self.log_part = 0, b""

    def psl(self, *args):
        psl = self.work / "devtools" / "bin" / "psl"
        return ([sys.executable, str(psl)] if psl.is_file() else [sys.executable, "-m", "psl"]) + list(args)

    def child(self, *args):
        return self.run_child(self.psl(*args), self.ctl, cwd=str(self.work / "devtools"),
                              env=dict(os.environ, PSL_WORK=str(self.work)))

    def vm(self):
        """The Builder VM stays on for the whole session: a build then takes seconds. None: a stop request came."""
        got = subprocess.run(self.psl("builder", "status", "--json"), capture_output=True, text=True,
                             cwd=str(self.work / "devtools"), env=dict(os.environ, PSL_WORK=str(self.work)))
        try:
            running = json.loads(got.stdout).get("running")
        except ValueError:
            running = False
        if running:
            return True
        if getattr(self.ctl, "stop", False):
            return None
        self.log("启动 Builder VM（调试模式一直用着它，结束时关掉）")
        self.vm_started = True              # also when this is interrupted: it may run by then
        rc = self.child("builder", "start")
        if rc:
            self.why = "Builder VM 开不起来，原因在上面的输出里，和源码没有关系"
        return None if rc is None else rc == 0

    def build(self):
        """True: built/root is what the sources say. False: it cannot be built. None: a stop request came."""
        self.why = None
        # what it is built with counts too: the script, the packages of the SDK root, and those of the image
        want = digest(self.dir, self.seen) + digest(self.work, [str(HERE / "build-desktop.sh"), "devtools/sdk/packages.lock",
                                                                "desktop/rootfs/packages.lock"])
        if self.stamp.is_file() and self.stamp.read_text().strip() == want and (self.built / "root").is_dir():
            return True
        ok = self.vm()
        if not ok:
            return ok
        self.stamp.unlink(missing_ok=True)
        shutil.rmtree(self.built, ignore_errors=True)
        self.built.mkdir(parents=True)
        mounts = ["-v", "%s:/pkg:ro" % (self.work / "desktop" / "cache" / "pkg")]
        for part in PARTS:
            mounts += ["-v", "%s:/desktop/%s:ro" % (self.dir / part, part)]
        rc = self.child("builder", "sdk-run", "--no-caches", "--name", "simulator-debug", *mounts, "-v", "%s:/s:ro" % HERE,
                        "-v", "%s:/out:out" % self.built, "--", "bash", "/s/build-desktop.sh")
        if rc is None:
            return None
        if rc or not (self.built / "root").is_dir():
            return False
        if sources(self.dir) == self.seen:                  # else something was saved while it was built: not known which is in it
            self.stamp.write_text(want + "\n")
        return True

    def tree(self, n):
        return self.share / ("desktop-%d" % n)

    def hand_over(self):
        self.show_update()                                  # an answer that came during the build
        self.n += 1
        new = self.tree(self.n)
        shutil.copytree(self.built / "root", new)
        # against what the guest has, and against what it may have taken without having told yet
        olds = [t for t in map(self.tree, range(self.guest_has or self.n, self.n)) if t.is_dir()]
        files = {f for old in olds or [None] for f in differing(new, old)}
        new.with_suffix(".list").write_text("".join(f + "\n" for f in sorted(files)))
        tmp = self.share / "desktop.tmp"
        tmp.write_text("%d\n" % self.n)
        tmp.rename(self.share / "desktop")                  # guest/debug.sh looks for it several times a second
        self.waits, self.late = (self.n, time.monotonic()), False

    # -- while the guest runs

    def early(self):
        """Called several times a second until the guest is ready. Once it has taken the first files changes count as well:
        what does not come up may just have been corrected."""
        if self.guest_has:
            self.tick()
        else:
            self.show_log()
            self.show_update()

    def tick(self):
        """Called several times a second: the log, what the guest has exchanged, and changes of the sources."""
        self.show_log()
        self.show_update()
        now, t = sources(self.dir), time.monotonic()
        if now != self.seen:
            self.names |= {n for n in set(now) | set(self.seen) if now.get(n) != self.seen.get(n)}
            self.seen, self.changed = now, t
        elif self.changed is not None and t - self.changed >= QUIET_S and (self.waits is None or self.late):
            self.changed = None
            self.log("源码改了（%s），重新构建" % "、".join(sorted(self.names)[:4]) + (" 等 %d 个文件" % len(self.names) if len(self.names) > 4 else ""))
            self.names = set()
            ok = self.build()
            if ok:
                self.hand_over()
            elif ok is not None:
                self.log("没有构建成：%s桌面还是原来的，再改源码时会再构建" % (self.why + "。" if self.why else ""))
                if self.ctl is not None:
                    self.ctl.error("desktop-build", "%s。桌面还是原来的" % (self.why or "改过的源码没有构建成，编译器说的在日志里"))

    def show_log(self):
        try:
            with open(self.share / "results" / "log.txt", "rb") as f:
                f.seek(self.log_at)
                data = f.read()
        except OSError:
            return
        self.log_at += len(data)
        lines = (self.log_part + data).split(b"\n")
        self.log_part = lines.pop()
        for line in lines:
            text = log_line(line.decode(errors="replace"))
            if text is not None:
                self.log(text)

    def show_update(self):
        if self.waits is None:
            return
        try:
            n, *files = (self.share / "results" / "update.txt").read_text().split("\n")
        except OSError:
            n, files = "", []
        took = time.monotonic() - self.waits[1]
        if n == str(self.waits[0]):
            files = [f for f in files if f]
            gone = [f for f in files if not (self.tree(self.n) / f[1:]).is_file()]
            new = [f for f in files if f not in gone]
            for i in range(1, self.n):
                shutil.rmtree(self.tree(i), ignore_errors=True)
            self.guest_has = self.n
            if n != "1":
                self.log("客体%s（%.1f 秒）" % ("，".join(
                    "%s：%s" % (what, " ".join(some[:6]) + (" 等 %d 个文件" % len(some) if len(some) > 6 else ""))
                    for what, some in (("换上了", new), ("去掉了", gone)) if some), took)
                         if files else "构建出来的文件和原来一样，没有换")
            self.waits = None
        elif took > ANSWER_S and not self.late and self.guest_has:
            self.log("客体 %d 秒没有换上新的文件，看 %s" % (ANSWER_S, self.share / "results" / "log.txt"))
            self.late = True                                # its answer still counts

    def close(self):
        """The Builder VM is switched off if it was started for this session and nothing else is built in it (--if-idle)."""
        if not self.vm_started:
            return
        self.vm_started = False
        self.log("关掉 Builder VM")
        # in a session of its own: a second Ctrl+C is not meant for it
        subprocess.run(self.psl("builder", "stop", "--if-idle"), cwd=str(self.work / "devtools"),
                       env=dict(os.environ, PSL_WORK=str(self.work)), stdin=subprocess.DEVNULL, start_new_session=True)


# ---------------------------------------------------------------- launch.py smoke --mode debug

class Guest:
    """The desktop in a running guest, as a test drives it: the mouse and the keyboard through QMP, questions through cmd/."""

    def __init__(self, s, qmp):
        self.s, self.q, self.n = s, qmp(s.qmp_path), 0
        self.w, self.h = (int(v) for v in s.args.size.split("x"))

    def run(self, script, timeout=20.0):
        """The output of a script the guest runs as root; `ctl` in it is psl-spacectl as the user of the desktop."""
        self.n += 1
        name = "smoke%d" % self.n
        f = self.s.share / "cmd" / (name + ".tmp")
        f.write_text("ctl() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl XDG_RUNTIME_DIR=/run/user/1000 "
                     "psl-spacectl \"$@\"; }\n" + script + "\n")
        f.rename(f.with_suffix(".sh"))
        out, end = self.s.share / "results" / ("cmd-%s.out" % name), time.monotonic() + timeout
        while time.monotonic() < end:
            if out.is_file():
                return out.read_text(errors="replace").rsplit("exit=", 1)[0].strip()
            time.sleep(0.05)
        raise RuntimeError("客体 %g 秒没有回答：%s" % (timeout, script))

    def until(self, script, test, timeout=30.0):
        end = time.monotonic() + timeout
        while True:
            got = self.run(script)
            if test(got):
                return got
            if time.monotonic() > end:
                raise RuntimeError("等了 %g 秒：%s 还是 %s" % (timeout, script, got[-300:] or "空的"))
            time.sleep(0.2)

    def point(self, x, y):
        self.q.cmd("input-send-event", events=[{"type": "abs", "data": {"axis": a, "value": int(v / size * 0x7fff)}}
                                               for a, v, size in (("x", x, self.w), ("y", y, self.h))])

    def click(self, node, region=""):
        x, y = (float(v) for v in self.until("ctl view where %s %s" % (node, region), lambda r: r.startswith("OK")).split()[1:3])
        self.point(x, y)
        self.q.button("left", True)
        self.q.button("left", False)

    def keys(self, *names):
        for name in names:
            self.q.key(name, True)
        for name in reversed(names):
            self.q.key(name, False)

    def picture(self, path):
        self.q.cmd("screendump", filename=str(path), format="png")


def shows(node):
    return lambda nodes: re.search(r'"id":"%s",[^}]*"visible":true' % re.escape(node), nodes) is not None


def smoke(s, qmp, ready_timeout):
    """From the start to a changed program in the running guest. True: all is as it should be."""
    res = s.out / "smoke-debug"
    shutil.rmtree(res, ignore_errors=True)
    res.mkdir()
    report, ok = {"size": s.args.size, "smp": s.args.smp, "mem": s.args.mem, "checks": []}, True

    def check(name, cond, detail=""):
        nonlocal ok
        ok = ok and bool(cond)
        report["checks"].append({"name": name, "ok": bool(cond), "detail": str(detail)})
        s.desktop.log("%s %s%s" % ("通过" if cond else "失败", name, "：%s" % detail if detail != "" else ""))

    g = None
    try:
        s.start("none")
        ready = s.watch(until="ready", timeout=ready_timeout)
        report["ready_s"] = round(time.time() - s.t_start, 1)
        check("启动到桌面出来", ready, "%.1f 秒" % report["ready_s"])
        if not ready:
            return False
        g = Guest(s, qmp)
        s.desktop.tick()
        check("程序坞在眼前", shows("dock")(g.run("ctl nodes")))
        g.picture(res / "1-start.png")
        g.until("ctl nodes", shows("library"))  # nothing is open: it comes up by itself
        g.click("dock", "library")
        g.until("ctl nodes", lambda n: not shows("library")(n))
        g.click("dock", "library")
        g.until("ctl nodes", shows("library"))
        check("鼠标点程序坞的按钮，主页开关", True)
        g.picture(res / "2-library.png")
        app = g.until("ctl nodes", lambda n: '"app:foot' in n)
        app = re.search(r'"(app:foot[^"]*)"', app)[1]
        g.click("library", app)
        g.until("ctl list", lambda l: re.search(r"^window id=foot .* uploads=[1-9]", l, re.M))
        check("点主页里的终端，窗口出来", True)
        time.sleep(1)
        for c in "echo psl":
            g.keys("spc" if c == " " else c)
        g.keys("shift", "dot")
        for c in "/tmp/typed":
            g.keys("slash" if c == "/" else c)
        g.keys("ret")
        check("键盘打进终端", g.until("cat /tmp/typed 2>/dev/null", bool) == "psl")
        g.picture(res / "3-terminal.png")
        g.keys("ctrl", "alt", "c")
        g.until("ctl nodes", shows("control"))
        check("⌃⌥C 打开控制中心", True)
        g.picture(res / "4-control.png")
        g.keys("ctrl", "alt", "c")
        g.until("ctl nodes", lambda n: not shows("control")(n))

        # what a changed source leads to, without changing one: the same files, one of them with something at the end
        def exchange(name, what, more=b"\n"):
            pid = g.run("pgrep -x %s" % what)
            f = s.desktop.built / "root" / name
            f.chmod(f.stat().st_mode | 0o200)
            with open(f, "ab") as o:
                o.write(more)
            t = time.monotonic()
            s.desktop.hand_over()
            while s.desktop.waits is not None and time.monotonic() < t + 30:
                s.desktop.tick()
                time.sleep(0.05)
            new = g.until("pgrep -x %s" % what, lambda p: p and p != pid)
            g.until("ctl nodes", shows("dock"))
            report["update_%s_s" % f.name] = round(time.monotonic() - t, 1)
            return new, "%.1f 秒" % (time.monotonic() - t)

        icon = "usr/share/psl/shell/icons/smoke.svg"        # comes with the first and goes with the second
        shutil.copy2(s.desktop.built / "root/usr/share/psl/shell/icons/home.svg", s.desktop.built / "root" / icon)
        for name, what, there in (("usr/bin/psl-shell", "psl-shell", "yes"), ("usr/bin/psl-spaced", "psl-spaced", "no")):
            took = exchange(name, what)[1]
            kept = "window id=foot " in g.until("ctl list", lambda l: "window id=" in l)
            got = g.run("[ -e /%s ] && echo yes || echo no" % icon)
            (s.desktop.built / "root" / icon).unlink(missing_ok=True)
            check("换上新的 %s，窗口还在" % what, kept and got == there, took)
        pid, took = exchange("etc/psl/desktop/desktop.env", "psl-spaced", b"PSL_SMOKE=1\n")
        check("换上新的 desktop.env，整个桌面重来", g.run("tr '\\0' '\\n' < /proc/%s/environ | grep -c PSL_SMOKE=1" % pid) == "1", took)
        s.desktop.stamp.unlink(missing_ok=True)             # built/root is not what the sources say any more
        g.picture(res / "5-updated.png")
        bad = [l for l in (s.share / "results" / "log.txt").read_text(errors="replace").splitlines()
               if re.search(r"AddressSanitizer|core dumped|dumped core|Failed with result|does not appear to be monospace", l)]
        check("日志里没有崩溃，终端的字体等宽", not bad, "；".join(bad[:3]))
        return ok
    except BaseException as e:
        check("没有中断", False, e if isinstance(e, (RuntimeError, OSError, EOFError)) else repr(e))
        if not isinstance(e, (RuntimeError, OSError, EOFError)):
            raise                                           # Ctrl+C, or a mistake in here
        return False
    finally:
        if g is not None:
            g.q.close()
        s.stop()
        s.desktop.close()
        shutil.copy2(s.share / "results" / "log.txt", res / "log.txt") if (s.share / "results" / "log.txt").is_file() else None
        report["pass"] = ok
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
        s.desktop.log("结果：%s，报告和画面在 %s" % ("PASS" if ok else "FAIL", res))
