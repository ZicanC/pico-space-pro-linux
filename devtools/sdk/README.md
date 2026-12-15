# PSL SDK（`psl sdk`）

以 stageA 的**锁定 rootfs** 为底的 arm64 开发环境：头文件、库、编译器和目标逐包一致。设计见 `../DESIGN.md` §3。

现状（2026-12-12 起）：默认后端是 Builder VM，SDK 是虚拟机里的 SDK 根，见本文末“Builder VM 后端：SDK 根（M5.8）”。
下面的命令两个后端都认；写着 `psl-sdk` 镜像、`docker run`、容器的段落说的是 Docker 后端（`PSL_BUILD_BACKEND=docker`）。

```
psl sdk build [--relock] [--force]   构建 psl-sdk:<锁哈希前 12 位> 并标记 psl-sdk:latest；stdout 只输出镜像名
psl sdk shell [--root] [-w 目录]     交互 bash（当前目录挂到 /work，默认用户 psl）
psl sdk run [--root] [-n] [-w 目录] [-e 名字=值]… -- 命令 [参数…]   exec 形式执行，返回它的退出码
psl sdk run [--root] [-n] [-w 目录] [-e 名字=值]… -c '命令行'        交给 bash -lc 执行
psl sdk info [--json]                镜像 id/标签/大小、锁哈希、包集合、关键版本、是否最新（最新时退出码 0）
psl sdk clean [--dry-run]            删掉被顶替的 SDK 镜像和不再被引用的底座镜像
```

### `psl sdk run` 的参数

- `--` 之后的参数**总是**按 exec 形式原样交给容器：一个带空格的参数仍然是一个参数
  （`psl sdk run -- "/work/my dir/run.sh"` 运行的就是这个文件）。要管道、重定向、变量展开，用
  `psl sdk run -- sh -c '…'`，或者 `-c '命令行'`（`bash -lc`，登录 shell，会加载 `/opt/psl-sdk/env.sh`）。
  `-c` 和 `--` 之后的命令只能给一个。
- 默认把 stdin 接进容器（`docker run -i`），所以 `echo x | psl sdk run -- cat` 能用；stdin 和 stdout 都是终端时
  再加 `-t`。`-n` / `--no-stdin` 不接 stdin（像 `ssh -n`）：在 `while read f; do psl sdk run -n -- cc "$f"; done < 列表`
  这样的循环里必须加，否则第一个容器会把循环剩下的输入读光。
- `-w 目录` 挂到 `/work`（默认当前目录），`-e 名字=值` 设置环境变量（只写名字时透传宿主的值），`--root` 以 root 运行。

## 怎么构建的

1. **底座** `psl-sdk-base:<导出时 rootfs ext4 sha256 前 12 位>`：在 stageA 宿主镜像（`--privileged`）里把
   `stageA/out/rootfs/psl-rootfs-aarch64.ext4` 只读 loop 挂载（先核对 `SHA256SUMS`），`tar`（数字属主、权限、
   xattr/文件 capability、ACL）直接接 `docker import`，不落盘；流完再算一次 ext4 的 sha256（stageA 正在重建就作废）。
   先导入成临时标签 `…-unverified`，核对通过才打正式标签（失败或中断时删掉）：包集合 = `packages.manifest`，
   文件 capability 一致，整棵树与 stageA 的 `tree.list` 逐条一致（权限/属主/大小/mtime/软链接），每个普通文件的内容
   与 `tree.sha256` 一致（只跳过 docker 自己管理的 `/etc/hosts`、`/etc/hostname`、`/etc/resolv.conf` 等）。
   标签 `org.psl.rootfs.packages`（包集合哈希，见下）和 `org.psl.sdk.base.recipe`（`in-container/export-rootfs.sh`
   的哈希 + 版本号）。**复用**：只要有一个包集合和底座配方都相同的底座就直接用，不管它导出自哪一次 rootfs 构建 ——
   stageA 经常用同样的 177 个包重建 rootfs，ext4 的字节每次都不同，这既不需要新底座，也不需要 `--relock`。
