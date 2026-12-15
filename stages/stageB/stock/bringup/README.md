# stock/bringup：P1 启动运行器（原厂内核 / 主线内核 + vivian-ep）

> 2026-12-14 起，本目录的运行器（以及经 `lib.sh` 的 `scripts/b10k-run-emu.sh`、`b11-run-frame.sh`、`b12-run-display.sh`、`m4-run-replay.sh`）只在 `PSL_STAGEB_RUNNER=docker` 时运行，没有不用 Docker 的版本；否则打印不用 Docker 的对应并以退出码 2 结束。带模型的设备不用 Docker 时用 `psl simtest --backend vivian-qemu`。`run-mainline.sh` 要的 `out/kernel`、`out/drivers` 只能从分支 `later/stage-b-c` 重建。

P1-0 的正式脚本（取代 `out/critic-emu/run-p10.sh`）。两份运行器共用 `lib.sh`：构建 initramfs → 固定版本 QEMU（`qemu/run-qemu.sh`）带 `vivian-ep` 启动 → 串口日志 `logs/<名字>.log` + transcript → 判定。

| 脚本 | 内核 | 模块 | DT |
|---|---|---|---|
| `run-stock.sh` | 原厂 GKI Image（`/fw/boot/boot/kernel`，按路径引用） | `stock/boot/copro-modules.order`，两行 `#STUB` 换成 `out/modbuild/stubs/{psl_ipc_logging_stub,psl_msm_pcie_stub}`，`#OPT` 去掉；`--modules` 可换 | 拓扑 0：`out/dts/virt-copro.dtb`（`-smp 2`）/ `virt-copro-smp1.dtb`（`--icount`）；拓扑 2：首次自动生成 `out/bringup/dts/virt-copro-topo2-smp<N>.dtb`。DTB 的 `.args` 必须与本次机器参数一致，否则拒绝运行 |
| `run-mainline.sh` | `out/kernel/<variant>/Image`（`--variant base\|debug`） | `out/drivers/mainline/<variant>/modules.list` → `out/drivers/mainline/modules.list` → 只有该变体的 `rpmsg_ns.ko` | QEMU 内建 DT（驱动按 PCI ID 绑定，不需要 DT）；`--dtb` 可换 |

公共选项（`--help` 有全文）：`--icount`（确定性配方：`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm` + `-smp 1` DTB + 内核选项 `norandmaps`）、`--topo 0|2`（0 = 00:02.0 根总线；2 = 根端口 + 交换机，04:00.0）、`--transcript FILE|none`、`--payload DIR|none`、`--payload-bin ELF`（`build-initramfs.sh -B`）、`--modules FILE|none`、`--extra-qemu ARGS`、`--device-props 'k=v,…'`、`--qemu-volume NAME`（私有设备模型构建）、`--log NAME`、`--workdir DIR`（默认 `out/bringup/<NAME>`，必须在 `out/` 下）、`--append`、`--wait S`、`--timeout S`、`--dtb`、`--smp`、`--no-device`、`--expect REGEX`（可重复，纳入判定）、`--dry-run`。

日志：`# ` 开头 = 运行参数与输入的 sha256；中间 = 串口原样（去 CR/NUL，屏蔽签名密钥 ID 与邮箱）；`[bringup]` 开头 = 退出码、墙钟、信息项、`--expect` 结果、transcript 行数与 sha256、`verdict=PASS|FAIL`。比较两次运行：`diff <(grep -av -e '^# ' -e '^\[bringup\]' A.log) <(grep -av -e '^# ' -e '^\[bringup\]' B.log)`。

退出码：0 = PASS（有 `psl-init: done`、无 `Kernel panic`、QEMU 退出码 0、`--expect` 全部命中）；3 = FAIL；124 = QEMU 超时；2 = 用法错误。

默认 payload（`payload/run.sh`）：开始时打印端点状态与 `psl-pci`；之后 `bringup.wait` 秒内每秒报告 `/dev` 新增/消失的节点（常驻 `mdev -d` 创建）与原厂 LiteQueue debugfs 状态变化；最后打印 MSI、`/proc/interrupts`、rpmsg / auxiliary 设备、关键节点、COPRO 表前 5 行。端点 BDF 由运行器经 `bringup.bdf=` 传入。

