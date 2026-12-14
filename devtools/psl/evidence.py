"""psl evidence：每次验证运行留下的一条证据记录（格式、采集、报告）。

为什么有它：显示验证计划（stages/stageB/docs/display-plan.md "如何判断完成"）要求每次运行保留版本、输入摘要、
模式、预期与实际结果、失败阶段和复现命令，并且能看出失败落在合成器、通信还是图像处理哪一段。日志（logs/）是
给人翻的流水；证据记录是给机器比对、给报告汇总的结构化结果。

一条记录 = out/evidence/<run_id>/record.json（旁边可以放小的附件：裁剪图、RPC 序列）。字段（SCHEMA 1）：

  schema            "psl-evidence/1"
  run_id            <UTC 时间>-<kind>，也是目录名
  kind              selftest（21 步自测）| display（显示链路用例，psl displaytest）
  created_utc
  result            PASS | FAIL —— 只由真正执行了的项目决定；一个 PASS 都没有时是 NONE
  complete          False = 有跳过或待接入的项目：result 是 PASS 也不能当作"全部验证过"
  counts            {pass, fail, skip, pending}
  conclusion        {level, statement, assumptions[]} —— 这次通过能得出什么结论（计划里那张三行的表）：
                    synthetic（合成测试）| vendor-sample（独立原厂样本对照）| device（真机）
  versions          内核、模型、驱动、镜像、开发工具……见 collect_versions()；取不到的写 None，不编
  inputs            输入摘要：{digests{名字: sha256}, pattern{…}}
  mode              {backend, link, size, refresh_hz_nominal, path, capture}
  stages[]          链路上按数据流向排的检查点：{id, segment, title, expected, actual, status, artefacts[]}
                    segment ∈ SEGMENTS；status ∈ PASS | FAIL | SKIP | PENDING | NOT_RUN
  failed_stage      第一个 FAIL 的检查点 id（没有则 None）
  failed_segment    它所在的段：platform | transport | compositor | image
  steps[]           kind=selftest 时：{name, title, status, seconds, detail}
  skipped[]         跳过和待接入的项目及原因（给人看的清单；和 counts 对得上）
  repro[]           复现命令（从仓库根执行）
  log               这次运行的日志（相对 devtools/）

状态的含义（不许混）：
  PASS     执行了，符合预期
  FAIL     执行了，不符合
  SKIP     缺本地依赖（镜像、内核、包……），没有执行
  PENDING  待接入：测试写好了判据，但它要的接口还不存在（例如模型里的取帧点），没有执行
  NOT_RUN  前面的检查点失败了，没有走到
SKIP / PENDING / NOT_RUN 都不算通过。

段（failed_segment）怎么分——回答"坏在哪一段"：
  platform    虚拟设备本身：启动、装包、单元起来（不属于显示链路，但挡在前面）
  transport   通信：AP 内核驱动 ↔ 设备模型（服务查询、位姿、开关屏 RPC、帧有没有到模型）
  compositor  合成器：应用提交 → Monado → 合成器 → AP 侧扫描输出
  image       图像处理：模型收到帧以后的解释和左右眼输出（分眼、旋转、DFS 展开……）

只用标准库，兼容 Python 3.9。记录里不放原厂文件、设备标识、宿主的家目录路径。
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from psl import __version__
from psl import common as C

SCHEMA = "psl-evidence/1"
ROOT = C.OUT / "evidence"
KINDS = ("selftest", "display")
STATUSES = ("PASS", "FAIL", "SKIP", "PENDING", "NOT_RUN")
SEGMENTS = ("platform", "transport", "compositor", "image")
SEGMENT_TITLES = {"platform": "虚拟设备", "transport": "通信", "compositor": "合成器", "image": "图像处理"}
LEVELS = {
    "synthetic": "合成测试通过：在指明的布局和算法假设下，软件链路能工作",
    "vendor-sample": "独立原厂样本对照通过：已验证所测版本、模式及样本覆盖的行为",
    "device": "真机测试通过：可按实测范围更新硬件支持矩阵和版本门槛",
}
RUN_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]+(-[0-9]+)?$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


# ---------------------------------------------------------------- 检查点
def stage(sid: str, segment: str, title: str, expected: str, status: str = "NOT_RUN", actual: str = "",
          artefacts: Optional[Sequence[str]] = None) -> Dict:
    if segment not in SEGMENTS:
        raise ValueError("未知的段：%r" % segment)
    if status not in STATUSES:
        raise ValueError("未知的状态：%r" % status)
    return {"id": sid, "segment": segment, "title": title, "expected": expected, "actual": actual,
            "status": status, "artefacts": list(artefacts or [])}


def first_failure(stages: Sequence[Dict]) -> Optional[Dict]:
    for s in stages:
        if s["status"] == "FAIL":
            return s
    return None


def count(items: Sequence[Dict]) -> Dict[str, int]:
    """PASS/FAIL/SKIP/PENDING 的个数。NOT_RUN 不计（它只是 FAIL 的后果）。"""
    n = {"pass": 0, "fail": 0, "skip": 0, "pending": 0}
    for it in items:
        k = it["status"].lower()
        if k in n:
            n[k] += 1
    return n


def settle(stages: List[Dict], reached: Sequence[str], failed: Optional[str], detail: Dict[str, str],
           error: str = "") -> List[Dict]:
    """按一次运行实际走到哪里给检查点定状态。reached = 依次通过了的 id；failed = 出错时正在做的那个 id。
    已经标成 SKIP / PENDING 的不动（它们本来就没打算执行）；没走到的保持 NOT_RUN。"""
    for s in stages:
        if s["status"] in ("SKIP", "PENDING"):
            continue
        if s["id"] in reached:
            s["status"], s["actual"] = "PASS", detail.get(s["id"], s["actual"])
        elif s["id"] == failed:
            s["status"], s["actual"] = "FAIL", error or detail.get(s["id"], "")
        else:
            s["status"] = "NOT_RUN"
    return stages


# ---------------------------------------------------------------- 版本与输入
def _sha(path: Path) -> Optional[str]:
    try:
        return C.sha256_file(path) if path.is_file() else None
    except OSError:
        return None


def _kv_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def _work_path(v: str) -> Path:
    return Path(v) if os.path.isabs(v) else C.WORK / v


def source_commit() -> Dict:
    """源码检出的提交（构建副本不是 git 检出：tools/workspace.py 把主仓库的位置放在 PSL_ARCHIVE_REPO 里）。"""
    for cand in (os.environ.get("PSL_ARCHIVE_REPO"), str(C.DEVTOOLS.parent)):
        if not cand or not (Path(cand) / ".git").exists():
            continue
        try:
            def git(*a):
                return subprocess.run(["git", "-C", cand, *a], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      encoding="utf-8", timeout=30)
            head = git("rev-parse", "--short=12", "HEAD")
            if head.returncode != 0:
                continue
            dirty = git("status", "--porcelain", "--", "devtools", "stages/stageB", "compositor", "monado", "lib")
            return {"commit": head.stdout.strip(),
                    "dirty": bool(dirty.stdout.strip()) if dirty.returncode == 0 else None}
        except (OSError, subprocess.SubprocessError):
            continue
    return {"commit": None, "dirty": None}


def driver_source(work: Path) -> Dict:
    """模拟内核里的协处理器驱动从哪个提交取的。导出目录的 EXPORT-INFO.txt 有 driver_commit= 时用它；
    否则读构建脚本里固定的归档提交（只读）。两处都没有就是 None——不猜。"""
    info = _kv_file(work / "stageb-qemu" / "out" / "export" / "emu" / "EXPORT-INFO.txt")
    if info.get("driver_commit"):
        return {"commit": info["driver_commit"], "from": "EXPORT-INFO.txt"}
    script = work / "stageb-qemu" / "scripts" / "b10k-build.sh"
    try:
        m = re.search(r"^COMMIT=\$\{PSL_ARCHIVE_COMMIT:-([0-9a-f]{7,40})\}", script.read_text(), re.M)
    except OSError:
        m = None
    if m:
        return {"commit": m.group(1), "from": "stageb-qemu/scripts/b10k-build.sh（脚本里固定的归档提交；"
                                              "导出目录没有记录实际用的提交）"}
    return {"commit": None, "from": None}


def collect_versions(backend: Optional[Dict], work: Optional[Path] = None, docker: Optional[bool] = None) -> Dict:
    """这次运行用的东西各是哪一版。backend = 后端描述（psl emu）；None 时只记公共部分。
    docker：要不要向 Docker 查镜像号。缺省跟着模拟器的运行方式（psl emu 的 default_runner()）：原生运行时不问
    Docker（M5.8/M5.9：没装 Docker 或 Docker 卡住时，写记录不能跟着失败或挂住），镜像号记 None。"""
    work = work or C.WORK
    if docker is None:
        from psl import emu as _emu
        docker = _emu.default_runner() == "docker"
    sa = C.stagea_paths()
    v: Dict = {
        "devtools": dict(version=__version__, **source_commit()),
        "host": {"system": platform.system(), "machine": platform.machine(), "python": platform.python_version()},
        "images": {
            "rootfs_ext4_sha256": C.recorded_sha256(sa["rootfs_sums"], sa["rootfs_ext4"].name),
            "initramfs_sha256": C.recorded_sha256(sa["initramfs_sums"], sa["initramfs"].name),
            "sdk_image": C.image_id(C.SDK_IMAGE) if docker else None,
        },
        "kernel": None, "model": None, "drivers": None, "backend": None,
    }
    if not backend:
        return v
    v["backend"] = {"name": backend.get("name"),
                    "descriptor_sha256": C.sha256_text(json.dumps(backend, sort_keys=True, ensure_ascii=False))}
    kpath = backend.get("kernel")
    if kpath:
        kp = _work_path(kpath)
        info = _kv_file(kp.parent / "EXPORT-INFO.txt")
        rel = ""
        try:
            rel = (kp.parent / "kernelrelease").read_text().strip()
        except OSError:
            pass
        v["kernel"] = {"release": rel or info.get("kernelrelease"), "variant": info.get("variant"),
                       "built_utc": info.get("built_utc"), "image_sha256": _sha(kp),
                       "image_sha256_recorded": info.get("image_sha256"),
                       "config_sha256": _sha(kp.parent / ("config-" + rel)) if rel else None}
        mods = backend.get("kernel_modules")
        drv = driver_source(work)
        drv["modules_sums_sha256"] = _sha(kp.parent / "SHA256SUMS")
        drv["modules_list_sha256"] = _sha(kp.parent / "modules.list")
        drv["modules_dir"] = mods
        v["drivers"] = drv
    else:
        v["kernel"] = {"release": (sa["kernelrelease"].read_text().strip() if sa["kernelrelease"].is_file() else None),
                       "variant": "stageA test-kernel", "built_utc": None, "image_sha256": _sha(sa["kernel"]),
                       "image_sha256_recorded": None, "config_sha256": _sha(sa["kernel_config"])}
    img = backend.get("qemu_image") or C.EMU_IMAGE
    dev = [a for a in backend.get("qemu_args") or [] if not a.startswith("-")]
    v["model"] = {"qemu_image": img, "qemu_image_id": C.image_id(img) if docker else None,
                  "qemu_binary": backend.get("qemu_binary"), "devices": dev}
    return v


def collect_inputs(backend: Optional[Dict], work: Optional[Path] = None) -> Dict:
    """输入摘要：冻结的包清单和锁、测试画面客户端的包、测试画面本身的描述。"""
    work = work or C.WORK
    files = {
        "stageA/rootfs/packages.txt": C.STAGEA / "rootfs" / "packages.txt",
        "stageA/rootfs/packages.lock": C.STAGEA / "rootfs" / "packages.lock",
        "stageA/rootfs/local-packages.txt": C.STAGEA / "rootfs" / "local-packages.txt",
        "devtools/base/versions.lock": C.DEVTOOLS / "base" / "versions.lock",
    }
    pattern = None
    disp = ((backend or {}).get("selftest") or {}).get("display")
    if disp:
        pattern = {"client": disp.get("client"), "size": disp.get("size"), "viewports": disp.get("viewports")}
        ref = disp.get("test_package")
        if ref:
            p = _work_path(ref)
            if p.suffix == ".current" and p.is_file():
                p = p.parent / p.read_text().strip()
            files["test_package:" + p.name] = p
    return {"digests": {k: _sha(p) for k, p in files.items()}, "pattern": pattern}


def mode_of(backend: Optional[Dict]) -> Dict:
    """这次运行的显示模式。现有后端只有一种：bypass 链路、窗口路径、AP 侧截屏。"""
    disp = ((backend or {}).get("selftest") or {}).get("display")
    if not disp:
        return {"backend": (backend or {}).get("name"), "link": None, "size": None, "refresh_hz_nominal": None,
                "path": None, "capture": None}
    return {"backend": backend.get("name"), "link": disp.get("link", "bypass"), "size": disp.get("size"),
            "refresh_hz_nominal": disp.get("refresh_hz_nominal", 72), "path": disp.get("path", "window"),
            "capture": disp.get("capture", "ap-scanout：虚拟显卡的扫描输出（QEMU HMP screendump）")}


# ---------------------------------------------------------------- 记录
def new_run_id(kind: str, root: Optional[Path] = None, now: Optional[float] = None) -> str:
    base = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)), kind)
    root = root or ROOT
    rid, n = base, 1
    while (root / rid).exists():
        n += 1
        rid = "%s-%d" % (base, n)
    return rid


def make_record(kind: str, run_id: str, *, versions: Dict, inputs: Dict, mode: Dict, stages: Sequence[Dict],
                steps: Sequence[Dict] = (), skipped: Sequence[str] = (), repro: Sequence[str] = (),
                log: Optional[str] = None, level: str = "synthetic", assumptions: Sequence[str] = (),
                now: Optional[float] = None) -> Dict:
    if kind not in KINDS:
        raise ValueError("未知的 kind：%r" % kind)
    if level not in LEVELS:
        raise ValueError("未知的结论等级：%r" % level)
    n = count(list(stages) + list(steps))
    ff = first_failure(stages)
    result = "FAIL" if n["fail"] else ("PASS" if n["pass"] else "NONE")
    return {
        "schema": SCHEMA, "run_id": run_id, "kind": kind,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "result": result, "complete": not (n["skip"] or n["pending"] or n["fail"]) and result == "PASS",
        "counts": n,
        "conclusion": {"level": level, "statement": LEVELS[level], "assumptions": list(assumptions)},
        "versions": versions, "inputs": inputs, "mode": mode,
        "stages": list(stages), "failed_stage": ff["id"] if ff else None,
        "failed_segment": ff["segment"] if ff else None,
        "steps": list(steps), "skipped": list(skipped), "repro": list(repro), "log": log,
    }


def validate(rec: Dict) -> List[str]:
    """记录自洽吗。返回问题清单（空 = 没问题）。"""
    bad: List[str] = []
    if rec.get("schema") != SCHEMA:
        return ["schema 不是 %s：%r" % (SCHEMA, rec.get("schema"))]
    for key in ("run_id", "kind", "created_utc", "result", "complete", "counts", "conclusion", "versions", "inputs",
                "mode", "stages", "failed_stage", "failed_segment", "steps", "skipped", "repro"):
        if key not in rec:
            bad.append("缺字段 %s" % key)
    if bad:
        return bad
    if not RUN_ID_RE.match(str(rec["run_id"])):
        bad.append("run_id 的格式不对：%r" % rec["run_id"])
    if rec["kind"] not in KINDS:
        bad.append("未知的 kind：%r" % rec["kind"])
    seen = set()
    for s in rec["stages"]:
        if s.get("status") not in STATUSES:
            bad.append("检查点 %s 的状态不对：%r" % (s.get("id"), s.get("status")))
        if s.get("segment") not in SEGMENTS:
            bad.append("检查点 %s 的段不对：%r" % (s.get("id"), s.get("segment")))
        if s.get("id") in seen:
            bad.append("检查点 id 重复：%s" % s.get("id"))
        seen.add(s.get("id"))
        if s.get("status") in ("PASS", "FAIL") and not s.get("actual"):
            bad.append("检查点 %s 是 %s 却没有写实际结果" % (s.get("id"), s.get("status")))
        if not s.get("expected"):
            bad.append("检查点 %s 没有写预期" % s.get("id"))
    for s in rec["steps"]:
        if s.get("status") not in ("PASS", "FAIL", "SKIP", "PENDING"):
            bad.append("步骤 %s 的状态不对：%r" % (s.get("name"), s.get("status")))
    n = count(list(rec["stages"]) + list(rec["steps"]))
    if n != rec["counts"]:
        bad.append("counts 与各项状态对不上：%r ≠ %r" % (rec["counts"], n))
    want = "FAIL" if n["fail"] else ("PASS" if n["pass"] else "NONE")
    if rec["result"] != want:
        bad.append("result 应当是 %s：%r" % (want, rec["result"]))
    if rec["complete"] and (n["skip"] or n["pending"] or n["fail"] or rec["result"] != "PASS"):
        bad.append("complete=True，却有跳过、待接入或失败的项目")
    ff = first_failure(rec["stages"])
    if (ff["id"] if ff else None) != rec["failed_stage"] or (ff["segment"] if ff else None) != rec["failed_segment"]:
        bad.append("failed_stage / failed_segment 与检查点对不上")
    if n["skip"] + n["pending"] and not rec["skipped"]:
        bad.append("有跳过或待接入的项目，skipped 却是空的")
    if not rec["repro"]:
        bad.append("没有复现命令")
    if rec["conclusion"].get("level") not in LEVELS:
        bad.append("未知的结论等级：%r" % rec["conclusion"].get("level"))
    for k, d in (rec["inputs"].get("digests") or {}).items():
        if d is not None and not _SHA_RE.match(str(d)):
            bad.append("输入摘要 %s 不是 sha256：%r" % (k, d))
    home = str(Path.home())
    if home and home != "/" and home in json.dumps(rec, ensure_ascii=False):
        bad.append("记录里有宿主的家目录路径")
    return bad


def save(rec: Dict, root: Optional[Path] = None) -> Path:
    bad = validate(rec)
    if bad:
        raise C.PslError("证据记录不自洽，没有写入：%s" % "；".join(bad[:5]))
    d = (root or ROOT) / rec["run_id"]
    d.mkdir(parents=True, exist_ok=True)
    p = d / "record.json"
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return p


def load(run: str, root: Optional[Path] = None) -> Dict:
    root = root or ROOT
    if run == "latest":
        ids = list_runs(root)
        if not ids:
            raise C.PslError("还没有证据记录（%s）" % C.rel(root))
        run = ids[-1]
    p = Path(run)
    if not p.is_file():
        p = root / run / "record.json"
    if not p.is_file():
        raise C.PslError("没有这条证据记录：%s" % run)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise C.PslError("证据记录读不了（%s）：%s" % (p, e))


def list_runs(root: Optional[Path] = None) -> List[str]:
    root = root or ROOT
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if RUN_ID_RE.match(d.name) and (d / "record.json").is_file())


# ---------------------------------------------------------------- 报告
def _short(v, n: int = 12) -> str:
    return "—" if not v else (str(v).split(":")[-1][:n])


def headline(rec: Dict) -> str:
    n = rec["counts"]
    s = "%s %s  %s" % (rec["run_id"], rec["kind"], rec["result"])
    if rec["failed_stage"]:
        s += "（坏在 %s 段的 %s）" % (SEGMENT_TITLES.get(rec["failed_segment"], rec["failed_segment"]),
                                   rec["failed_stage"])
    elif n["fail"]:
        s += "（失败的是链路检查点以外的步骤）"
    s += "  通过 %d，失败 %d，跳过 %d，待接入 %d" % (n["pass"], n["fail"], n["skip"], n["pending"])
    if rec["result"] == "PASS" and not rec["complete"]:
        s += "  —— 不完整：跳过和待接入的不算通过"
    return s


def render(rec: Dict) -> str:
    v, m = rec["versions"], rec["mode"]
    k, mo, dr, im = v.get("kernel") or {}, v.get("model") or {}, v.get("drivers") or {}, v.get("images") or {}
    dt = v.get("devtools") or {}
    out = [headline(rec), ""]
    out.append("结论等级  %s —— %s" % (rec["conclusion"]["level"], rec["conclusion"]["statement"]))
    for a in rec["conclusion"]["assumptions"]:
        out.append("  假设：%s" % a)
    out += ["", "版本"]
    out.append("  开发工具  %s，源码提交 %s%s" % (dt.get("version"), dt.get("commit") or "未知",
                                           "（有未提交的改动）" if dt.get("dirty") else ""))
    out.append("  内核      %s（%s），Image %s" % (k.get("release") or "—", k.get("variant") or "—",
                                              _short(k.get("image_sha256"))))
    devs = " ".join(d.split(",")[0] for d in mo.get("devices") or []) or "—"
    if mo.get("runner") == "native":
        out.append("  模型      原生 %s，二进制 %s，-accel %s；%s" % (mo.get("qemu_binary") or "—",
                                                         _short(mo.get("qemu_binary_sha256")), mo.get("accel") or "—", devs))
    else:
        out.append("  模型      %s，镜像 %s；%s" % (mo.get("qemu_image") or "—", _short(mo.get("qemu_image_id")), devs))
    out.append("  驱动      提交 %s（来自 %s），模块摘要 %s" % (dr.get("commit") or "未知", dr.get("from") or "—",
                                                    _short(dr.get("modules_sums_sha256"))))
    out.append("  镜像      rootfs %s，initramfs %s，SDK %s" % (_short(im.get("rootfs_ext4_sha256")),
                                                           _short(im.get("initramfs_sha256")),
                                                           _short(im.get("sdk_image"))))
    out += ["", "模式      后端 %s，链路 %s，%s，标称 %s Hz，上屏 %s" % (
        m.get("backend") or "—", m.get("link") or "—",
        "×".join(str(x) for x in m.get("size") or []) or "—", m.get("refresh_hz_nominal") or "—",
        m.get("path") or "—"), "取帧      %s" % (m.get("capture") or "—"), "", "输入摘要"]
    for name, d in sorted((rec["inputs"].get("digests") or {}).items()):
        out.append("  %s  %s" % (_short(d), name))
    if rec["stages"]:
        out += ["", "链路检查点（按数据流向）"]
        for s in rec["stages"]:
            out.append("  %-7s %s %s %s" % (s["status"], C.pad(SEGMENT_TITLES[s["segment"]], 8),
                                           C.pad(s["id"], 14), s["title"]))
            out.append("            预期：%s" % s["expected"])
            if s["actual"]:
                out.append("            实际：%s" % s["actual"])
            for a in s["artefacts"]:
                out.append("            附件：%s" % a)
        out.append("")
        for seg in SEGMENTS:
            ss = [s for s in rec["stages"] if s["segment"] == seg]
            if ss:
                n = count(ss)
                nr = sum(1 for s in ss if s["status"] == "NOT_RUN")
                out.append("  %s 通过 %d，失败 %d，跳过 %d，待接入 %d，没走到 %d" % (
                    C.pad(SEGMENT_TITLES[seg], 8), n["pass"], n["fail"], n["skip"], n["pending"], nr))
    if rec["steps"]:
        out += ["", "步骤"]
        for s in rec["steps"]:
            out.append("  %-7s %s %s %7.1fs" % (s["status"], C.pad(s["name"], 10), C.pad(s.get("title") or "", 26),
                                              float(s.get("seconds") or 0)))
            if s["status"] != "PASS":
                out.append("            %s" % s.get("detail", ""))
    if rec["skipped"]:
        out += ["", "没有执行的（不算通过）"] + ["  " + x for x in rec["skipped"]]
    out += _render_display(rec.get("display") or {})
    out += ["", "复现（从仓库根）"] + ["  " + x for x in rec["repro"]]
    if rec.get("log"):
        out.append("日志      devtools/%s" % rec["log"])
    return "\n".join(out) + "\n"


def _render_display(disp: Dict) -> List[str]:
    """psl displaytest 的记录里 display 一节：各用例在哪里失败、DPU 模式（DFS 实验格式）的元数据、分区、各类区域的
    误差、各层的证据分量、M2 验收项的对应、与原厂的差异。"""
    if not disp:
        return []
    out: List[str] = []
    cases = disp.get("cases") or []
    if cases:
        out += ["", "用例（反向用例：第一处失败要正好是预期的检查点）"]
        for c in cases:
            out.append("  %-7s %s 预期失败于 %s，第一处失败 %s" % (c.get("status"), C.pad(c.get("name") or "", 18),
                                                         c.get("expect_fail_at") or "—（不许失败）",
                                                         c.get("first_failure") or "—"))
    dfs = disp.get("dfs")
    if dfs:
        out += ["", "DFS（%s；结论等级：%s）" % (dfs.get("format"), dfs.get("level"))]
        if "zones_equal_boot_preset" in dfs:
            out.append("  注视点 %s；帧内元数据里的分区%s模型的开机预设" % (
                dfs.get("gaze") or "—", "等于" if dfs["zones_equal_boot_preset"] else "不等于"))
        out += ["  元数据 CRC %s；%s；%s" % (dfs.get("meta_crc"),
                                        "与运行时日志里记的相同" if dfs.get("meta_equals_runtime_log") else "没有和运行时日志对上",
                                        "每帧每眼相同" if dfs.get("meta_same_in_all_frames") else "各帧或两眼不全相同")]
        for axis in ("x", "y"):
            z = (dfs.get("zones") or {}).get(axis)
            if z:
                out.append("  %s 方向：面板边界 %s，链路边界 %s，缩放比（Q12）%s" % (axis, z.get("panel"), z.get("link"),
                                                                    z.get("scale_q12")))
        if dfs.get("meta_values"):
            out.append("  172 个值：%s" % " ".join(str(v) for v in dfs["meta_values"]))
        lim = dfs.get("error_limit") or {}
        out.append("  误差上限（跑之前写定）：%s" % lim.get("rule"))
        for side, name in (("left", "左眼"), ("right", "右眼")):
            for cls, title in (("centre", "中心区（1:1）"), ("boundary", "分区边界"), ("periphery", "外围（2:1、4:1）")):
                e = ((dfs.get("errors") or {}).get(side) or {}).get(cls)
                if e:
                    out.append("  %s %s 最大误差 %s，平均 %s，超过上限 %s 个像素（%s 帧，每帧 %s 个像素%s）"
                               % (name, C.pad(title, 16), e.get("max_abs"), e.get("mean_abs"), e.get("over_limit"),
                                  e.get("frames"), e.get("pixels"), "；没有算完" if e.get("truncated") else ""))
        if dfs.get("errors_headroom") is not None:
            out.append("  量化余量 %s − 最大误差 %s = %s%s" % (lim.get("q_lsb"), dfs.get("errors_max_abs"),
                                                      dfs.get("errors_headroom"),
                                                      "（正好压线，没有余量）" if dfs.get("errors_headroom") == 0 else ""))
        rd = dfs.get("reference_decoder") or {}
        if rd.get("ran"):
            for eye, e in sorted((rd.get("eyes") or {}).items()):
                eq = next((v for k, v in e.items() if k.startswith("equals_model")), None)
                out.append("  宿主侧参考解码器 %s 眼：%s，与模型的输出%s" % (
                    eye, "×".join(str(x) for x in e.get("size") or []) or e.get("problem"),
                    "逐像素相同（顶部标记行除外）" if eq else "不同" if eq is False else "没有比较"))
        elif rd:
            out.append("  宿主侧参考解码器没有跑：%s" % rd.get("why"))
        if dfs.get("layers"):
            out.append("  各层的证据分量")
            for x in dfs["layers"]:
                out.append("    %s %s：%s" % ("独立验证" if x.get("independent") else "同源/自定", x.get("layer"), x.get("meaning")))
        if dfs.get("m2_acceptance"):
            out.append("  M2 验收项 → 检查点")
            for a in dfs["m2_acceptance"]:
                out.append("    %-16s %s → %s" % (a.get("status"), a.get("item"), "、".join(a.get("checkpoints") or []) or "—"))
    mr = disp.get("mr")
    if mr:
        out += ["", "MR 透视（%s；结论等级：%s）" % (mr.get("format"), mr.get("level")),
                "  实验格式（没有原厂证据）：%s" % "、".join(mr.get("experimental") or [])]
        fr = mr.get("frame")
        if fr:
            out.append("  显示帧 %s：模拟时间 %s ns（%s Hz），相机帧 左 %s / 右 %s，曝光时刻 %s ns，显示位姿取 %s ns 的头部样本"
                       % (fr.get("display_frame"), fr.get("sim_time_ns"), fr.get("hz"), fr["camera_frame"].get("L"),
                          fr["camera_frame"].get("R"), fr["camera_exposure_sim_time_ns"].get("L"),
                          fr["head_pose_sim_time_ns"].get("L")))
        out.append("  上限（跑之前写定）：%s" % (mr.get("limits") or {}).get("rule"))
        for side, name in (("left", "左眼"), ("right", "右眼")):
            for key, title in (("transparent", "全透明"), ("half", "半透明"), ("opaque", "全不透明")):
                e = ((mr.get("errors") or {}).get(side) or {}).get(key)
                if e:
                    out.append("  %s %s 最大偏差 %s，超过上限 %s 个（%s 帧，每帧 %s 个抽样点，上限 %s）"
                               % (name, C.pad(title, 8), e.get("max_abs"), e.get("bad"), e.get("frames"), e.get("samples"),
                                  e.get("limit")))
        if mr.get("throughput"):
            out.append("  吞吐（%s）" % mr.get("throughput_note"))
            for t in mr["throughput"]:
                sp = t.get("seconds_per_frame") or {}
                out.append("    %s %s：每帧中位数 %s 秒（%s–%s），宿主负载 %s" % (C.pad(t.get("segment") or "", 14), t.get("mode"),
                                                                    sp.get("median"), sp.get("min"), sp.get("max"),
                                                                    t.get("host_loadavg_1min")))
        ss = mr.get("screen_stages") or {}
        if "others" in ss:                            # 旧记录：只有 Gamma 一级做了端到端
            out.append("  屏端处理：Gamma %s；%s" % (ss.get("gamma"), ss.get("others")))
        else:
            out.append("  屏端处理（每次只开一级）：%s；%s" % (
                "、".join("%s %s" % (k, ss[k]) for k in ("chroma", "uniformity", "gamma", "tonemap", "lut3d") if k in ss),
                ss.get("note")))
        ml = mr.get("multi_layer") or {}
        if ml:
            out.append("  多图层（%s）：%s；上限 %s，离边界 %s 个像素以内不比" % (ml.get("pattern"), ml.get("status"), ml.get("limits"),
                                                                 ml.get("margin_px")))
            for side, title in (("left", "左眼"), ("right", "右眼")):
                for r, e in sorted(((ml.get("errors") or {}).get(side) or {}).items()):
                    out.append("    %s %s：最大偏差 %s，超限 %s 个（%s 帧，每帧 %s 个抽样点；上限 %s）" % (
                        title, r, e.get("max_abs"), e.get("bad"), e.get("frames"), e.get("samples"), e.get("limit")))
        om = mr.get("output_mode") or {}
        if om.get("hz_switch"):
            hs = om["hz_switch"]
            out.append("  刷新率切换时合成器的输出模式：%s" % ("换到了 90 Hz" if hs.get("switched") else "没有换（%s）" % hs.get("why")))
        if om.get("probe"):
            pr = om["probe"]
            out.append("  自定义 90 Hz 模式的试探（不参与判定）：%s" % (
                "没有做（%s）" % pr.get("why") if not pr.get("tried") else
                "请求 %s → %s，之后又来了 %s 帧%s" % ((pr.get("set") or {}).get("request"),
                                              "设上了" if pr.get("accepted") else "没有设上（%s）" % ((pr.get("set") or {}).get("reply") or "—"),
                                              pr.get("frames_after"), "；%s" % pr["problem"] if pr.get("problem") else "")))
        dp = mr.get("dpu")
        if dp:
            out.append("  DPU 的 MR 帧：链路帧 %s，面板 %s，眼图旋转 %s，帧内元数据有效 %s；%s" % (
                dp.get("link_size"), dp.get("panel_size"), dp.get("view_rot"), dp.get("meta_valid"), dp.get("note")))
        if mr.get("m3_acceptance"):
            out.append("  M3 验收项 → 用例和检查点")
            for a in mr["m3_acceptance"]:
                out.append("    %-16s %s → %s（%s）" % (a.get("status"), a.get("item"),
                                                     "、".join("%s=%s" % kv for kv in sorted((a.get("cases") or {}).items())) or "—",
                                                     "、".join(a.get("checkpoints") or []) or "—"))
    if disp.get("notes"):
        out += ["", "说明"] + ["  " + x for x in disp["notes"]]
    if disp.get("differences_from_vendor"):
        out += ["", "与原厂的差异"] + ["  - " + x for x in disp["differences_from_vendor"]]
    return out


# ---------------------------------------------------------------- 命令
def cmd_list(args) -> int:
    ids = list_runs()
    if not ids:
        C.info("还没有证据记录（%s）" % C.rel(ROOT))
        return 0
    for rid in ids[-args.last:] if args.last else ids:
        try:
            print(headline(load(rid)))
        except C.PslError as e:
            print("%s  读不了：%s" % (rid, e))
    return 0


def cmd_show(args) -> int:
    rec = load(args.run)
    bad = validate(rec)
    if args.json:
        print(json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render(rec), end="")
    if bad:
        C.die("这条记录不自洽：%s" % "；".join(bad))
    return 0


def cmd_check(args) -> int:
    """给脚本用：记录自洽、结果是 PASS 时退出码 0；--complete 时还要求没有跳过和待接入的项目。"""
    rec = load(args.run)
    bad = validate(rec)
    if bad:
        C.die("记录不自洽：%s" % "；".join(bad))
    print(headline(rec))
    if rec["result"] != "PASS":
        return 1
    if args.complete and not rec["complete"]:
        return 4
    return 0


def register(sub) -> None:
    p = sub.add_parser("evidence", help="验证运行留下的证据记录：列出、查看、检查",
                       description="psl selftest 和 psl displaytest 每次运行在 out/evidence/<run_id>/record.json "
                                   "留一条记录：版本、输入摘要、模式、预期与实际、失败阶段（落在合成器、通信还是"
                                   "图像处理）和复现命令。")
    s = p.add_subparsers(dest="evidence_cmd", metavar="<子命令>")
    q = s.add_parser("list", help="列出记录（每条一行）")
    q.add_argument("--last", type=int, default=0, metavar="N", help="只列最近 N 条")
    q.set_defaults(func=cmd_list)
    q = s.add_parser("show", help="查看一条记录")
    q.add_argument("run", nargs="?", default="latest", help="run_id、record.json 的路径，或 latest（默认）")
    q.add_argument("--json", action="store_true", help="输出原始 JSON")
    q.set_defaults(func=cmd_show)
    q = s.add_parser("check", help="退出码：0 = PASS；1 = 不是 PASS；4 = PASS 但有跳过或待接入（要给 --complete）")
    q.add_argument("run", nargs="?", default="latest")
    q.add_argument("--complete", action="store_true", help="有跳过或待接入的项目时退出码 4")
    q.set_defaults(func=cmd_check)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])
