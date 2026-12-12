#!/usr/bin/env python3
"""B15 Vivian 侧：DFS 元数据合成样本生成器（实验格式）。

依据 research/reverse-engineering/b15-dfs-vivian-side.md。只用标准库。

样本是“元数据结构”这一层的字节串和数值表，不是一帧画面。元数据在像素里
怎样摆放、怎样由像素解出，Vivian 侧没有证据，这里不生成也不假设。输出因此
是实验格式，不能当作原厂兼容的输入使用。

样本完全由本脚本按参数算出，不含任何原厂文件内容。默认的分区布局是脚本
自己选的一组满足尺寸约束的数，故意不取原厂预设的边界。

用法：
    python3 vivian_dfs_samples.py                # 写到新建的临时目录
    python3 vivian_dfs_samples.py --out DIR      # 写到指定目录
    python3 vivian_dfs_samples.py --selfcheck    # 只自检，不写文件
"""

import argparse
import hashlib
import json
import struct
import sys
import tempfile
import zlib
from pathlib import Path

# ---------------------------------------------------------------------------
# 结构布局。元素下标，一共 172 个。字段名取自 VstService 调试信息里的
# struct dpu_meta_data（vivianvst.h 第 535 行），见记录第 5 节。
# ---------------------------------------------------------------------------
N_ELEMS = 172
I_START = 0        # start_info[4]：[0] 标记，[1] 0，[2] CRC 低 16 位，[3] CRC 高 16 位
I_DPU_MODE = 4
I_GP_MODE = 5
I_FS_MODE = 6
I_BMW_MODE = 7
I_DPU_INFO = 8     # dpu_info[20]
I_HO_UNIT = 28
I_VO_UNIT = 29
I_TCXO = 30        # tcxo[5]：输出侧各区右边界（累计）
I_TCYO = 35        # tcyo[5]
I_TCXI = 40        # tcxi[32]：输入侧各区右边界（累计），只用前 5 个
I_TCYI = 72        # tcyi[32]
I_SFX = 104        # sfx[32]：各区缩放比，Q12
I_SFY = 136        # sfy[32]
I_END = 168        # end_info[4]：[0] 标记，其余 0

MARK = 240         # start_info[0] 和 end_info[0] 的取值
SF_ONE = 4096      # Q12 的 1.0，表示输入输出 1:1
CRC_FIRST, CRC_LAST = 4, 168   # CRC 覆盖元素 [4, 168)，按 u16 小端序列化

U16_BYTES = N_ELEMS * 2        # 344：md 预设和 BIST 编码器使用的长度（86 个 32 位字）
U32_BYTES = N_ELEMS * 4        # 688：struct dpu_meta_data 的大小

# 设备尺寸。都来自 Vivian 侧 json 的 pkg 段和 DSI 配置，属于格式常量。
EYE_IN_W, EYE_IN_H = 2080, 2176      # 每眼输入
EYE_OUT_W, EYE_OUT_H = 3552, 3840    # 每眼 DFS 输出
CP_IN_W, CP_IN_H = 2720, 3056        # 相机通路输入，只用来填 dpu_info
TILE_N = 32                          # 输出按 32×32 均分时的块数

# 脚本自选的 5 区布局（输出侧各区宽度），不是原厂预设。
# 约束：各区宽度之和等于输出尺寸；乘以缩放比后之和等于输入尺寸。
ZONES_X = (448, 800, 1056, 800, 448)
ZONES_Y = (576, 800, 1088, 800, 576)
ZONE_SF = (1024, 2048, 4096, 2048, 1024)   # 0.25, 0.5, 1, 0.5, 0.25


def crc_words(elems):
    """按记录第 5.4 节算校验：标准 CRC-32，覆盖元素 4..167，每个元素取低 16 位、小端。"""
    data = b"".join(struct.pack("<H", v & 0xFFFF) for v in elems[CRC_FIRST:CRC_LAST])
    crc = zlib.crc32(data) & 0xFFFFFFFF
    return crc & 0xFFFF, crc >> 16


def seal(elems):
    """写入首尾标记和 CRC。"""
    elems = list(elems)
    elems[I_START:I_START + 4] = [MARK, 0, 0, 0]
    elems[I_END:I_END + 4] = [MARK, 0, 0, 0]
    lo, hi = crc_words(elems)
    elems[I_START + 2] = lo
    elems[I_START + 3] = hi
    return elems


def cumulative(widths):
    out, acc = [], 0
    for w in widths:
        acc += w
        out.append(acc)
    return out


