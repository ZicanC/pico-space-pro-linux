#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""check-boot.py - verdict of one drivers/test/b7/run-boot.sh run (stage B7).

  check-boot.py RUN_DIR MANIFEST.json SLOT MODE REFERENCE_CLI.txt

RUN_DIR holds serial.log, cli.transcript, cli.txt and kernel.txt of the run. Checks:
  guest   section UT B7BOOT: state booted, no error, the three PCIe images of SLOT sent with
          the manifest's sizes and version strings, counters, command line
  model   transcript: the three boot-img lines with verdict=ok and the manifest's length and
          CRC-32, the command line block's CRC = CRC of the text the guest reports, the
          handover, the handshake and 0xa55 only after it, no X line of the boot / hdma
          streams, AP -> Vivian data on read channels only
  after   the cli section has the same commands and exit codes as the reference run without
          a boot stage, and as many pose lines; kernel problem scan empty
Writes RUN_DIR/b7-check.txt (also printed); exit status 0 = every check passed.
"""
import json
import os
import re
import sys
import zlib

run, man_path, slot, mode, ref_cli = sys.argv[1:6]
man = json.load(open(man_path))
out, nfail = [], 0


def check(what, ok, detail=""):
    global nfail
    nfail += 0 if ok else 1
    out.append(f"{'PASS' if ok else 'FAIL'}  {what}" + (f"  [{detail}]" if detail and not ok else ""))
    return ok


def section(text, name):
    m = re.search(rf"-----BEGIN PSL UT {name}-----\n(.*?)-----END PSL UT {name}-----", text, re.S)
    return m.group(1) if m else None


serial = open(os.path.join(run, "serial.log"), errors="replace").read()
sec = section(serial, "B7BOOT")
check("section UT B7BOOT present", sec is not None)
kv = dict(l.split("=", 1) for l in (sec or "").splitlines() if "=" in l and not l.startswith("img_"))
imgs = {}
for l in (sec or "").splitlines():
    if l.startswith("img_"):
        name, rest = l.split(" ", 1)
        imgs[name[4:]] = dict(re.findall(r"(\w+)=(\S*)", rest))
entries = {m["name"]: m for m in man["images"] if m["slot"] == slot}
pcie = ["uboot", "kernel", "scp_fw"]

check("guest: state=booted", kv.get("state") == "booted", kv.get("state"))
check("guest: last_error=0, last_status=1", kv.get("last_error") == "0" and kv.get("last_status") == "1",
      f"{kv.get('last_error')} {kv.get('last_status')}")
check(f"guest: slot={slot} slot_used={slot}", kv.get("slot") == slot and kv.get("slot_used") == slot)
check("guest: stats requests=3 and nothing dropped / unsupported / failed",
      kv.get("stats") == "requests=3 dropped=0 unsupported=0 ignored=0 faults=0 reply_failed=0", kv.get("stats"))
check("guest: boot information: magic cleared, stage 1, last image 5",
      kv.get("boot_info", "").startswith("00000000") and kv.get("boot_info", "")[14:16] == "01"
      and kv.get("boot_info", "")[20:22] == "05", kv.get("boot_info"))
for n in pcie:
    e, g = entries[n], imgs.get(n, {})
    check(f"guest: img_{n}: bytes_sent={e['data_size']} version={e['version']} requests=1 status=0",
          g.get("bytes_sent") == str(e["data_size"]) and g.get("version") == e["version"]
          and g.get("requests") == "1" and g.get("status") == "0", str(g))
for n in ("sbl", "spl", "c_ddr"):
    check(f"guest: img_{n} not requested", imgs.get(n, {}).get("requests") == "0", str(imgs.get(n)))
cmdline = kv.get("cmdline", "")
check("guest: command line ends with the manifest's text",
      cmdline.endswith(man["cmdline"]) and kv.get("cmdline_bytes") == str(len(cmdline.encode())), cmdline)
if mode == "manual":
    check("guest (manual): offline before the trigger, hw=none, reset refused, bad input refused, boot accepted",
          kv.get("state_before") == "offline" and kv.get("hw") == "none" and kv.get("reset_cold_rc") != "0"
          and kv.get("slot_bogus_rc") != "0" and kv.get("boot_bogus_rc") != "0" and kv.get("slot_rc") == "0"
          and kv.get("cmdline_append_rc") == "0" and kv.get("boot_rc") == "0", str(kv))
klog = section(serial, "B7KLOG") or ""
check("guest: kernel log has the three image lines and 'booted'",
      len(re.findall(r"image \d \(\w+\) to 0x[0-9a-f]+: \d+ bytes", klog)) == 3 and "booted" in klog)

lines = [l.rstrip("\n") for l in open(os.path.join(run, "cli.transcript"), errors="replace")
         if l.strip() and not l.startswith("#")]
ev = []
for l in lines:
    p = l.split(" ", 4)
    if len(p) >= 4 and p[1] != "A":
        ev.append((p[1], p[2], p[3], dict(re.findall(r"(\S+?)=(\S*)", p[4] if len(p) > 4 else "")), l))
i_first_hand = next((i for i, e in enumerate(ev) if e[2] == "boot-handover"), len(ev))
all_ev = ev
if mode == "faults":
    ev = ev[:i_first_hand + 1] + [e for e in ev[i_first_hand + 1:] if e[1] != "boot" and e[1] != "hdma"]
bi = [e for e in ev if e[1] == "boot" and e[2] == "boot-img"]
check("model: three boot-img lines, images 3, 4, 5 in this order", [e[3].get("id") for e in bi] == ["3", "4", "5"],
      str([e[4] for e in bi]))
for e in bi:
    n = {"3": "uboot", "4": "kernel", "5": "scp_fw"}.get(e[3].get("id"))
    if not n:
        continue
    m = entries[n]
    check(f"model: image {e[3]['id']} verdict=ok exp=manifest len={m['data_size']} crc={m['crc32']}",
          e[3].get("verdict") == "ok" and e[3].get("exp") == "manifest"
          and int(e[3].get("len", "0"), 16) == m["data_size"] and e[3].get("crc") == m["crc32"], e[4])
    if n == "kernel":
        check("model: command line block: length and CRC-32 of the text the guest reports",
              e[3].get("cl_len") == str(len(cmdline.encode()))
              and e[3].get("cl_crc") == f"0x{zlib.crc32(cmdline.encode()):08x}", e[4])
def first(pred):
    return next((i for i, e in enumerate(ev) if pred(e)), None)
i_hand = first(lambda e: e[2] == "boot-handover")
i_hs = first(lambda e: e[1] == "hs" and e[3].get("state") == "req")
i_ready = first(lambda e: e[1] == "hs" and e[3].get("state") == "ready")
i_a55 = first(lambda e: e[1] == "rsc" and e[2] == "a55" and e[3].get("state") == "sent")
check("model: boot-handover mode=keep ok=4 fail=0",
      i_hand is not None and ev[i_hand][3] == {"mode": "keep", "ok": "4", "fail": "0"},
      ev[i_hand][4] if i_hand is not None else "missing")
check("model: handshake request, memory mode and 0xa55 only after the handover",
      None not in (i_hand, i_hs, i_ready, i_a55) and i_hand < i_hs < i_ready < i_a55,
      f"{i_hand} {i_hs} {i_ready} {i_a55}")
x = [e[4] for e in ev if e[0] == "X" and e[1] in ("boot", "hdma")]
check("model: no X line of the boot or hdma stream", not x, str(x[:3]))
starts = [e for e in ev if e[1] == "hdma" and e[2] == "start"]
check("model: HDMA doorbells on read channels only, all before the handover",
      starts and all(e[3].get("dir") == "rd" for e in starts)
      and all(i < i_hand for i, e in enumerate(ev) if e[1] == "hdma" and e[2] == "start"),
      f"{len(starts)} doorbells")
st = [e for e in ev if e[1] == "boot" and e[2] == "boot-req" and e[3].get("kind") == "status"]
check("model: one status request after image 5", len(st) == 1)

cli = open(os.path.join(run, "cli.txt")).read().splitlines() if os.path.exists(os.path.join(run, "cli.txt")) else []
ref = open(ref_cli).read().splitlines()
key = lambda t: [l for l in t if l.startswith("$ ") or l.startswith("rc=")]
check("after: cli commands and exit codes equal the reference run without a boot stage",
      cli and key(cli) == key(ref), str(key(cli)[:6]))
check("after: as many pose lines as the reference",
      sum(l.startswith("ts=") for l in cli) == sum(l.startswith("ts=") for l in ref) > 0)
check("after: every line that carries no timestamp equals the reference",
      [l for l in cli if not l.startswith("ts=")] == [l for l in ref if not l.startswith("ts=")])
kt = os.path.join(run, "kernel.txt")
kl = [l for l in open(kt).read().splitlines() if l and not l.startswith("#")] if os.path.exists(kt) else ["missing"]
check("after: kernel problem scan empty", not kl, str(kl[:3]))
check("after: psl-init done, all modules loaded",
      re.search(r"psl-init: done: modules ok=\d+ failed=0 payload_rc=0", serial) is not None)

if mode == "faults":
    fs = section(serial, "B7FAULT")
    check("faults: section UT B7FAULT present", fs is not None)
    fl = (fs or "").splitlines()
    fk = dict(l.split("=", 1) for l in fl if "=" in l and not l.startswith(("img_", "item ", "model:", "restart:")))
    fi = {l.split(" ", 1)[0][4:]: dict(re.findall(r"(\w+)=(\S*)", l)) for l in fl if l.startswith("img_")}
    items = [dict(re.findall(r"(\w+)=(\S*)", l)) for l in fl if l.startswith("item ")]
    model = dict(re.findall(r"(\w+)=(\S*)", next((l for l in fl if l.startswith("model:")), "")))
    check("faults: x-boot-restart accepted (9 items)", any(l.startswith("restart:") and "reply=ok 9" in l for l in fl),
          str(fl[:1]))
    check("faults: guest booted again, status 1 last",
          fk.get("state") == "booted" and fk.get("last_status") == "1", str(fk))
    check("faults: stats: 8 requests in all, 1 unsupported (command 9), 1 ignored (command 4), 1 fault (status 2)",
          fk.get("stats") == "requests=8 dropped=0 unsupported=1 ignored=1 faults=1 reply_failed=0", fk.get("stats"))
    check("faults: last_error is the unknown command (-95), recorded and not fatal",
          fk.get("last_error") == "-95 command", fk.get("last_error"))
    u, k5 = entries["uboot"], entries["scp_fw"]
    check("faults: image 3 served three times in all, image 5 twice",
          fi.get("uboot", {}).get("requests") == "3" and fi["uboot"].get("bytes_sent") == str(3 * u["data_size"])
          and fi.get("scp_fw", {}).get("requests") == "2" and fi["scp_fw"].get("bytes_sent") == str(2 * k5["data_size"]),
          str(fi))
    check("faults: model: every one of the 9 items closed with verdict ok",
          len(items) == 9 and all(i.get("verdict") == "ok" and i.get("closed") == "1" for i in items), str(items))
    check("faults: model: back in the running system, no unsolicited activity",
          model.get("state") == "run" and model.get("fail") == "0" and model.get("unsol") == "0", str(model))
    check("faults: model: the unanswered items are image 6, command 9, command 4",
          [e[3].get("kind") for e in all_ev if e[2] == "boot-noreply" and e[3].get("verdict") == "ok"] == ["dl", "raw", "raw"])

out.append(f"b7-check {os.path.basename(os.path.dirname(run + '/'))}: {len(out) - nfail} passed, {nfail} failed: "
           f"{'PASS' if not nfail else 'FAIL'}")
text = "\n".join(out) + "\n"
open(os.path.join(run, "b7-check.txt"), "w").write(text)
sys.stdout.write(text)
sys.exit(1 if nfail else 0)
