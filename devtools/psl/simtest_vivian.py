"""psl simtest --backend vivian-qemu：回放录制的后端换成 QEMU 里的 Vivian 设备模型。

对接清单：stages/stageB/docs/m4-replay.md 第 5 节；模拟器一侧的做法和实测结果：simulator/docs/qemu-vivian.md、
simulator/tests/qemu/run-vivian.sh。这里把同一件事放进 psl 的虚拟设备里做（systemd、套接字激活的 Monado、
包里的 psl-room-app），后端描述文件是 local/emu/backends/vivian-qemu-simreplay.json：

  - 录制由 QEMU 读：-device vivian-ep,sim-replay=/share/replay.bin。/share 是这次运行的共享目录
    out/simtest/<run_id>/vshare（psl emu start --share）。模型在启动时把整段读进内存，一个 QEMU 进程只放一遍，
    所以**每次回放前重启虚拟设备**：把要放的那一段拷成 vshare/replay.bin → psl emu stop → psl emu start。
    装好的包、送进去的录制、取回前的运行目录都在实例的覆盖层里，重启不丢。
  - 客体里是真正的设备节点，Monado 走 PICO_SWAN_SOURCE=device（psl-emu-copro 的 vivian-qemu.env），没有垫片，
    没有 copro-sim。psl-sim-replay 按 /etc/psl/emulator 认出这个后端，只写帧时钟那部分环境；这个后端没有显卡，
    它另给 Monado 写 XRT_COMPOSITOR_NULL=1。
  - IMU 要传感器的内核模块：psl-emu-vivian 的服务只加载默认的 9 个模块，另外三个（对接清单的 modules-b8.list）
    每次启动后在这里 modprobe，并等协处理器的设备节点出现再回放（不写死 sleep）。模块名和节点名来自后端描述的
    simtest 字段（extra_modules、wait_nodes）：协议知识留在 local/，这里不写。
  - 模型的记录文件（transcript）里出现 imu-not-taken = 模型拒收了 IMU 记录：simulator 的 judge-vivian.sh 把
    “没有这一行”当作必须成立的检查，这里照做，算在对应那次回放的检查项里。

检查项和 copro-sim 后端相同（psl simtest --list）。两次回放是不是逐条相同，仍然由 simulator 的 psl-sim compare 说了算。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from psl import common as C
from psl import simtest as S

NODE_WAIT = 120            # 模块加载后等设备节点的秒数


class VivianRun(S.Run):
    EMU_BACKEND = "vivian-qemu-simreplay"
    MARKER = "vivian-qemu"
    NEEDS = (S.PACKAGE, "psl-emu-vivian")

    def __init__(self, args):
        super().__init__(args)
        self.share = self.out / "vshare"
        self.cfg: Dict = {}
        self.boots = 0

    # ------------------------------------------------------------ 前提
    def prepare_backend(self) -> None:
        from psl import emu
        be = emu.load_backend(self.EMU_BACKEND)
        if not be.get("available"):
            raise S.Missing("后端 %s 标成了不可用" % self.EMU_BACKEND)
        self.cfg = dict(be.get("simtest") or {})
        for key in ("kernel", "kernel_modules"):
            p = C.WORK / str(be.get(key))
            if not p.exists():
                raise S.Missing("没有 %s（Stage B 的导出：stageb-qemu/out/export/emu）" % C.rel(p))
        if emu.default_runner() == "native":          # 原生运行方式：阶段 B 的 macOS 版 QEMU，不要镜像
            binary = emu.native_qemu_binary(be)
            problem = emu.check_model_qemu(binary)
            if problem:
                raise S.Missing(problem)
            self.info["model"] = {"runner": "native", "qemu_binary": emu._public_path(str(binary)),
                                  "qemu_binary_sha256": C.sha256_file(binary)}
            return
        image = emu.backend_image(be)
        cp = C.docker("image", "inspect", "--format", "{{.Id}}", image, check=False, capture=True)
        if cp.returncode != 0:
            raise S.Missing("没有 QEMU 镜像 %s（Stage B 构建：stageb-qemu/docker/build-emu-qemu.sh）" % image)
        self.info["model"] = {"runner": "docker", "image": image, "image_id": (cp.stdout or "").strip()}

    # ------------------------------------------------------------ 启动、重启
    def load(self, rec: str) -> None:
        """把要放的那一段放到共享目录里 QEMU 读的位置。"""
        self.share.mkdir(parents=True, exist_ok=True)
        self.share.chmod(0o755)
        dst = self.share / str(self.cfg.get("replay_file") or "replay.bin")
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copyfile(str(self.out / rec / "replay.bin"), str(tmp))
        tmp.replace(dst)

    def boot(self, fresh: bool = False) -> None:
        argv = ["emu", "start", "--name", S.INSTANCE]
        if fresh:
            argv += ["--fresh", "--backend", self.EMU_BACKEND, "--ssh-port", str(S.ssh_port()), "--share", str(self.share)]
        self.psl(*argv, timeout=1800)
        self.boots += 1
        if fresh:
            self.note_emu()
        self.check_marker()

    def start(self) -> None:
        self.started = True
        self.load("rec")
        self.boot(fresh=True)
        self.install()

    def reboot_with(self, rec: str) -> None:
        self.psl("emu", "stop", "--name", S.INSTANCE, timeout=600)
        self.load(rec)
        self.boot()
        self.ready()

    def ready(self) -> None:
        """这次启动之后：补上传感器的模块，等设备节点出现。"""
        mods = [m for m in self.cfg.get("extra_modules") or [] if re.match(r"^[A-Za-z0-9_-]+$", m)]
        nodes = [n for n in self.cfg.get("wait_nodes") or [] if re.match(r"^/dev/[A-Za-z0-9_]+$", n)]
        script = "; ".join(
            ["systemctl is-active psl-copro-vivian.service"]
            + ["sudo modprobe %s || echo modprobe-failed:%s" % (m, m) for m in mods]
            + ["i=0; while [ $i -lt %d ] && ! { %s; }; do sleep 1; i=$((i+1)); done; echo waited=$i"
               % (NODE_WAIT, " && ".join("[ -c %s ]" % n for n in nodes) or "true")]
            + ["ls -l %s 2>&1" % " ".join(nodes) if nodes else "true"])
        rc, out = self.guest(script, timeout=NODE_WAIT + 300)
        missing = [n for n in nodes if not re.search(r"^c.* %s$" % re.escape(n), out, re.M)]
        if "modprobe-failed" in out or missing:
            raise C.PslError("模型后端的设备节点没有就绪（缺 %s）：%s" % (" ".join(missing) or "-", S.last_lines(out, 4)))

    def transcript_rejects(self, run: str) -> int:
        """这次启动里模型的记录文件：留一份，数出拒收 IMU 记录的行数。没有记录文件返回 -1。"""
        from psl import emu
        name = str(self.cfg.get("transcript") or "")
        src = emu.instance_dir(S.INSTANCE) / name if name else None
        if not src or not src.is_file():
            return -1
        (self.out / "guest").mkdir(parents=True, exist_ok=True)
        dst = self.out / "guest" / ("model-transcript-%s.txt" % run)
        shutil.copyfile(str(src), str(dst))
        rx = re.compile(str(self.cfg.get("transcript_reject_regex") or "imu-not-taken"))
        with open(dst, encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if rx.search(line))

    # ------------------------------------------------------------ 回放
    def run_guest_part(self) -> None:
        self.push(self.out / "rec", "rec")
        self.push(self.out / "rec-changed", "rec-changed")
        self.guest("rm -rf ~/%s/runs; mkdir -p ~/%s/runs" % (S.GUEST_DIR, S.GUEST_DIR))
        for cid, rec, run in (("replay-1", "rec", "run1"), ("replay-2", "rec", "run2"),
                              ("replay-changed", "rec-changed", "run-changed")):
            self.reboot_with(rec)
            rc, out = self.guest_replay(cid, rec, run)
            st, why = S.judge_replay(rc, out)
            rejects = self.transcript_rejects(run)
            if st == "PASS" and rejects != 0:
                st = "FAIL"
                why += "；模型的记录文件%s" % ("没有找到" if rejects < 0 else "里有 %d 行 imu-not-taken（模型拒收了 IMU 记录）" % rejects)
            elif st == "PASS":
                why += "；模型没有拒收 IMU 记录"
            self.record(cid, st, why, self.replay_cmd(rec, run), rc)
        self.reboot_with("rec")
        rc, out = self.guest_replay("neg-noclock", "rec", "run-noclock", ("--no-clock",))
        st, why = S.judge_noclock(rc, out)
        self.transcript_rejects("run-noclock")
        self.record("neg-noclock", st, why, self.replay_cmd("rec", "run-noclock", ("--no-clock",)), rc)
        rc, out = self.guest("ls /run/psl-simulator/ 2>/dev/null | grep -c . ; systemctl is-active psl-copro-vivian.service; "
                             "systemctl --user is-active monado.socket; true")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        ok = len(lines) >= 3 and lines[0] == "0" and lines[1] == "active" and lines[2] == "active"
        self.record("restore", "PASS" if ok else "FAIL",
                    "环境文件 %s 个，psl-copro-vivian.service %s，monado.socket %s" % tuple((lines + ["?", "?", "?"])[:3]), "", rc)
        self.info["model"]["boots"] = self.boots
        if not self.pull("runs", self.out):
            C.warn("运行目录取不回来")
        for name in ("run1", "run2", "run-changed", "run-noclock"):
            src = self.out / "runs" / (name + ".monado.log")
            if src.is_file():
                shutil.move(str(src), str(self.out / "guest" / ("monado-%s.log" % name)))