2. **锁** `packages.lock`（`--relock` 生成）：在底座里放入 stageA 的锁定同步数据库
   （`stageA/cache/rootfs-lock-db`，sha256 必须等于 `stageA/rootfs/packages.lock` 头部的 `#db` 行），
   `pacman -Sp --needed` 解析 `packages.txt` 的闭包 —— rootfs 已有的包不算，下载后记下 sha256。
   头部另记 `#rootfs-packages`（rootfs 包集合哈希）和 `#toplevel`（packages.txt 的哈希）。默认构建要求
   数据库 sha256、包集合哈希、`#toplevel` 都对得上，否则要 `--relock`。内容没变时不改写锁文件（锁哈希不变）。
   **rootfs 包集合哈希**的规范化：`packages.manifest` 去掉 `#` 开头的行和空行，每行取前两列写成 `名字 版本`，
   按字节序排序，每行以换行结尾，整体求 sha256，即
   `grep -v '^#' packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum`；底座里
   `pacman -Q | LC_ALL=C sort | sha256sum` 得到同一个值。
   另外要求 rootfs 确实是按 stageA 的锁定数据库构建的：`packages.manifest` 的每个包版本都等于
   `stageA/rootfs/packages.lock` 里的版本（宿主上查），容器里还要求每个已装包都在锁定数据库里、版本相同
   （`pacman -Qm` 为空、`pacman -Sl` 没有 `[installed: …]`）。不一致时要在 stageA 里重建 rootfs，`--relock` 修不了。
3. **SDK** `psl-sdk:<锁哈希>`：在底座容器里按锁里的每一个 `repo/名字` 安装（`SigLevel = Required`，签名用
   数据库里的 PGPSIG 和 rootfs 自带的 archlinuxarm-keyring），然后**断言“已安装集合 = rootfs 集合 ∪ 锁”**
   （不等就报错并列出差异）、`pacman -Dk`、核对每个包文件的 sha256，配置后 `docker commit`。
   顺序：先核对锁、做“已是最新”检查，需要构建时才去找/建底座。镜像已存在且配方没变时什么都不做；
   `--force` 强制重建。**配方哈希** = 放进镜像的配方文件（`packages.txt`、`in-container/build-sdk.sh`、
   `in-container/entry.sh`、`toolchain/` 的四个文件）+ 底座配方 + `psl/sdk.py` 里的版本号，正好是进镜像的那些；
   镜像内容不依赖构建机（makepkg 的默认 `MAKEFLAGS=-j6` 是配方常量，`psl` 运行容器时总是传 `-j<PSL_JOBS>`）。
4. **清理**：构建成功后（以及 `psl sdk clean`）删掉锁不是当前 `packages.lock` 的 SDK 镜像（`psl-sdk:latest`
   指向的除外）和不再被任何剩下的 SDK 镜像引用的底座；正被容器使用的镜像 docker 拒绝删除，跳过并警告。
   只动带 `org.psl.kind=sdk` / `sdk-base` 标签的镜像。顺带删掉包缓存里遗留的空 `download-*` 目录。

包缓存：`devtools/cache/pkg`（可写，下载落在这里）+ `stageA/cache/pkg`（只读复用）。ALARM 没有快照服务，
旧版本会从镜像站消失，复现依赖保留这两个缓存和 stageA 的锁定数据库（同 stageA 的限制）。

## 镜像里有什么

- 用户 `psl`（uid 1000，wheel，开发镜像里 wheel 免密 sudo —— `makepkg -s` 要用 `sudo pacman` 装 makedepends）。
- `/etc/pacman.conf`：`DBPath = /usr/lib/psl/pacman/`（同 rootfs），同步库就是锁定的数据库，所以
  `pacman -S` 只会装锁定的版本；`CacheDir` = `/var/cache/pacman/pkg`（挂 devtools/cache/pkg）+
  `/psl/cache/stagea`（挂 stageA/cache/pkg，只读）。**不要 `pacman -Sy`**（会换成镜像站的最新库）。
  不设 `DownloadUser`：pacman 7 用它时会在缓存里建 `download-XXXXXX` 临时目录，要下载的包都已在缓存里时不删，
  而缓存是宿主上共享的目录（实测）。
