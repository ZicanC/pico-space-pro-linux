# psl_vivian_virtio 测试（drv-virtio）

规格：`docs/driver-plan.md` §5、§5.1；`docs/p0-dep-copro_virtio.md` (C)1–9；`docs/device-spec.md` §8–9。全部脚本 bash、先 source `env.sh`、可重复运行；证据日志前缀 `logs/p1-drv-virtio-*`，中间产物在 `out/drivers/test-drv-virtio/`（含原厂签名模块副本，不分发）。

| 脚本 | 内容 | 判定 / 日志 |
|---|---|---|
| `run-unit.sh` | `rsc_test.c`：资源表解析器 `psl_vv_rsc.h` 的用户态单元测试。模板表、40 个单字段用例（cvdev_cnt / chan_num / peer_domain / tx / rx / num / align 的边界与原厂会 panic 的值）、无 NUL 的通道名、chan_num 8 恰好止于 0x170、快照过短、20 万张随机表。gcc（ASan + UBSan）与 clang-19（UBSan trap）各跑一次 | `UNIT: PASS`；`logs/p1-drv-virtio-unit.log` |
| `abi-check.sh` | `struct psl_vrb_info` 的依据：原厂签名 `virtio_rpmsg_bus.ko` 的 BTF（基于 `out/modbuild/stock-vmlinux.btf`）与本仓库 `psl_virtio_rpmsg_bus`（打补丁后加 `-g` 另编一次）里 `virtproc_info` 的偏移（rvq 8、svq 16、rbufs 24、num_bufs 40、buf_size 44、bufs_dma 56），原厂 `virtio_device.buf_size` @984；原厂构建的 `psl_vivian_virtio.ko` 用到的全部类型对原厂 BTF（`btf_diff.py --strict`）。只读类型信息 | `ABI-CHECK: PASS`；`logs/p1-drv-virtio-abi.log` |
| `run-fake.sh mainline [--variant debug]`、`run-fake.sh stock` | 不需要设备模型的运行时测试：`fake/psl_vvfake.ko`（**仅测试用**）冒充 psl_vivian_pci + psl_vivian_mbox + 最小 Vivian 远端（模板表 + 第 5 个通道 `rpmsg-raw` 0x420→0x421、vq1 每个描述符地址检查、回显、vq0 投递 used.len 1024、(4,0) 通知字）；`psl_vivian_virtio.ko` 用同一源码对 fake 的 Module.symvers 另编一份。payload `payload-fake/run.sh` 的 T0–T9：13 种坏表被拒且可重试；总线驱动后加载（DRIVER_OK + 绑定通知路径）；状态 7、vring/缓冲字段；经 `rpmsg_char` 回显 16/1000/1008 字节、1009 字节 EMSGSIZE、300 条（超过 256 个发送缓冲）；重复 0xa55 / 异常字被忽略；总线驱动卸载 / 重载；stall 时拒写状态；20 个链路周期；绑定前到达的 0xa55 回放；全部卸载；内核日志扫描（debug 内核：KASAN、lockdep、DMA_API_DEBUG、kmemleak） | runner PASS + `VVTEST-RESULT: PASS`；`logs/p1-drv-virtio-fake-{mainline,mainline-debug,stock}.log` |
| `run-load.sh [nodev\|dev\|stock-dev\|both\|all]` | 真实的 B1/B2a 模块（`out/drivers/{mainline,stock}/` 当前状态）+ 本模块的加载 / 卸载；`dev`、`stock-dev` 带共享卷里的 vivian-ep（集成进度信息：握手、0xa55、通道） | `LOADTEST-RESULT: PASS`；`logs/p1-drv-virtio-load-*.log`、`*.transcript` |

注意：
- `psl_vvfake` 导出与 psl_vivian_pci / psl_vivian_mbox 同名的符号，**绝不能**与它们同时加载；它只在 `run-fake.sh` 生成的 initramfs 里出现。
- fake 远端经 `phys_to_virt(dma)` 访问 AP 内存，只在无 IOMMU、无 DMA 偏移的 QEMU virt 上成立；它不能陷入写操作，状态字节靠每步采样 + 5 ms 轮询，所以写序（`{num,align}` → dma → … → 状态）只能由 vivian-ep 的 transcript 验证（`run-load.sh dev` / `stock-dev`）。
