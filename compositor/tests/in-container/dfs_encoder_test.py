#!/usr/bin/env python3
"""DFS 编码器（pkgs/monado-pico/psl_dfs.h）对 AP 侧样本生成器的自洽性检查，不需要 QEMU。

把 psl_dfs.h 编成一个小程序（dfs_encoder_test.c），在一组注视点下跑，和
research/reverse-engineering/b15/ap_dfs_samples.py 算出来的结构逐字比较。两边都出自同一份 AP 侧记录
（b15-dfs-ap-side.md），所以这只说明“C 实现没有把记录抄错”，不是对格式本身的独立验证。

用法：dfs_encoder_test.py <psl_dfs.h 所在目录> <ap_dfs_samples.py 所在目录>
末尾一行 "RESULT dfs-encoder PASS|FAIL pass=N fail=M"。
"""
import importlib.util, os, struct, subprocess, sys, tempfile

def main():
    hdr_dir, ap_dir = sys.argv[1], sys.argv[2]
    here = os.path.dirname(os.path.abspath(__file__))
    passed = failed = 0
    def check(ok, what, detail=""):
        nonlocal passed, failed
        if ok: passed += 1
        else: failed += 1
        print("%s  %s%s" % ("PASS" if ok else "FAIL", what, ("  [" + detail + "]") if detail else ""))
        return ok
    ap_path = os.path.join(ap_dir, "ap_dfs_samples.py")
    if not check(os.path.exists(ap_path), "AP 侧样本生成器 ap_dfs_samples.py 在（只读）", ap_path):
        print("RESULT dfs-encoder FAIL pass=%d fail=%d" % (passed, failed)); return 1
    spec = importlib.util.spec_from_file_location("ap_dfs_samples", ap_path)
    ap = importlib.util.module_from_spec(spec); spec.loader.exec_module(ap)
    tmp = tempfile.mkdtemp()
    exe = os.path.join(tmp, "dfs_encoder_test")
    cc = subprocess.run(["cc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-I", hdr_dir, "-o", exe, os.path.join(here, "dfs_encoder_test.c")],
                        capture_output=True, text=True)
    if not check(cc.returncode == 0, "psl_dfs.h 单独编译通过（-Wall -Wextra -Werror，不依赖 Monado 和 Vulkan）", cc.stderr.strip()[:300]):
        print("RESULT dfs-encoder FAIL pass=%d fail=%d" % (passed, failed)); return 1

    def run(**env):
        e = {k: v for k, v in os.environ.items() if not k.startswith("PICO_SWAN_DFS")}
        e.update({"PICO_SWAN_DFS_" + k: v for k, v in env.items()})
        out = subprocess.run([exe], capture_output=True, text=True, env=e).stdout
        d = {}
        for line in out.splitlines():
            k, _, v = line.partition(" ")
            d[k] = v
        d["w"] = list(struct.unpack("<%dH" % ap.WORDS, bytes.fromhex(d["words"])))
        return d

    def ap_words(gx, gy):
        # AP 记录 §3.5：gx 给 yaml 的 x 方向（链路帧纵向），-gy 给 y 方向（横向）
        ax = ap.Axis(**ap.DEFAULT_X).update(gx); ay = ap.Axis(**ap.DEFAULT_Y).update(-gy)
        w, crc = ap.seal(ap.build_words(ax, ay))
        return w, ax, ay

    ref, ax0, ay0 = ap_words(0.0, 0.0)
    consts = ref[0x020 // 2:0x038 // 2]             # 运行时从样本生成器取，不写进本目录
    const_env = ",".join(str(v) for v in consts)

    # 1. 默认配置（占位常量）
    d = run()
    w = d["w"]
    check("warn" not in d, "默认配置没有告警")
    check(ap.check(w) == [], "默认配置：样本生成器的全部检查项通过（首尾标记、CRC、单调、末项、各区 4/2/1/2/4 倍）", "; ".join(ap.check(w)))
    diff = [i * 2 for i in range(ap.WORDS) if w[i] != ref[i]]
    check(set(diff) <= set(range(0x004, 0x008)) | set(range(0x020, 0x038)) and all(w[i] == 0 for i in range(0x020 // 2, 0x038 // 2)),
          "默认配置与最小有效样本只差两处：常量区 0x020–0x037（这里是占位 0）和由它带出的 CRC", "不同的偏移 %s" % ["0x%03x" % o for o in diff])
    sub = list(w); sub[0x020 // 2:0x038 // 2] = consts
    check(ap.seal(sub)[0] == ref, "把常量区换成样本的值再重算 CRC，结构与最小有效样本逐字相同")
    samples = {s["name"]: s for s, _ in ap.samples()}
    check(bytes.fromhex(samples["minimal-valid"]["words_hex"]) == struct.pack("<%dH" % ap.WORDS, *ref), "对照用的就是样本集里的 minimal-valid")

    # 2. 常量区经环境变量给出时，逐字相同（含 CRC），多个注视点
    bad = []; n = 0
    for gx in (-1.0, -0.7, -0.31, 0.0, 0.31, 0.7, 1.0):
        for gy in (-1.0, -0.5, 0.0, 0.5, 1.0):
            n += 1
            d = run(GAZE="%r,%r" % (gx, gy), META_CONST=const_env)
            want, ax, ay = ap_words(gx, gy)
            if d["w"] != want or "warn" in d:
                bad.append("(%g,%g)" % (gx, gy)); continue
            if d["pixels"] != "".join(str((v >> (2 * i)) & 3) for v in want for i in range(8)):
                bad.append("像素(%g,%g)" % (gx, gy)); continue
            px = ap.encode_pixels(want)
            if any((px[4 * k] == 255) != bool(int(c) & 1) or (px[4 * k + 1] == 255) != bool(int(c) & 2) for k, c in enumerate(d["pixels"])):
                bad.append("通道(%g,%g)" % (gx, gy)); continue
            # 网格顶点的展开位置：每个压缩边界正好落在对应的展开边界上，区内斜率 4/2/1/2/4
            for name, key, a in (("横", "hor", ay), ("纵", "ver", ax)):
                e = [float(x) for x in d[key].split()]
                c_px, u_px = a.compressed_px(), a.uncompressed_px()
                lo_c = lo_u = 0
                for zone, k in enumerate((4, 2, 1, 2, 4)):
                    for blk in range(lo_c // a.tile, c_px[zone] // a.tile + 1):
                        if e[blk] != lo_u + (blk * a.tile - lo_c) * k:
                            bad.append("%s向顶点(%g,%g) 块 %d" % (name, gx, gy, blk))
                    lo_c, lo_u = c_px[zone], u_px[zone]
                if len(e) != a.v + 1 or e[-1] != u_px[4]:
                    bad.append("%s向顶点数(%g,%g)" % (name, gx, gy))
    check(not bad, "%d 个注视点：常量区由 PICO_SWAN_DFS_META_CONST 给出时，结构、CRC、像素编码与样本生成器逐字相同，网格顶点落在各区边界上" % n, "; ".join(bad[:6]))
    d = run(GAZE="0.9,0.9", META_CONST=const_env)
    check(struct.pack("<%dH" % ap.WORDS, *d["w"]) == bytes.fromhex(samples["valid-gaze-corner"]["words_hex"]), "注视点 (0.9, 0.9) 与样本集里的 valid-gaze-corner 逐字相同")

    # 3. 居中分区 = AP 记录 §3.5 的表
    d = run()
    g = lambda off, cnt: [d["w"][(off + 2 * i) // 2] for i in range(cnt)]
    check(g(0x050, 5) == [128, 480, 1600, 1952, 2080] and g(0x03c, 5) == [512, 1216, 2336, 3040, 3552]
          and g(0x090, 5) == [160, 512, 1664, 2016, 2176] and g(0x046, 5) == [640, 1344, 2496, 3200, 3840],
          "居中分区的四组边界 = AP 记录 §3.5 表里的数", "横 %s→%s 纵 %s→%s" % (g(0x050, 5), g(0x03c, 5), g(0x090, 5), g(0x046, 5)))

    # 4. 环境变量写错：告警并保持默认，不产生别的结构
    for env, what in (({"GAZE": "2,0"}, "注视点越界"), ({"GAZE": "abc"}, "注视点不是数"), ({"META_CONST": "1,2,3"}, "常量区个数不对"),
                      ({"META_CONST": const_env + ",5"}, "常量区多一个"), ({"META_ROW": "left"}, "元数据行取值不认识"), ({"MIRROR": "z"}, "镜像取值不认识")):
        d2 = run(**env)
        check("warn" in d2 and d2["w"] == w, "环境变量写错（%s）→ 有告警，结构与默认相同" % what, d2.get("warn", "没有告警"))
    print("RESULT dfs-encoder %s pass=%d fail=%d" % ("PASS" if failed == 0 else "FAIL", passed, failed))
    return 0 if failed == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