- pacman 密钥环：`pacman-key --init --populate` 之后删掉本地主密钥的私钥材料（`private-keys-v1.d`、
  `openpgp-revocs.d`，同 Arch 官方 Docker 镜像），签名校验只需要公钥环和 trustdb。
- `/etc/makepkg.conf`：`MAKEFLAGS="${MAKEFLAGS:--j6}"`、`PKGEXT='.pkg.tar.zst'`、`OPTIONS` 含 `!debug`、
  占位 `PACKAGER`（`.invalid` 域名，只为消掉 makepkg 的格式警告）。
- `NoExtract`：SDK 层新装的包不解出 doc/man/info/locale（rootfs 里没有 man-db；底座的文件原样保留，包集合不受影响）。
- `git config --system safe.directory '*'`（Linux 宿主上挂进来的仓库可能属于别的 uid）。
- `/opt/psl-sdk/`：`toolchain.cmake`、`meson-native.ini`、`meson-cross.ini`、`env.sh`、`entry.sh`、`manifest.txt`
  （`pacman -Q`）、`sdk-info.json`（锁哈希、包集合哈希、底座镜像及其导出自的 rootfs、创建时间、数据库 sha256、
  文件系统大小）、`packages.txt`/`packages.lock` 副本。登录 shell 经 `/etc/profile.d/psl-sdk.sh` 加载 `env.sh`。
- 镜像配置：`WORKDIR /work`、`ENV LANG=C.UTF-8`、标签 `org.psl.kind=sdk`、`org.psl.sdk.lock`、`org.psl.sdk.recipe`、
  `org.psl.rootfs.packages`、`org.psl.rootfs.sha256`（底座导出自的 ext4，仅供参考）、`org.psl.sdk.base`、
  `org.psl.sdk.base.id`、`org.psl.sdk.entry`、`org.psl.sdk.created`。

## Linux 宿主：uid 映射

容器里的 `psl` 是 uid 1000。Docker Desktop（macOS）的 virtiofs 本来就把容器写的文件映射成宿主用户，所以默认
直接 `-u psl` 运行。原生 Linux 上绑定挂载保留真实的 uid：宿主用户不是 1000 时（例如 CI 的 1001），psl 写不进
`/work`、读不了 0600 的开发密钥，写出的文件宿主用户也删不掉。所以 Linux 宿主 uid ≠ 1000（也 ≠ 0）时，
`run_in_sdk`（`psl sdk run/shell`、`psl build`、`psl pkg build`、`psl gdb` 都经过它）改成：以 root 启动容器，
传 `PSL_HOST_UID`/`PSL_HOST_GID`，入口 `/opt/psl-sdk/entry.sh` 用 `groupmod -o -g` / `usermod -o -u` 把 psl 改成
宿主的 gid/uid、修正 `/home/psl`（和没有挂载时的 `/work`）的属主，再 `setpriv --reuid psl --regid psl --init-groups`
降权（带 wheel，免密 sudo 照常可用）。`--root` 不经过它。`PSL_SDK_FORCE_UID=<uid>`（可加 `PSL_SDK_FORCE_GID`）
在任何宿主上强制启用，测试用（`tests/uidmap-test.py`）。限制：宿主 uid 恰好是镜像里某个系统账户的 uid（< 1000）
时 sudo 不可用（entry.sh 会警告）；rootless Docker / userns-remap 下请以 `--root` 运行。
**测试情况**：在 macOS/Docker Desktop 上用 `PSL_SDK_FORCE_UID=1001` 测过 entry.sh 的全部步骤，并用 Docker 卷
（Linux VM 里真实的属主）模拟了 Linux 绑定挂载的属主语义；真正 Linux 宿主上的绑定挂载没有测过。

## 工具链

