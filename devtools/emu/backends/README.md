# psl emu 的协处理器后端描述文件

`psl emu start --backend <名字>` 读 `<名字>.json`，查找顺序：

1. `local/emu/backends/<名字>.json`：依赖逆向代码的后端（copro-sim、vivian-qemu），只在本地；读到的描述一律 `local_only=true`；
2. `emu/backends/<名字>.json`：公开的后端（none）。公开目录里的描述不能写 `local_only: true`，`guest_packages` 也不能含 local 包（`tests/unit/test_audit.py` 检查）。

同名时 local 的覆盖公开的。默认后端：有 copro-sim 的描述时是 `copro-sim`，否则 `none`。`psl emu list` 列出所有后端和它们的来源。
Python 代码不需要为新后端改动；字段缺省值见 `psl/emu.py` 的 `BACKEND_DEFAULTS`。

| 字段 | 类型（缺省） | 含义 |
|---|---|---|
| `available` | bool（true） | false 时 `psl emu start` 拒绝使用（占位后端） |
| `description` | 字符串 | 给人看的说明 |
| `guest_marker` | 字符串（后端名） | 写进客体 `/etc/psl/emulator` 的内容；只能用字母、数字、`_ . -` |
| `qemu_image` | 字符串或 null | 带设备模型的 QEMU 容器镜像；null = `psl-emu-qemu:1`。镜像里要有 bash、socat 和 `qemu_binary`；psl 把 `emu/in-container` 只读挂到 `/opt/psl-emu` 作为入口 |
| `qemu_binary` | 字符串或 null | 镜像里的 QEMU 可执行文件；null = `qemu-system-aarch64` |
| `qemu_machine` | 字符串或 null | `-M` 的值；null = `virt`。只能是 `virt[,键=值…]`，例如 `virt,gic-version=3` |
| `qemu_accel` | 字符串或 null | `-accel` 的值；null = `tcg,thread=multi`。只能是 `tcg[,键=值…]`。写了它的后端在原生运行方式下也固定用 TCG（确定性配方）；HVF 不写在描述里，由运行方式决定 |
| `native_qemu_binary` | 字符串或 null | 原生运行方式（`psl emu start --runner native`，macOS 上的默认）用的 QEMU：WORK 下的相对路径或绝对路径。null = 写了 `qemu_image` 的后端用阶段 B 的 macOS 版 `stageb-qemu/out/macos/qemu-system-aarch64`，其他后端用 PATH 里的 `qemu-system-aarch64`（Homebrew；`PSL_EMU_NATIVE_QEMU` 可改）。见 [docs/native-emu.md](../../docs/native-emu.md) |
| `native_qemu_machine` | 字符串或 null | 原生运行方式的 `-M`，只能是 `virt[,键=值…]`。null = `qemu_machine`；HVF 下写了 `qemu_image` 的后端再加 `kernel-irqchip=off,gic-version=3,msi=its`（Vivian 驱动要一块 32 个 MSI 向量，HVF 的内核 GIC 只有 GICv2m） |
| `qemu_args` | 字符串列表 | 追加在 psl 拼好的 QEMU 参数之后；占位符 `{state}`（容器内实例目录 `/emu`）、`{name}`（实例名）。可以照旧写容器内路径 `/emu/…`、`/run/psl-emu/…`、`/share/…`、`/base/…`：原生运行方式下换成宿主上的实例目录、套接字目录（`/tmp/psl-emu-<uid>/<实例>`）、共享目录、快照目录（只换参数开头或 `=` `:` `,` 后面的整段前缀） |
| `kernel` | 字符串或 null | 换内核：Image 的路径（绝对路径，或相对 work/ 目录）；null = stageA 测试内核。同目录有 SHA256SUMS 时与现算的 sha256 核对 |
| `kernel_modules` | 字符串或 null | 与 `kernel` 配套的模块树（`lib/modules/<版本>`，含 modules.dep），生成伪 vendor_boot ramdisk 用；`kernel` 非空而这里为 null 时不生成，模块要由 `initrd_extra` 提供 |
| `vendor_modules` | 字符串列表 | 伪 vendor_boot ramdisk 在 virtio_blk、zram、zsmalloc 之外追加的模块名（依赖自动带上） |
| `initrd_extra` | 字符串列表 | 追加在 PSL initramfs 之后的 cpio（可压缩）文件，路径规则同 `kernel` |
| `cmdline_extra` | 字符串列表 | 追加的内核命令行参数（整条命令行不能超过 2047 字节） |
| `guest_packages` | 字符串列表 | `psl devkit install --profile emu` 追加安装的包 |
| `guest_units` | 字符串列表 | 装好 `guest_packages` 后应为 active 的系统单元（`psl devkit status`、`psl selftest` 检查） |
| `guest_user_units` | 字符串列表 | 同上，psl 用户的用户单元 |
| `monado_env` | 对象 | 说明 Monado 在这个后端下的环境（只作文档；实际由客体包设置） |
| `selftest` | 对象（{}） | `psl selftest` 的后端相关判据，见下表；空对象 = 只做通用检查 |

`selftest` 里认识的键（psl 加载时检查类型和正则；其它键原样传给 selftest）：

| 键 | 类型 | 判据 |
|---|---|---|
| `system_name_regex` | 正则 | OpenXR 样例打印的系统名要匹配 |
| `mean_y_range` | `[下限, 上限]` | STAGE 空间里位姿的平均高度（米）要在范围内 |
| `logs` | `[{"args": [...], "regex": "..."}]` | `psl logs <args>` 的输出要匹配 regex |
| `copro_probe` | `{"args": [...], "regex": "..."}` | `psl copro <args>` 的输出要匹配 regex |
| `display` | `{"client": [命令…], "size": [宽, 高], "viewports": [{"rect": [x, y, w, h], "colors": [左上, 右上, 左下, 右下]}…], "test_package": 路径或 null}` | 出图判据（后端要给了显卡）：在客体里运行 `client`（提交固定测试画面的 OpenXR 客户端），`psl emu screenshot` 的截图尺寸要等于 `size`，每个视口的四个象限要是给定的颜色（rrggbb）。`test_package`：提供 `client` 的包文件（相对 work/；可以是内容为包文件名的 `.current` 文件），自测时装进客体 |

依赖逆向得来的知识（服务名、轨迹参数等）的判据只能写在 `local/emu/backends/` 里的描述中。