def input_bounds(zones_out, sf):
    """输入侧累计边界：每区输入宽度 = 输出宽度 × sf / 4096，必须整除。"""
    widths = []
    for w, s in zip(zones_out, sf):
        num = w * s
        if num % SF_ONE:
            raise ValueError(f"区宽 {w} 乘缩放比 {s} 不是整像素")
        widths.append(num // SF_ONE)
    return cumulative(widths)


def build_valid(zones_x=ZONES_X, zones_y=ZONES_Y, sf=ZONE_SF):
    """最小有效样本：5×5 分区，每眼 2080×2176 展开到 3552×3840。"""
    e = [0] * N_ELEMS
    e[I_DPU_MODE] = 1      # 含义未解出，取原厂 5×5 预设里出现的值
    e[I_GP_MODE] = 1       # 同上
    e[I_FS_MODE] = 2       # 5×5 分区预设里都是 2
    e[I_BMW_MODE] = 0
    # dpu_info：[4..7] 的含义已确认（每眼输入和 DFS 输出尺寸）。
    # [8..19] 的含义是推测，这里按 json 里 pkg 段尺寸键的顺序填设备的管线尺寸。
    info = [0, 0, 0, 0,
            EYE_IN_W, EYE_IN_H, EYE_OUT_W, EYE_OUT_H,
            CP_IN_W, CP_IN_H,
            EYE_OUT_W, EYE_OUT_H, EYE_OUT_W, EYE_OUT_H,
            EYE_OUT_W, EYE_OUT_H, EYE_OUT_W, EYE_OUT_H,
            EYE_OUT_W // 3, EYE_OUT_H // 3]
    e[I_DPU_INFO:I_DPU_INFO + 20] = info
    e[I_HO_UNIT] = EYE_OUT_W // TILE_N    # 111
    e[I_VO_UNIT] = EYE_OUT_H // TILE_N    # 120
    e[I_TCXO:I_TCXO + 5] = cumulative(zones_x)
    e[I_TCYO:I_TCYO + 5] = cumulative(zones_y)
    e[I_TCXI:I_TCXI + 5] = input_bounds(zones_x, sf)
    e[I_TCYI:I_TCYI + 5] = input_bounds(zones_y, sf)
    e[I_SFX:I_SFX + 5] = sf
    e[I_SFY:I_SFY + 5] = sf
    return seal(e)


def validate(elems):
    """实验用的参考校验器。返回问题列表，每项是 (依据, 说明)。

    依据为“确认”的规则在 Vivian 侧软件里有对应的检查；“实验”是本项目为
    参考解码器自定的规则，Vivian 侧硬件是否这样检查没有证据。
    只处理 5×5 分区（fs_mode 为 2）。整幅一个缩放比的写法不在这里处理。
    """
    issues = []
    if len(elems) != N_ELEMS:
        issues.append(("确认", f"元素个数 {len(elems)}，应为 {N_ELEMS}"))
        return issues
    if elems[I_START] != MARK or elems[I_END] != MARK:
        issues.append(("实验", "首尾标记不是 240"))
    if (elems[I_START + 2], elems[I_START + 3]) != crc_words(elems):
        issues.append(("实验", "CRC 不符"))
    if any(v < 0 or v > 0xFFFF for v in elems):
        issues.append(("实验", "有元素超出 16 位，写入 md 预设时会被截到低 16 位"))
    if elems[I_FS_MODE] > 3:
        issues.append(("确认", "fs_mode 超出 2 位，库写寄存器时只取低 2 位"))
    for axis, i_out, i_in, i_sf, out_size, in_size in (
            ("x", I_TCXO, I_TCXI, I_SFX, elems[I_DPU_INFO + 6], elems[I_DPU_INFO + 4]),
            ("y", I_TCYO, I_TCYI, I_SFY, elems[I_DPU_INFO + 7], elems[I_DPU_INFO + 5])):
        tco, tci, sf = elems[i_out:i_out + 5], elems[i_in:i_in + 5], elems[i_sf:i_sf + 5]
        if any(b < a for a, b in zip([0] + tco, tco)):
            issues.append(("实验", f"{axis} 方向输出边界不是单调不减"))
        if any(b < a for a, b in zip([0] + tci, tci)):
            issues.append(("实验", f"{axis} 方向输入边界不是单调不减"))
        if tco[-1] != out_size:
            issues.append(("实验", f"{axis} 方向输出边界末项 {tco[-1]} 不等于输出尺寸 {out_size}"))
        if tci[-1] != in_size:
            issues.append(("实验", f"{axis} 方向输入边界末项 {tci[-1]} 不等于输入尺寸 {in_size}"))
        prev_o = prev_i = 0
        for k in range(5):
            if not 0 < sf[k] <= SF_ONE and tco[k] != prev_o:
                issues.append(("实验", f"{axis} 方向第 {k} 区缩放比 {sf[k]} 不在 (0, 4096]"))
            if (tco[k] - prev_o) * sf[k] != (tci[k] - prev_i) * SF_ONE:
                issues.append(("实验", f"{axis} 方向第 {k} 区的输入宽度和缩放比对不上"))
            prev_o, prev_i = tco[k], tci[k]
    return issues


# ---------------------------------------------------------------------------
# 三类样本
# ---------------------------------------------------------------------------
JSON_PRESET_OK = ("作为 json 预设（bist.meta_enc.meta_data）：GpMdDec::initProps 和 "
                  "GpDfs::initProps 都接受，写入 md 预设寄存器和 DFS 寄存器")
JSON_PRESET_SHORT = ("作为 json 预设：GpMdDec::initProps 和 GpDfs::initProps 都要求正好 "
                     "172 个元素，否则记 Invalid metadata length 并返回 -1 [确认]")
IN_FRAME_UNKNOWN = "作为帧内元数据：解码在硬件里，Vivian 侧无证据"


def make_samples():
    valid = build_valid()
    samples = []

    def add(name, klass, elems, note, expect, resealed=False):
        samples.append(dict(name=name, klass=klass, elems=list(elems), note=note,
                            expect=expect, resealed=resealed))

    add("valid_min", "最小有效", valid,
        "5×5 分区，每眼 2080×2176 到 3552×3840，首尾标记和 CRC 齐全",
        [JSON_PRESET_OK,
         "作为帧内元数据：推测会被采用并覆盖预设的分区，采用条件无证据"])

    # 截断
    add("trunc_171", "截断", valid[:171], "少最后一个元素",
        [JSON_PRESET_SHORT, IN_FRAME_UNKNOWN])
    add("trunc_no_end", "截断", valid[:I_END], "缺 end_info，168 个元素",
        [JSON_PRESET_SHORT, IN_FRAME_UNKNOWN])
    add("trunc_172_bytes", "截断", valid[:86],
        "只有 172 字节，即 86 个元素。旧笔记把长度写成 172 字节，按那个说法读就是这个样本",
        [JSON_PRESET_SHORT,
         "这 172 字节在 tcyi 中途截止，后面的 tcyi 余项、sfx、sfy 和 end_info 全缺",
         IN_FRAME_UNKNOWN])

    # 越界。除特别说明外都重新算了 CRC，所以只有几何内容是错的。
    def mutated(fn):
        e = list(valid)
        fn(e)
        return seal(e)

    no_sw_check = ("作为 json 预设：软件不查数值，原样写进寄存器 [确认]。"
                   "硬件怎样处理无证据；已知的软件反应只有 DPU 异常位 0 被报成 "
                   "VST_DPU_ERR_GP_DFS_FAILED 后停显示")

    def f(e): e[I_TCXO + 4] = EYE_OUT_W + 16
    add("oob_out_right", "越界", mutated(f), "输出边界末项超出输出宽度 16 像素",
        [no_sw_check, IN_FRAME_UNKNOWN], True)

    def f(e): e[I_TCXI + 4] = EYE_IN_W + 64
    add("oob_in_right", "越界", mutated(f), "输入边界末项超出每眼输入宽度 64 像素，会读到眼外",
        [no_sw_check, IN_FRAME_UNKNOWN], True)

    def f(e): e[I_TCYO + 1], e[I_TCYO + 2] = e[I_TCYO + 2], e[I_TCYO + 1]
    add("oob_non_monotonic", "越界", mutated(f), "y 方向输出边界第 1、2 项互换，不再单调",
        [no_sw_check, IN_FRAME_UNKNOWN], True)

    def f(e): e[I_SFX + 2] = 0
    add("oob_sf_zero", "越界", mutated(f), "中心区 x 方向缩放比为 0",
        [no_sw_check, IN_FRAME_UNKNOWN], True)

    def f(e): e[I_SFY + 0] = 2 * SF_ONE
    add("oob_sf_gt_one", "越界", mutated(f), "y 方向第 0 区缩放比 8192，大于 1.0",
        [no_sw_check, IN_FRAME_UNKNOWN], True)

    def f(e): e[I_FS_MODE] = 7
    add("oob_fs_mode", "越界", mutated(f), "fs_mode 为 7，超出 2 位",
        ["作为 json 预设：DFS 寄存器只取低 2 位，写入的是 3；md 预设里保留 7 [确认]",
         IN_FRAME_UNKNOWN], True)

    e = list(valid)
    e[I_TCXO + 4] = 0x10000 + EYE_OUT_W
    add("oob_wide_value", "越界", e,
        "一个元素超出 16 位。只有 u32 形态能表示，u16 形态截成低 16 位。CRC 沿用有效样本的值",
        ["作为 json 预设：md 预设截成低 16 位（3552），DFS 寄存器收到完整的 32 位值，"
         "两处不一致 [确认]", IN_FRAME_UNKNOWN])

    # 附加：校验错。几何内容有效，只有封装坏了。
    e = list(valid)
    e[I_START + 2] ^= 0x0001
    add("bad_crc", "校验错", e, "CRC 低字翻转一位",
        ["作为 json 预设：软件不验 CRC，照常写入 [确认]",
         "作为帧内元数据：硬件是否验 CRC 无证据，推测会验"])
    e = list(valid)
    e[I_END] = 0
    add("bad_end_mark", "校验错", e, "尾标记清零",
        ["作为 json 预设：软件不查标记，照常写入 [确认]", IN_FRAME_UNKNOWN])
    return samples


def to_u16le(elems):
    return b"".join(struct.pack("<H", v & 0xFFFF) for v in elems)


def to_u32le(elems):
    return b"".join(struct.pack("<I", v & 0xFFFFFFFF) for v in elems)


def selfcheck(samples):
    by_name = {s["name"]: s for s in samples}
    valid = by_name["valid_min"]["elems"]
    assert len(valid) == N_ELEMS
    assert len(to_u16le(valid)) == U16_BYTES == 344
    assert len(to_u32le(valid)) == U32_BYTES == 688
    assert validate(valid) == [], validate(valid)
    assert valid[I_TCXO + 4] == EYE_OUT_W and valid[I_TCYO + 4] == EYE_OUT_H
    assert valid[I_TCXI + 4] == EYE_IN_W and valid[I_TCYI + 4] == EYE_IN_H
    # 已知答案测试：CRC 实现就是标准 CRC-32（"123456789" -> 0xCBF43926）
    assert zlib.crc32(b"123456789") == 0xCBF43926
    # u16 形态读回后 CRC 仍成立
    back = list(struct.unpack("<172H", to_u16le(valid)))
    assert back == valid and (back[2], back[3]) == crc_words(back)
    for s in samples:
        if s["name"] == "valid_min":
            continue
        problems = validate(s["elems"])
        assert problems, f"{s['name']} 应当被参考校验器判为无效"
        if s["klass"] == "截断":
            assert len(s["elems"]) < N_ELEMS
        if s["resealed"]:
            e = s["elems"]
            assert (e[2], e[3]) == crc_words(e), f"{s['name']} 的 CRC 应当有效"
    assert len(to_u16le(by_name["trunc_172_bytes"]["elems"])) == 172
    return True


def write_samples(samples, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": "psl-b15-vivian-dfs-samples",
        "status": "实验格式，不是原厂兼容格式；只到元数据结构这一层，不含像素载体",
        "record": "research/reverse-engineering/b15-dfs-vivian-side.md",
        "n_elems": N_ELEMS,
        "crc": "zlib CRC-32，覆盖元素 4..167（u16 小端），低 16 位在元素 2，高 16 位在元素 3",
        "samples": [],
    }
    for s in samples:
        u16, u32 = to_u16le(s["elems"]), to_u32le(s["elems"])
        (out_dir / f"{s['name']}.u16le.bin").write_bytes(u16)
        (out_dir / f"{s['name']}.u32le.bin").write_bytes(u32)
        manifest["samples"].append({
            "name": s["name"],
            "class": s["klass"],
            "note": s["note"],
            "n_elems": len(s["elems"]),
            "u16le_bytes": len(u16),
            "u32le_bytes": len(u32),
            "u16le_sha256": hashlib.sha256(u16).hexdigest(),
            "elems": s["elems"],
            "reference_validator": [f"[{lvl}] {msg}" for lvl, msg in validate(s["elems"])],
            "vivian_side_expectation": s["expect"],
        })
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成 B15 Vivian 侧 DFS 元数据合成样本（实验格式）")
    ap.add_argument("--out", type=Path, help="输出目录，缺省为新建的临时目录")
    ap.add_argument("--selfcheck", action="store_true", help="只运行自检，不写文件")
    args = ap.parse_args(argv)

    samples = make_samples()
    selfcheck(samples)
    if args.selfcheck:
        print(f"自检通过：{len(samples)} 个样本")
        return 0

    out_dir = args.out or Path(tempfile.mkdtemp(prefix="psl-b15-vivian-dfs-"))
    write_samples(samples, out_dir)
    print(f"输出目录：{out_dir}")
    for s in samples:
        problems = validate(s["elems"])
        state = "有效" if not problems else f"无效（{len(problems)} 项）"
        print(f"  {s['klass']:<4} {s['name']:<18} {len(s['elems']):>3} 个元素  {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