- **原生（默认）**：SDK 容器本身就是 aarch64 PSL 系统，`-DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake`
  只是固定用 `/usr/bin/gcc`、`g++`（不设 `CMAKE_SYSTEM_NAME`，所以 CMake 不会当成交叉编译）。
  Meson：`--native-file /opt/psl-sdk/meson-native.ini`。
- **交叉**：设置 `PSL_SYSROOT=<sysroot>`（或 `-DPSL_SYSROOT=`）后切换为
  `clang --target=aarch64-unknown-linux-gnu --sysroot=$PSL_SYSROOT` + `-fuse-ld=lld`，`find_*` 只在 sysroot
  里找，pkg-config 用 `PKG_CONFIG_SYSROOT_DIR`/`PKG_CONFIG_LIBDIR` 指向 sysroot。`PSL_CLANG`/`PSL_CLANGXX`/`PSL_LD`
  可换编译器/链接器。`source env.sh` 会导出 CC/CXX/LDFLAGS/PKG_CONFIG_*/`CMAKE_TOOLCHAIN_FILE` 和
  `$PSL_MESON_CROSS_ARGS`（Meson 常量文件放在 `$XDG_RUNTIME_DIR`，没有时放在 `${TMPDIR:-/tmp}/psl-sdk-<uid>`，同一个 sysroot 复用一个文件）。`PSL_SYSROOT` 不能含空格
  （env.sh 会拒绝）。sysroot 导出命令 `psl sdk sysroot --out DIR` 尚未实现。
  **macOS**：sysroot 必须放在**区分大小写**的卷上（磁盘工具建 “APFS（区分大小写）” 卷或磁盘映像）：默认 APFS 不区分
  大小写，linux-api-headers 里只差大小写的头文件（`xt_CONNMARK.h`/`xt_connmark.h` 等）会互相覆盖，sysroot 悄悄就坏了。
  将来的 `psl sdk sysroot` 要检测目标目录是否区分大小写。
  **测试情况**：只在 SDK 容器里测过（临时装 clang + lld，sysroot = SDK 自身，`tests/cross-test.sh`，
  日志 `../logs/sdk-cross.log`）；**没有在 macOS 宿主上测过**。

## 给其它模块的 Python API（`psl.sdk`）

```python
sdk_image() -> str                     # common.SDK_IMAGE（psl-sdk:latest）存在就返回，否则 PslError
run_in_sdk(cmd, *, workdir=None, mounts=(), env=None, user="psl", network=True, interactive=False,
           check=True, capture=False, name=None, keys=True, work_mount="/work", tty=None)
           -> subprocess.CompletedProcess
status() -> dict                       # {"image","exists","up_to_date","reason","id","base_rootfs_sha256"}，不起容器
clean(dry_run=False) -> (删除的, 跳过的)
```

注意：SDK 里的 `file`（5.48）对 Docker Desktop 绑定挂载（virtiofs）上的文件会报 “no read permission”——是它自己的
seccomp 沙箱的问题，`file -S`（makepkg 本来就这么用）或 `readelf -h` 正常。

`cmd` 是 list 时 exec 形式运行，是 str 时 `bash -lc`。总是 `--rm --init --platform linux/arm64`、
`-e MAKEFLAGS=-j<JOBS> -e CMAKE_BUILD_PARALLEL_LEVEL=<JOBS>`、两个包缓存挂载；`keys=True` 把开发 SSH 密钥的两个文件
（`out/keys/psl_ed25519`、`psl_ed25519.pub`）只读挂到 `/psl/keys` 下（`out/keys` 的其它内容不挂）；`network=True` 加入 `psl-net`。详细语义见 `../psl/sdk.py` 的模块文档。Docker Desktop（virtiofs）下，
容器里以 psl 写进挂载目录的文件在宿主上属于当前 macOS 用户；Linux 宿主见上面的 uid 映射。

## 自测（`tests/`）

