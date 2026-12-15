# 分析区

对官方固件做**只读**分析的地方。脚本可复现，报告入库；固件、镜像和解出来的文件都不入库。

## 目录约定

> 2026-12 起本机工作区已搬家（[docs/workspace.md](../docs/workspace.md)）：`../work` 不再存在，固件、镜像、工具在私有数据目录里，
> 经构建副本 `../pico-space-linux-build.nosync/work` 链接进来。在仓库根运行脚本前先 `export PSL_WORK="$PWD/../pico-space-linux-build.nosync/work"`，
> 下面的 `../work` 换成 `$PSL_WORK`。

```
pico-space-linux/                 # 本仓库
├── analysis/scripts/             # 分析脚本（按编号顺序执行）
└── analysis/reports/<版本>/       # 生成的报告（入库）

../work/                          # 仓库外，不入库（可用 PSL_WORK 改位置）
├── tools/                        # AOSP mkbootimg、avb 等第三方工具
├── casefs.sparseimage            # macOS 上的区分大小写卷，挂载在 /Volumes/psl-casefs
└── <版本>/
    ├── images/                   # payload 解出的 63 个分区镜像
    ├── boot/                     # 解开的 boot / init_boot / vendor_boot / recovery 和 ramdisk
    ├── dt/                       # 拆出的 DTB 和反编译的 .dts
    └── vivian/                   # Vivian 协处理器的内核、设备树、initramfs 文件清单

/Volumes/psl-casefs/<版本>/fs/     # 解出的 EROFS / ext4 文件系统（macOS）
```

macOS 默认文件系统不区分大小写，而 Android 系统里有只差大小写的文件名，所以文件系统解在一个单独的区分大小写的稀疏镜像里，`common.sh` 会自动创建和挂载。

## 流程

```bash
V=6.3.1-b19307
bash   analysis/scripts/00_setup_tools.sh                       # 安装工具
bash   analysis/scripts/10_extract_payload.sh <ota.zip> $V      # 解出分区镜像
python3 analysis/scripts/20_identify_images.py ../work/$V/images analysis/reports/$V
bash   analysis/scripts/30_extract_filesystems.sh $V            # 解文件系统
bash   analysis/scripts/50_boot_images.sh $V                    # 启动镜像 + ramdisk
python3 analysis/scripts/40_collect_props.py /Volumes/psl-casefs/$V/fs ../work/$V/boot analysis/reports/$V
python3 analysis/scripts/55_vivian.py ../work/$V/images ../work/$V/vivian analysis/reports/$V
python3 analysis/scripts/56_vivian_rootfs.py ../work/$V/vivian/vivian_Image /Volumes/psl-casefs/$V/vivian_rootfs
bash   analysis/scripts/60_device_tree.sh $V                    # 设备树
python3 analysis/scripts/70_inventory.py ../work/$V analysis/reports/$V /Volumes/psl-casefs/$V/fs
python3 analysis/scripts/80_copro.py /Volumes/psl-casefs/$V/fs ../work/$V/vivian analysis/reports/$V ../work/$V/copro.json
```

| 脚本 | 做什么 | 报告 |
|---|---|---|
| `00_setup_tools.sh` | 安装 payload-dumper-go、dtc、erofs-utils、e2fsprogs，下载 AOSP mkbootimg / avb | — |
| `10_extract_payload.sh` | 从 OTA 包解出全部分区镜像 | — |
| `20_identify_images.py` | 按魔数识别镜像类型，计算 SHA-256 | `images.md`、`images.sha256` |
| `30_extract_filesystems.sh` | 解出 EROFS / ext4 文件系统 | — |
| `40_collect_props.py` | 汇总构建与硬件相关的系统属性 | `props.md` |
| `50_boot_images.sh` | 解包启动镜像，读内核版本，解 ramdisk | `boot.md` |
| `55_vivian.py` | 解析 Vivian 协处理器固件（PART_INFO、FIT、设备树、initramfs） | `vivian.md` |
| `56_vivian_rootfs.py` | 把 Vivian 的内置 initramfs 解成目录 | — |
| `60_device_tree.sh` | 拆分并反编译设备树，统计 compatible | `dt.md` |
| `70_inventory.py` | 内核模块、固件、HAL、init 服务、APK 清单 | `inventory.md` |
| `80_copro.py` | copro 协议栈静态清单：模块元信息、导出符号、依赖、设备节点 | `copro.md` |

## 报告

- [6.3.1-b19307](reports/6.3.1-b19307/README.md)

## 规则

- 报告只记录名称、大小、哈希、结构信息，不复制专有文件的内容（见 [SECURITY.md](../SECURITY.md)）。
- 反编译出的 `.dts`、ramdisk、二进制文件留在 `../work/`，不入库。
- 结论写进 `docs/`，并注明证据来自哪份报告。