证据（2026-12-10）【确认】：
- P1-0 基线 `run-stock.sh --icount --wait 140`：`logs/p1-infra-p10-baseline.log`（+`-b` 复跑）、transcript `logs/p1-infra-p10-baseline{,-b}.transcript`、汇总 `logs/p1-infra-p10-summary.log`：13/13、`copro PCI driver probed successfully.`、`MSI … enabled_vectors=32 (MME=5)`、LiteQueue 51 次尝试后上线、`/dev/lq` 在 payload 期间出现（t+78 s）、握手 123.9 s 超时、无 oops；两次运行串口日志与 transcript 逐字节相同。
- 注意设备模型版本：共享 volume `psl-stageb-qemu` 在本任务期间（23:52:35Z）被设备模型工作重建。上面的基线跑在重建后的（未完成的）模型上；在骨架模型（= P0 critic 用的）上的同一基线与 critic 的对照（transcript 访问多重集合相同，仅一条 MSI 屏蔽写因模块顺序换位）记录在 `logs/p1-infra-p10-summary-skeleton.log`，其原始日志已被覆盖、骨架源码已不存在。日志头 `# qemu:` 行记录二进制 sha256 与构建时间：比较两次运行前先核对它；要固定模型请用私有 volume（`--qemu-volume`）。
- 拓扑 2：`logs/p1-infra-p10-topo2.log`（04:00.0，32 MSI）；非 icount：`logs/p1-infra-p10-noicount.log`。
- 主线：`logs/p1-infra-mainline-enum.log`（00:02.0 `1e93:100b` 已枚举、无驱动）、`logs/p1-infra-mainline-enum-topo2.log`；initramfs 特性 `logs/p1-infra-initramfs-*.log`。

`lists/p10-critic.list`：critic 当时的模块顺序（复现用）。

## 阶段 B8 的可选开关（传感器通路与时间同步）

全部是 opt-in：不带这些选项时两份运行器的模块表、QEMU 命令行与日志和 P3 时相同。

| 开关 | 作用 | 谁在用 |
|---|---|---|
| `run-stock.sh --sensor[=noals]` | 默认模块表之后追加原厂 `copro_common`、`copro_sensor`（和 `copro_als`）；不能与 `--modules` 合用 | `b8-sensor-demo.sh` |
| `BR_STOCK_TSYNC=1 run-stock.sh` | 默认模块表之后追加原厂 `time_sync.ko` | `drivers/test/b8/run-tsync.sh a` |
| `--cntfrq HZ`（两份运行器） | `-cpu max,cntfrq=HZ`；时间同步的运行用 19200000（真机计数器 19.2 MHz，`docs/b8-timesync-spec.md` §1.7）。DTB 不含计数器频率，匹配检查仍按 `-cpu max` | `scripts/b8-run.sh`（两个时间同步运行名）、`run-tsync.sh` |
| `--device-props sensor-run=timer` / `scenario=/stageb/…` / `tsync-ipc-delay=0` | 设备模型的 B8 属性（`docs/b8-model.md` §4）：传感器定时模式、场景文件（`tsync on` / `tsync arm` / `tsync set mcu-off`）、脉冲到消息的延迟 | `scripts/b8-run.sh` |

- `b8-sensor-demo.sh`：配置 a 的传感器演示（`sensor-smoke`），见脚本头注释与 `docs/b8-model.md` §5。
- B8 的 a / b / c 矩阵不直接调用本目录的脚本，而是 `scripts/b8-run.sh CFG NAME [REP]`：配置 a 的模块表 = P3 参考的 `out/p3/a/payload/modules-a.list` + 原厂 `copro_common`、`copro_sensor`、`copro_als`（时间同步的两个运行名再加 `time_sync`），运行目录 `out/b8/final/<配置>/<运行名>/`，日志 `logs/b8-final-<配置>-<运行名>[-rep2].log`（`README.md` §11、`docs/b8-integration.md`）。
- 配置 a 加载原厂 `time_sync.ko` 的运行墙钟明显更长（51 s 客体时间约 3–4 分钟）：该模块在 icount 下不让 QEMU 快进空闲时间【推断：与它的周期性轮询有关，`docs/b8-timesync-driver.md` §3 第 1 条】。