`api-test.py`、`uidmap-test.py`、`hygiene-test.py`、`base-export-test.py` 是 **Docker 后端测试**：测的就是 Docker 版 SDK
（`psl-sdk` 镜像、`run_in_sdk` 的一次性容器、底座导入），只在 `PSL_BUILD_BACKEND=docker` 和 CI 里用到，不算“本地要 Docker”。
本地默认的 Builder VM 后端（SDK 根、`sdk_run`）由 `../tests/unit/test_builder_sdk.py`、`test_nodocker_paths.py` 覆盖。

| 文件 | 内容 |
|---|---|
| `unit-test.py` | 不需要 Docker 的单元测试：包集合哈希的规范化、锁头解析与 `lock_problems`、rootfs/数据库一致性、`psl sdk run` 参数、uid 映射的启用条件和 docker 参数、清理时选哪些镜像 |
| `api-test.py` | `sdk_image()` / `run_in_sdk()` 的行为（用户、挂载、环境变量、网络、密钥、退出码） |
| `uidmap-test.py` | uid 映射（`PSL_SDK_FORCE_UID=1001`）：`id -u`、sudo、`/work` 可写、密钥可读、makepkg；Docker 卷模拟 Linux 属主 |
| `hello-openxr/` | 用工具链文件编一个链接 `libopenxr_loader` 的 C 程序（find_package + pkg-config 两条路径） |
| `makepkg-test/PKGBUILD` | `makepkg -s` 以 psl 身份装一个 SDK 里没有的 makedepend（`tree`） |
| `cross-test.sh` | 交叉模式：工具链文件、env.sh、meson 交叉文件（容器内，clang 只装进临时容器） |

另有一个只在本地用的测试 `../local/sdk-tests/monado-build-test.sh`：在 SDK 里构建 Monado + 逆向得来的驱动，
证明 SDK 的包选得够（依赖逆向代码，所以放在 `local/`）。

结果见 `../logs/sdk-*.log`（本地运行记录，不入库）。

## Builder VM 后端：SDK 根（M5.8）

`psl sdk build`、`psl repo build|verify|list|sign|key` 加了 `--backend builder|docker`，默认取环境变量
`PSL_BUILD_BACKEND`，再默认 **builder**：不用 Docker，在 Builder VM（`../docs/builder-vm.md`）里做同样的事。
`PSL_BUILD_BACKEND=docker`（或 `--backend docker`）走原来的 `psl-sdk` 镜像和一次性容器。`psl sdk run|shell|info`、
`psl pkg build|remove` 也有 `--backend`，默认同样是 builder；`psl build`、`psl run|deploy|strace --build` 和 `psl gdb`
按 `PSL_BUILD_BACKEND` 选（默认 builder）。

**SDK 根** = `psl-sdk` 镜像在虚拟机里的等价物，放在虚拟机缓存盘上的 `/var/cache/psl/sdk/<id>/root`，
`<id>` = SDK 锁哈希前 12 位 + SDK 配方哈希前 12 位 + `in-builder/sdkroot.sh` 的哈希前 8 位（前两项和镜像标签
`org.psl.sdk.lock` / `org.psl.sdk.recipe` 相同）。构建（[`in-builder/sdkroot.sh`](in-builder/sdkroot.sh) `build`，
宿主 `psl/builder.py` 的 `sdkroot_build()`）和 Docker 路径一一对应：

1. 底座：`stageA/out/rootfs/psl-rootfs-aarch64.ext4` 先核对 sha256，只读 loop 挂载，用 `export-rootfs.sh` 同样的
   `tar` 参数（数字属主、xattr、ACL、不含 `lost+found`）复制；复制后再核对一次 sha256。按 ext4 的 sha256 缓存在
   `/var/cache/psl/sdkbase/`。宿主按 `stageA` 的 `tree.list`、`tree.sha256` 逐条核对（`sdk.verify_tree_listing()`，
   和 Docker 底座镜像共用）：包集合、文件 capability、每个条目的元数据、每个文件的 sha256。
