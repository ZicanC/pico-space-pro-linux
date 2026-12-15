# 目标上的包（原创，MIT）

DESIGN.md §5。用 `psl pkg build` 在 SDK 里 makepkg（默认是 Builder VM 的 SDK 根上的一次性 chroot，`PSL_BUILD_BACKEND=docker` 时是 SDK 容器），结果进本地 pacman 仓库 `psl-local`（`out/repo/psl-local`），
再用 `psl devkit install` / `psl pkg install` 经 SSH 反向隧道装到目标（模拟器和真机同一条路径）。
这里的包只依赖官方包（锁定快照里有的），可以进公开仓库。

| 目录 | 包 | 内容 |
|---|---|---|
| `psl-devkit/` | `psl-devkit`（any） | 开发层，任何目标都装：依赖 gdb（含 gdbserver）、openxr（loader）、vulkan-icd-loader、strace；`/usr/bin/psl-app-run`（带 OpenXR 环境运行应用：`XR_RUNTIME_JSON` 默认 `/etc/xdg/openxr/1/active_runtime.json`，没有 `XDG_RUNTIME_DIR` 时设成 `/run/user/<uid>`）、`/usr/bin/psl-devkit-info`（版本、是否模拟器、OpenXR 运行时和服务的状态） |
| `psl-emu-guest/` | `psl-emu-guest`（any） | 模拟器专用的通用集成层：依赖 vulkan-swrast（lavapipe）；`mnt-host.mount`（9p 标签 `pslshare` → `/mnt/host`，`ConditionVirtualization=vm`，nofail）；psl 用户 linger；按 `/etc/psl/emulator`（后端名）选择 Monado 的环境（见下）。不认识任何具体后端 |

```bash
bin/psl pkg build pkgs/psl-devkit pkgs/psl-emu-guest
bin/psl pkg build --all            # 标准包，按依赖顺序（有 local/ 时包括 local 包）
bin/psl pkg list                   # 并逐个核对包文件的 sha256（MISSING / MISMATCH 时退出码 1）
```

## psl-emu-guest

```
/etc/psl/emulator（psl emu 每次启动经 systemd 凭据写入）= 后端名（emu/backends/*.json 的 guest_marker）
  └ psl-emu-backend --select-monado-env（开机：psl-emu-env.service；装包：pacman 钩子，monado-env/ 里的文件有变化时）
      有 /usr/lib/psl-emu-guest/monado-env/<后端>.env → /run/psl-emu-guest/monado.env 链接过去
      没有                                          → 删掉链接，Monado 用默认环境
  └ monado.service 的用户 drop-in（/usr/lib/systemd/user/monado.service.d/psl-emu-guest.conf）
      EnvironmentFile=-/run/psl-emu-guest/monado.env
      EnvironmentFile=-/etc/psl/monado-emu.env      （本机追加/覆盖，可选，pacman backup）
```

环境文件由提供后端的包放进 `/usr/lib/psl-emu-guest/monado-env/`（KEY=值，每行一个）。`psl-emu-backend --is <后端…>`
给别的包的单元做 `ExecCondition=`（只在某个后端下运行）。

安装脚本只在模拟器里有副作用（`/etc/psl/emulator` 存在，或在虚拟机里且不在容器里）：启用 `psl-emu-env.service`、
`mnt-host.mount`，设 psl 的 linger（logind 在运行时用 `loginctl enable-linger`，否则直接建
`/var/lib/systemd/linger/psl`；这个文件不属于包）。升级时重做一遍；做过什么记在 `/var/lib/psl-emu-guest/enabled`，
卸载时只撤销这些，管理员自己启用的不动。真机、容器、镜像构建里只装文件。

## 版本

`psl pkg build` 管版本（见 `psl/pkg.py` 的模块文档）：每次构建先算“输入”（PKGBUILD 目录 + prepare() 之后的源码 +
SDK 的包清单和 makepkg.conf + 构建时装上的本地依赖的版本）的哈希。输入没变就不构建、版本不变；输入变了而 PKGBUILD
写的版本不比 psl-local 里登记（和发布过）的新时，自动提高 pkgrel，所以目标上 `pacman -S --needed` 总能拿到新内容。
PKGBUILD 的 `pkgver` 改小了是真的回退：默认报错，`--allow-older` 才替换。