2. SDK 层：`sdk._inputs()` 的输入 tar 解到 `root/tmp/psl-sdk`，锁里的包文件（宿主核对过 sha256，连同 `.sig`）放进
   `root/var/cache/pacman/pkg`，在没有网络的 chroot 里**原样**运行 `in-container/build-sdk.sh build`：安装、断言
   “已安装集合 = rootfs ∪ 锁”、`pacman -Dk`、配置 makepkg/pacman、冒烟测试、清理。
3. 发布：写 `sdk-root.json`，整体改名；别的 id 的根删掉（相当于清理被顶替的镜像）。

**`--relock`**（2026-12-14 起 Builder VM 也能做，默认就走它）：和 Docker 路径做同样的输入核对，然后在第 1 步的底座
（`sdkroot.sh base`，同一个缓存，宿主同样按 `tree.list` / `tree.sha256` 核对）上叠一次性 overlay，联网，以 root
**原样**运行 `in-container/build-sdk.sh relock`。挂载和 Docker 的 `_Container(..., caches=True)` 相同：输入在
`/tmp/psl-sdk`，`devtools/cache/pkg` 可写（`bind`：只把新下载的包写回宿主），`stageA/cache/pkg` 只读。写锁的代码两边共用
（`sdk.write_lock()`）：正文和现有锁相同就不改写。SDK 根离线构建时缓存里缺包，也在底座上运行 `build-sdk.sh fetch` 按锁定版本
下载（Docker 路径的 fetch）。实测：输入没变时 `psl sdk build --relock` 解析 47 个包约 7 秒，锁文件逐字节不变；锁换个文件名
重新写一份，除第一行的生成时间外与入库的锁相同。

**一次性 chroot**（`sdkroot.sh run`，宿主 `builder.sdk_run()`，命令行 `psl builder sdk-run`）：在只读的 SDK 根上叠
一层 overlay（上层在缓存盘，用完删掉），新的 mount/pid/uts/ipc 命名空间，默认 `unshare --net`（只有 `lo`，等于
`--network none`），挂 `proc`、`sys`、`/dev`、`/dev/shm`（`--shm`）、`/run`，主机名 `psl-sdk`，用户 psl（`setpriv
--init-groups`）或 root，工作目录 `/work`，环境 `PATH HOME HOSTNAME LANG=C.UTF-8` 加给定的变量。挂载：
`ro` 直接绑定 9p 共享（WORK 下的路径；别处的先复制进作业目录）；`rw` 先拷进虚拟机本地目录、结束后并回宿主目录；`out`
开始为空、结束后并回；`in` 只拷进去（宿主上 0600 的开发密钥经 9p 只有宿主 uid 能读）；`bind` 像 docker 的可写绑定挂载：
不先拷，在 9p 上叠一层 overlay，结束后只把改过、新建、删掉的东西（overlay 上层的文件、whiteout、opaque 目录）改回宿主目录；
9p 上的文件属于宿主 uid，所以有 `bind` 时 overlay 里的 psl 改成宿主 uid（和 `entry.sh` 给 Linux 宿主做的一样）。
`psl sdk run|shell` 的 `/work`、`psl build` 的项目目录用 `bind`；运行期间两边看不到对方的改动，结束时才合并。
`caches=True`（默认）和 `run_in_sdk` 一样挂两个包缓存（这里只读）、设 `MAKEFLAGS`。`pkg._run_container`、
`baserepo._plain_container` / `check_sdk` 按当前后端（`sdk.active_backend()`）分派，所以 `psl repo build` 的版本决定、
暂存输入、取回、发布、数据库、锁都是同一份代码。

`psl gdb`：同一份 gdb 脚本在 chroot 里跑（联网），ssh 经 `10.0.2.2`（QEMU 用户网络里的宿主回环口）连原生模拟器实例
的端口转发，`-L` 把目标上 gdbserver 的端口转到 chroot 的回环口；项目目录只读挂在 `/work`。Docker 里的模拟器实例只在 Docker
网络里可达，Builder VM 连不到（报错，提示用原生实例或 `PSL_BUILD_BACKEND=docker`）。

对照结果和耗时见 [`../docs/builder-vm.md`](../docs/builder-vm.md) 末尾的“迁移进度”。
