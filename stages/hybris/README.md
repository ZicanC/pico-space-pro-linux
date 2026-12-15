# 阶段 A3：libhybris 与 Android vendor 库容器

> 状态：**只在模拟环境里做了构建和验证（arm64 容器 + QEMU），没有碰真机，没有刷写任何东西。**
> 原厂文件（SpaceOS 6.3.1 b19307，Android 16 / API 36，高通 canoe）只在本机按路径只读引用；
> 含原厂内容的产物只在 `out/`、`cache/` 和一部分日志里，都不进仓库；`logs/` 里入库的只有测试结果、汇总和审计表。

目标是让 glibc 的 Arch Linux ARM 用户空间用上这台设备的专有用户态：GPU（Adreno）、显示、相机、音频、无线。
做法是 Halium 一类项目的两件套：**libhybris**（在 glibc 进程里加载 bionic 编译的库）加 **Android 容器**
（原厂 init、servicemanager、HAL 服务跑在一个精简的 Android 环境里，glibc 一侧经 binder 访问）。

## 1. 结论摘要

| 项 | 结果 |
|---|---|
| 软件包 | 三个 Arch aarch64 包，`pkg/build-packages.sh` 一条命令构建：`android-headers`（AOSP `android-16.0.0_r1`，7 个项目按提交号锁定）、`libhybris`（上游 master `7079712`，2026-06-24，加一个 10 行的构建补丁）、`psl-hybris`（本目录写的垫片、挂载和容器脚本、自测程序）。两次独立构建的包逐位相同。 |
| 原厂 bionic 不打补丁能不能用 | **能加载、能调用，但要一个兼容垫片**。现有发行版（Halium 16、Sailfish、Droidian）都重新编译 `/system`，在 bionic 里改掉 TLS 槽访问；PSL 用原厂 `/system`，bionic 没改。实测不加处理第一个带 C++ 的库就崩。`libpsl-bionic-compat.so` 做两件事解决：把 libhybris 没挂钩、又会碰 bionic 私有 TLS 槽的 libc 函数换成 glibc 实现；在静态 TLS 最前面留出填充区给槽 2–7（GL 分发表、栈保护）。代价见 §3.3。 |
| 挂载布局 | `/android`（Android 根）+ `/android/{system_ext,vendor,odm,…}` + `/android/apex`（`psl-apex` 不经 apexd 直接回环挂 `.apex` / `.capex` 的 payload）+ glibc 一侧同路径的绑定视图 `/system /vendor /odm /apex`。QEMU 里用原厂 `vendor.img`、`odm.img` 原件验证。 |
| 加载统计（QEMU，393 个库） | GPU 27/27、XR 11/11、显示 81/85、相机 163/202、音频 22/38（另 13 个加载成功但进程退出时崩）、无线 22/30。没有一个是"缺符号 / 缺库"；失败的是库自己的静态初始化主动中止（相机 38 个都卡在 CamX 设置管理器）和 BoringSSL 自检（§8）。 |
| 函数调用（QEMU） | bionic libc、zlib、libc++ / libutils、liblog、8 线程并发、属性读取、`libbddisplay`、`literpc` / `lite_queue` 通过。EGL 和 Vulkan 能加载，Adreno 驱动开始初始化，之后在没有 GPU 的环境里崩溃（需要真机）。 |
| Android 容器（QEMU） | **原厂 init（second_stage）不改一个字节跑起来**：属性服务可读可写（666 条属性），`servicemanager`、`hwservicemanager`、`vndservicemanager`、`ueventd` 都在各自的 SELinux 域里运行，`service list` / `vndservice list` 有应答；glibc 进程经 libhybris 读到同一份属性（`ro.build.version.sdk=36`）。图形 HAL（allocator、composer）能被拉起，没有硬件所以反复退出。 |
| 一条命令 | `./run-all.sh`（§7），日志在 `logs/`，汇总在 `logs/summary.txt`。 |

每类专有组件的结论（细节见 §4）：

| 组件 | 走哪条路 | 说明 |
|---|---|---|
| GPU（EGL / GLES / Vulkan） | **libhybris**（进程内）+ 容器里的 allocator HAL | 渲染必须在应用自己的进程里；备选是不用专有库的 Turnip + KGSL（§4.1） |
| 显示（合成 / 送显） | **容器**（composer HAL）或直接 DRM/KMS | `libbddisplay` 只是两个 ioctl，不需要专有库（§4.2） |
| 相机 | **容器**（camera provider HAL），glibc 一侧经 binder | 进程内加载 CamX 没有意义：它依赖 provider 进程里的整套环境 |
| 音频 | **容器**（audiohalservice，AIDL） | 同上 |
| Wi-Fi / 蓝牙 | **不需要 libhybris**；固件加载靠容器里的 ueventd，蓝牙另需容器里的 HAL | wlan 是内核模块 + 固件 + cnss 守护进程 |
| 传感 / 追踪（Vivian） | **不需要**：pico-copro 已经是自写的 | `literpc.so` 能经 libhybris 加载，可用来对拍 |
| 主线阶段 | Freedreno / Turnip（drm/msm） | 不属于本阶段 |

## 2. 现有项目怎么做（调研）

调研时间 2026-12-11。带仓库和提交号的是当天读源码确认的；没读到源码的单独标出。

- **libhybris**（`github.com/libhybris/libhybris` master `7079712a`）。链接器目录只有 `jb / mm / n / o / q`，
  Android 10 到 16 都用 `q`。上游已合入 Android 15/16 的 hwc2 兼容层、AIDL composer、TLS 重定位、glibc 2.43 的构建修正。
  UBports 的打包仓库在上游之上还带 23 个补丁（包括 q 链接器的 ELF TLS 重做，上游 PR #622 未合）。
- **Halium 16**（`Halium/android` `halium-16.0` `73b00cf7`，LineageOS 23.2 / `android-16.0.0_r4`）：
  自己编译 system 镜像，`Halium/hybris-patches`（`85ce3957`，83 个补丁）改 bionic（`__get_tls` 改成调
  libhybris 的 `__get_tls_hooks()`、locale 不用 TLS 槽、关掉 fdsan / GWP-ASan…）、init（在 LXC 里不依赖 SELinux、
  不挂分区）、servicemanager（去掉 SELinux 检查）、apexd、linkerconfig。原厂 vendor / odm 不动。
- **容器怎么起**（UBports `lxc-android-config` `a169c177`、Droidian `lxc-android` `2c7912c8`）：LXC，
  `lxc.init.cmd` 是 Android 的 `/init`；宿主挂 binderfs 并把 `/dev/__properties__`、`/dev/socket` 共享进去；
  APEX 由宿主脚本回环挂 payload（不靠 apexd）；`/linkerconfig` 由宿主调原厂 `linkerconfig` 生成；
  不起 zygote 和 surfaceflinger。
- **android-headers**：公开的 API 36 头文件只有 `Halium/android-headers` 的一个个人分支；官方分支仍是 Android 11 的。
  所以本目录直接从 AOSP 生成（§7.1）。
- **SailfishOS**：最新是 Android 14 基线，同样自己编译 system。**postmarketOS** 已经放弃 libhybris（只读到 wiki，未读源码）。
  **Waydroid**：整套 LineageOS 跑在 LXC 里，官方镜像是 Android 13，Android 16 在开发分支。
- **glibc 一侧的 binder 客户端**：`libgbinder`（`mer-hybris/libgbinder` `b208e597`）已有 `ApiLevel = 36` 的预设
  （servicemanager 协议 `aidl6`）。
- **没有找到**任何项目在"原厂、未打补丁的 bionic"上跑 libhybris，也没有找到这颗 SoC（SM8850 / canoe）的移植。

复用关系：libhybris 用上游原样；容器的整体做法（宿主挂 APEX、共享属性区和 binderfs、不起 zygote）照 Halium；
没有复制它们的脚本，因为前提不同（见下一节）。

## 3. 这台设备上的不同之处和对应的设计

### 3.1 用原厂 /system，不重新编译

Halium 的做法要一棵完整的 AOSP / LineageOS 源码树（几百 GB）和一次系统编译，还要让自编的 system 和原厂 vendor
对上（VINTF、APEX、SELinux 策略）。PSL 目前磁盘和时间都不允许，而且原厂 system 里有这台设备专有的部分。
所以先试**原厂 system + 原厂 bionic**，把不兼容的地方在 glibc 一侧补上。结果是可行的（§8），但有 §3.3 的限制。
如果以后限制成为障碍，退路是只重编 bionic 的 `libc.so`（带 Halium 的 11 个 bionic 补丁），用绑定挂载替换
`/apex/com.android.runtime/lib64/bionic/libc.so` 这一个文件：libhybris 不用 bionic 的链接器，只用它的 libc。

### 3.2 bionic 的 TLS 槽和 glibc 的冲突（实测）

bionic 在 arm64 上把线程指针 `tpidr_el0` 当槽数组用：`-1` bionic_tls，`1` 线程对象，`3 / 4` GL 分发表，
`5` 栈保护金丝雀。glibc 的线程指针指向自己的 TCB，`+16` 起是静态 TLS。`tools/tls-audit.py` 对原厂库做了统计
（只输出符号名和计数，`logs/tls-audit-*.txt`）：

- 原厂 `libc.so` 有 1030 个导出函数会走到 TLS 槽访问，libhybris 已经把其中 199 个换成 glibc 实现。
  剩下的 831 个里绝大多数只读槽 5（栈保护）；碰私有槽 `-1 / 1` 的有几十个（数目见 `logs/summary.txt`），
  例如 `__ctype_get_mb_cur_max`、`open64 / openat / dup / socket / pipe / eventfd / fcntl`（fdsan / fdtrack 路径）、
  `strerror_l`、`getpwent`、`exit`。
- **Android 16 的栈保护也走 TLS 槽**（`tp+40`），原厂的每个库都有（`libgsl.so` 199 处，`libEGL.so` 76 处）。
  这是比 GL 槽更普遍的问题：金丝雀在函数入口和出口各读一次，中间如果那 8 个字节被 glibc 一侧改了，就报栈损坏。
- `libEGL.so` 读槽 4 共 267 处，`libGLESv2.so` 840 处（GL 调用的跳板）。Adreno 自己的库不直接读槽 3 / 4。

不加处理时的现象：加载 `liblog.so` 就在 `__ctype_get_mb_cur_max` 里段错误。

### 3.3 兼容垫片 `libpsl-bionic-compat.so`（`compat/`）

- 用 libhybris 的公开接口 `hybris_set_hook_callback()` 追加钩子，不改 libhybris：签名相同的直接转给 glibc
  （文件描述符类、`__open_2`、`exit`、`getpwent` 等），语义不同的写了包装（`strerror_l`、fdtrack 开关）。
- 定义一个 initial-exec 的 TLS 数组 `psl_bionic_tls_pad[16]`，覆盖槽 2–17；槽 5 的初值是固定金丝雀。
  构造函数检查它是不是正好在 `tp+16`，不是就警告（`PSL_BIONIC_COMPAT_STRICT=1` 时拒绝运行）。
- 用法：`hybris-run <程序>`（设 `LD_PRELOAD`）。

**限制（要在设计里记住的）**：

1. 填充区必须排在静态 TLS 最前面。可执行文件自己没有 TLS 段时，`LD_PRELOAD` 就够；**可执行文件自带 TLS 变量时**
   （C++ `thread_local`、Monado 这类程序都有），要把 `psl-tlspad.o` 作为第一个目标文件链接进去，并加
   `-Wl,--export-dynamic-symbol=psl_bionic_tls_pad`。两种情况都有测试（`tls:*`）。不能重新链接的第三方二进制用不了
   这条路，那时需要 Droidian 那种加载时改写指令偏移的做法（上游 PR #575，只处理槽 3 / 4，没有处理栈保护槽）。
2. 金丝雀是编进 TLS 映像的固定值，每个进程、每个线程都一样：对 Android 库来说栈保护只剩"防意外"的作用。
3. 钩子表是按审计结果手工列的，不是证明。新碰到的未挂钩函数表现为崩溃，用 `tls-audit.py exports` 查。
4. 由 bionic 代码自己创建的线程（库内部调未挂钩的 `clone`）不会有这套设置；目前没遇到。

### 3.4 内核没有 PID 命名空间

原厂 GKI 和 stageA 的测试内核都是 `# CONFIG_PID_NS is not set`、`# CONFIG_USER_NS is not set`，LXC 用不了。
容器只能是"挂载命名空间 + pivot_root"，由此带来三件事（都已在 QEMU 里按这个条件验证）：

- Android init 不是 PID 1。`libprocessgroup` 只允许 PID 1 建 cgroup 层级，所以启动脚本替它挂 cgroup2 并建好
  `system`、`apps` 目录；否则每个服务都因 `createProcessGroup` 失败而起不来。
- init 会 `setns()` 回它保存的挂载命名空间，那一刻进程的根被重置为命名空间的根。只 chroot 的话 init 会落到宿主的
  根上（实测：`Failed to bind mount /bootstrap-apex`）。所以必须 pivot_root。
- init 的失败路径会重启整机（`reboot_on_failure`、`critical` 服务）。启动前从 bounding set 去掉 `CAP_SYS_BOOT`
  （实测：自检失败触发了重启流程，`reboot` 被拒绝，客体继续运行），并且把原厂 rc 里的 `critical`、
  `reboot_on_failure` 去掉。**拦不住的**是 init 关机流程里的 `kill(-1)`：没有 PID 命名空间时它会杀掉整机的进程，
  所以容器里不能触发 `sys.powerctl`。

自编内核请打开 `CONFIG_PID_NS`（最好连 `USER_NS`）：有了它容器可以换成标准的 LXC，上面三条都不需要。

### 3.5 SELinux：装入原厂策略，保持 permissive

原厂的 `servicemanager`、init、属性服务都要求 SELinux 可用（Halium 是把检查从源码里删掉）。PSL 不改二进制，
所以启动容器前把原厂的 `/odm/etc/selinux/precompiled_sepolicy` 装进内核，**始终 permissive，从不打开 enforcing**。
init 以 `u:r:init:s0` 启动，各服务按文件标签正常做域转换（实测 `servicemanager` 在 `u:r:servicemanager:s0`）。
副作用：glibc 一侧的进程都在 `u:r:kernel:s0` 域里，permissive 下只产生审计日志（量很大，真机上要限速或关掉 audit）。
不能用原厂 init 的 `selinux_setup` 阶段来装策略：user 版本会强制 enforcing，整个 glibc 系统都会被策略限制住。

### 3.6 HAL 全是 AIDL

vendor 的 VINTF 清单里 136 个 HAL 实例全部是 AIDL，没有 HIDL。`hwservicemanager` 能起来但没有用处，可以不启动。
glibc 一侧访问 HAL 用 `libgbinder`（`ApiLevel = 36`）。这个包还没打（§10）。

## 4. 盘点：要桥接的专有用户态

"加载"一列是 QEMU 里 libhybris 的实测（`logs/scan-qemu.tsv`）。

### 4.1 GPU

| | |
|---|---|
| 用户态库 | `/vendor/lib64/egl/{libEGL_adreno,libGLESv2_adreno,libGLESv1_CM_adreno,eglSubDriverAndroid,libq3dtools_*}.so`、`/vendor/lib64/hw/vulkan.adreno.so`、`libgsl.so`、`libadreno_utils.so`、`libllvm-glnext.so`、`libllvm-qcom.so`、`libOpenCL*.so`、`libCB.so`；入口是 `/system/lib64/{libEGL,libGLESv2,libvulkan}.so` |
| HAL 服务 | `vendor.qti.hardware.display.allocator`（gralloc 分配器，AIDL）；mapper 是进程内库 `/vendor/lib64/hw/mapper.qti.so` |
| 内核接口 | `/dev/kgsl-3d0`（`msm_kgsl.ko`）、dma-buf heap、`bytegpu.ko`（字节自己的模块，作用未查） |
| 固件 | `/vendor/firmware/gen80000_* / gen80200_* / gen80900_*`（sqe、aqe、gmu、zap） |
| 属性 | `ro.hardware.egl=adreno`、`ro.hardware.vulkan=adreno`、`ro.opengles.version=196610` |
| 加载 | 27/27 |
| 调用 | `eglGetDisplay` → Adreno 驱动开始初始化（打印版本信息），之后在没有 GPU 和 allocator 服务的环境里崩溃；Vulkan 同样 |
| 方案 | **libhybris**：`libEGL_libhybris`（glvnd）/ `/usr/lib/libhybris/replace/libvulkan.so`。窗口系统缓冲区需要容器里的 allocator 服务 |

备选（不用专有库）：Mesa 的 Turnip 有 KGSL 后端（`-Dfreedreno-kmds=kgsl`），可以在原厂内核的 `/dev/kgsl-3d0` 上直接跑
Vulkan，GL 用 Zink。Mesa 26.0 起有 Adreno 8 系的支持（只读到新闻，未读源码），这台设备的具体芯片号要上机读。
它绕开了 §3.3 的全部限制，值得在真机上和 libhybris 路线并排试；Arch 的 mesa 包没有开 KGSL，需要自己打包。

### 4.2 显示

| | |
|---|---|
| 用户态库 | `libbddisplay.so`（两个 ioctl 的包装，见 [`research/reverse-engineering/display-notes.md`](../../research/reverse-engineering/display-notes.md) §2.3）、`libxrdisplayconfig.so`、`libsdm*.so`、`libdisplayconfig.qti.so`、`libgralloc*.so`、`libdrm*.so`、`copro_mesh.so` |
| HAL 服务 | `vendor.qti.hardware.display.composer`（composer3，AIDL）、`…display.color`、`…display.demura`、`vendor.pico.hardware.display.config`（`IXrDisplayConfig`） |
| 内核接口 | `msm_drm.ko`（SDE，DRM/KMS）、`/dev/bd_display0`、`/sys/class/bytedance_feature/bd_display0/*`、`/dev/mesh_transfer` |
| 加载 | 81/85（3 个在加载时崩，其中 1 个因为依赖 libcrypto；1 个退出时崩） |
| 调用 | `bddisplay_check_power_state(0,0)` 返回 -1 / ENOENT（没有设备节点，符合预期） |
| 方案 | **不需要专有库就能点屏的部分自己做**：`/dev/bd_display0` 的两个 ioctl 和 LiteRPC 的 display start 都已有笔记，DRM/KMS 可以直接用。composer HAL 走**容器**，作为"先让原厂流程把链路拉起来"的手段 |

### 4.3 相机

| | |
|---|---|
| 用户态库 | `camera.qcom.core.so`、`camera.qcom.sm8850.so`、`libcamx*.so`（40 多个）、`libchi*.so`、`com.qti.*.so`（节点和 feature2 插件）、`/vendor/lib64/camera/components/` |
| HAL 服务 | `vendor.camera-provider`（高通）、`vendor.pico.camera-provider`（PICO），都是 AIDL camera provider |
| 内核接口 | `camera.ko`（`/dev/video*`、`/dev/v4l-subdev*`、media controller）、ICP / IFE / JPEG 的固件 |
| 加载 | 163/202。38 个加载时主动中止：都落在 `camera.qcom.core.so` 静态初始化里的 CamX 设置管理器（`LoadCamxSettingsOps`），是 CamX 自己的断言，不是链接问题；1 个超时 |
| 方案 | **容器**。相机数据经 provider 的 binder 接口出来（dma-buf），glibc 一侧用 libgbinder 或 droidmedia 一类的封装。透视相机在 Vivian 一侧，不走这条路 |

### 4.4 音频

| | |
|---|---|
| 用户态库 | `libpal*.so`、`libagm*.so`、`libar-*.so`、`/vendor/lib64/hw/libaudiocorehal.qti.so`、`libaudioeffecthal.qti.so` |
| HAL 服务 | `vendor.audio-hal-aidl`（`audiohalservice.qti`）、`vendor.audioadsprpcd_audiopd`、`vendor.adsprpcd` |
| 内核接口 | `audio_*_dlkm.ko`、`/dev/snd/*`、`frpc-adsprpc.ko`（fastrpc）、ADSP 固件 |
| 加载 | 22/38，另 13 个加载成功但进程退出时崩（析构阶段，binder 线程池），3 个加载时崩（2 个因为 libcrypto） |
| 方案 | **容器**。glibc 一侧接 PipeWire 需要一个 AIDL 音频 HAL 的客户端，没有现成的；先用容器里的 `tinyplay` 类工具验证出声 |

### 4.5 Wi-Fi / 蓝牙

| | |
|---|---|
| 内核 | `qca_cld3_peach_v2.ko` / `kiwi_v2` / `wcn7750`（按芯片选一个）、`cnss2.ko`、`cnss_nl.ko`、`cnss_prealloc.ko`、`wlan_firmware_service.ko`；蓝牙 `btpower.ko`、`bt_fm_swr.ko` |
| 固件 | `/vendor/firmware/{peach_v2,kiwi_v2,wcn7750}/`、`/vendor/etc/wifi/`；蓝牙固件在 `bluetooth` 分区（`/vendor/bt_firmware`） |
| 守护进程 / HAL | `cnss-daemon`、`vendor.wifi_hal_legacy`（AIDL）、`wpa_supplicant`（vendor 版）；蓝牙 `vendor.bluetooth-aidl-qti` |
| 加载 | 22/30（5 个因为 libcrypto，3 个退出时崩） |
| 方案 | **Wi-Fi 不需要 libhybris 也不需要 HAL**：glibc 的 `wpa_supplicant`（stageA 已选它）直接用 nl80211。需要的是固件加载：原厂内核没有 usermode helper，固件请求走 sysfs 回退接口，由**容器里的 ueventd** 应答（已在容器里运行）；或者 glibc 一侧写一个等价的小服务。蓝牙需要容器里的 HAL 加 bluebinder 一类的桥，接到 BlueZ |

### 4.6 XR / 协处理器

`literpc.so`、`lite_queue.so`、`copro_mesh.so` 等 11 个库全部能加载。PSL 已经有自写的 pico-copro，不依赖它们；
能经 libhybris 加载的意义是可以在同一个 glibc 进程里和原厂实现对拍。

### 4.7 其他会被用到的服务

属性服务（init）、`servicemanager` / `vndservicemanager`、`ueventd`（固件）、`qseecomd` / keymint（相机和 DRM 的可信应用）、
`rmt_storage` / `tftp_server`（调制解调器文件服务）、`vendor.sensors`（`sscrpcd`，ADSP 传感器）。都属于容器。

## 5. 挂载布局

```
/android                     Android 根（system 分区，system-as-root）        只读
/android/system_ext          system_ext 分区                                  只读
/android/product             product 分区                                     只读
/android/vendor              vendor 分区                                      只读
/android/odm                 odm 分区                                         只读
/android/apex                tmpfs；下面每个 APEX 一个回环挂载                只读
/android/dev                 容器的 /dev（tmpfs，宿主建，容器共享同一个实例）
/system /system_ext /product /vendor /odm /apex     glibc 一侧的同路径视图（rbind）
/dev/__properties__ → /android/dev/__properties__    属性区（容器的 init 建）
/dev/socket         → /android/dev/socket            属性服务、logd 的套接字
/dev/binderfs（binder / hwbinder / vndbinder）       宿主挂，容器里绑定同一个实例
```

- `psl-android-mount mount|umount|status`（`layout/`）：读 `/etc/psl/android-mounts.conf`（每行"挂载点 来源 类型"，
  来源可以是块设备、镜像文件或目录），先挂根，再挂其余分区，再挂 APEX，最后建同路径视图。
- 同路径视图必须是**挂载**，不能是软链接：链接器按真实路径核对库的位置，软链接会得到 `library not found`（实测）。
- `psl-apex`（`layout/psl-apex.c`）：解析 zip，找到以"存储"方式放置的 `apex_payload.img`，用带偏移的只读回环设备挂载
  （ext4 或 erofs）；`.capex` 先把 `original_apex` 解压到 `/run/psl/apex`。名字取自 `apex_manifest.pb`。
  不做 dm-verity（底下的分区由 AVB 保护）。默认挂 `com.android.runtime`（bionic 和链接器）、`art`、`i18n`、`tzdata`、`vndk.v34`。
- **链接器命名空间**：glibc 一侧不提供 `/linkerconfig`，libhybris 的 q 链接器退回到单一默认命名空间
  （`/vendor/lib64/egl:/vendor/lib64/hw:/vendor/lib64:/odm/lib64:/system_ext/lib64:/system/lib64` 加 runtime / i18n APEX）。
  这是 libhybris 发行版一贯的用法，好处是 vendor 库和 system 库可以互相看到；容器里是原厂 `linkerconfig` 生成的完整配置。
- 真机上原厂分区在 `super` 里：由 stageA initramfs 的 `psl-tool lpmapx` 映射成只读 dm 设备，配置文件里写映射后的设备名
  （示例 `layout/android-mounts.conf.example`）。这一步需要 stageA 配合（§10）。
- systemd 单元：`psl-android-mount.service`、`psl-android-container.service`。单元不依赖设备单元（原厂内核没有 devtmpfs）。

## 6. Android 容器

`psl-android-container start|stop|status|wait-ready|exec <命令>`（`container/`）。启动顺序：

1. 挂 binderfs，三个节点改成 0666（原厂 `ueventd.rc` 也是 0666）。
2. 内核里没有策略时装入原厂 `precompiled_sepolicy`（`psl-selinux-load`：一次 `write()` 写完），确认 permissive。
3. 在宿主命名空间建 `/android/dev`（tmpfs + 基本节点），宿主的 `/dev/__properties__`、`/dev/socket` 指过去。
4. 生成 rc：`init.psl.rc` 作为 `/system/etc/init/hw/init.rc`；五个分区的 `etc/init/*.rc` **只保留服务定义**，
   `on <触发器>` 动作、`import`、`critical`、`reboot_on_failure` 都去掉（原厂的动作会挂分区、起 vold、跑失败即重启的自检）。
   `PSL_ANDROID_RC_ACTIONS=keep` 可以保留原厂动作，真机上逐步放开时用。
5. 新挂载命名空间里补上第一阶段 init 做的挂载（proc、sys、selinuxfs、`/mnt`、`/data` 的 tmpfs、cgroup2），
   pivot_root 到 `/android`，去掉 `CAP_SYS_BOOT`，以 `u:r:init:s0` 执行 `/system/bin/init second_stage`。
6. init 会在 `/apex` 上盖一个空 tmpfs。宿主已挂好的 APEX 在容器里另露一份到 `/oem`，生成的 rc 在 `early-init`
   开头把它们逐个绑定回 `/apex`；随后 `perform_apex_config --bootstrap` 由原厂 `linkerconfig` 生成链接器配置。
7. `init.psl.rc` 启动 `ueventd`、`logd`、`servicemanager`、`hwservicemanager`、`vndservicemanager`。
   HAL 分组按需启动：`setprop psl.container.hal.graphics 1`（allocator + composer）、`…hal.camera`、`…hal.audio`。

停止：按根目录识别容器里的进程，先停服务再停 init。

## 7. 复现

```
./run-all.sh              # 全部：软件包（含第二次构建比对）→ 镜像 → TLS 审计 → QEMU → logs/summary.txt
./run-all.sh --quick      # 不做可复现性比对
./run-all.sh --no-scan    # QEMU 里不跑 393 个库的加载扫描
```

前提（都是只读引用）：Docker（包构建、原厂镜像生成和 `run-all.sh` 里的检查仍在容器里：原厂文件树在 WORK 之外的
`/Volumes/psl-casefs`，Builder VM 只共享 WORK）；`devtools` 的 `psl-sdk:latest` 镜像（Arch Linux ARM 构建环境）；
`stageA/out/rootfs/psl-rootfs-aarch64.erofs` 和 `stageA/out/test-kernel/`；原厂文件树
`/Volumes/psl-casefs/6.3.1-b19307/{fs,apex}` 和 `6.3.1-b19307/images/{vendor,odm}.img`。路径都可以用 `env.sh` 里的变量改。
第一次运行会联网取 AOSP 的 7 个项目（稀疏克隆，11 MB）和 libhybris 的 git 仓库，之后用 `cache/`。

`qemu/run-qemu-test.sh` 单独跑时 2026-12-14 起默认不用 Docker（`PSL_HYBRIS_RUNNER=builder`）：initramfs 在 Builder VM 的
SDK 根里打（静态的 busybox 来自阶段 A 的 rootfs），QEMU 是宿主上的 `qemu-system-aarch64`（Homebrew，TCG，参数和容器里相同），
超时用 Homebrew coreutils 的 `timeout`；`PSL_HYBRIS_RUNNER=docker` 还走原来的 `psl-hybris-tools:1`。2026-12-14 禁用 Docker 跑过一次：
100 秒，`GUEST-DONE fails=0`，40 个结果行和 Docker 的记录相比只差进程号，和 `RESULT install` 一行多出的说明“（rootfs 里已有同版本，文件齐全）”。阶段 A 的 rootfs 现在自己装着 libhybris、psl-hybris，
客体里版本相同时不再重装（只核对文件），见 `tests/guest-run.sh`。

### 7.1 软件包（`pkg/`）

- `android-headers`：`fetch-aosp.sh` 按标签稀疏克隆 `hardware/libhardware`、`hardware/libhardware_legacy`、`system/core`、
  `system/logging`、`system/media`、`bionic`、`frameworks/native` 的头文件目录，核对 `aosp.lock` 里的提交号，打成确定性的 tar
  （PKGBUILD 里锁了它的 SHA-256）；提取用 libhybris 自带的 `extract-headers.sh`（补了 Android 10 以后搬走的三个路径）。
  另带 `android-gcc-compat.h`：Android 16 的头文件用了 clang 的可空性标注和 bionic 的可用性宏，GCC + glibc 下要补定义。
- `libhybris`：`--enable-arch=arm64 --enable-wayland --enable-glvnd --enable-property-cache --enable-adreno-quirks`。
  补丁 `0001-build-with-android16-headers.patch`：去掉依赖已删除头文件的 `test_lights`，给一组 Vulkan beta 扩展加条件编译。
  和 libglvnd / mesa 重复的 Khronos 头文件不装；会顶替系统同名库的 `libvulkan.so`、`libOpenCL.so`、`libwayland-egl.so`
  装到 `/usr/lib/libhybris/replace/`，需要的进程用 `LD_LIBRARY_PATH` 选用。
- `psl-hybris`：本目录的 `compat/`、`layout/`、`container/`、`tests/`、`tools/`。

### 7.2 QEMU 客体（`qemu/`、`tests/guest-run.sh`）

`qemu-system-aarch64 -M virt -cpu max`（TCG），内核是 stageA 的测试内核（主线 6.12.58，配置逐项对齐原厂 GKI：
没有 devtmpfs、没有 PID / user 命名空间，有 binderfs 和 SELinux）。根是 stageA 的 Arch rootfs（只读）叠 tmpfs，
`pacman -U` 装上面的包（2026-12-11 以前 rootfs 里还没有 wayland / libglvnd，测试时跳过依赖检查，只用到 libhybris-common；现在阶段 A 的 rootfs 已带这两个包并预装 libhybris、psl-hybris，版本相同时不重装，见上面和 `tests/guest-run.sh`）。
磁盘：原厂 `vendor.img`、`odm.img` 原件；Android 根和 system_ext 是 `qemu/build-stock-images.sh` 从解包目录重建的
erofs（本机没有这两个分区的原始镜像）。重建时按原厂 `file_contexts` 重新打 SELinux 标签，属主统一成 root，
并去掉 APK、Java 框架、字体、算法数据。**它不是原厂镜像的等价物**，由此带来一处已知偏差：`/system/bin/logd` 是
`0550 root:logd`，属主变成 root 后 logd 用户执行不了，所以 logd 一项标为 SKIP。

## 8. 验证结果

最近一次完整运行的结果在 `logs/summary.txt`，串口日志 `logs/qemu-guest.log`，逐库结果 `logs/scan-qemu.tsv`。

| 步骤 | 结果 |
|---|---|
| 软件包 | 3 个包构建成功；第二次独立构建 SHA-256 相同 |
| 布局 | 4 个分区 + 5 个 APEX 挂载成功，8 个检查点就绪 |
| 函数调用（容器前 / 容器后） | 通过：bionic libc、zlib、libc++ / libutils、liblog、线程、属性、libbddisplay、literpc。容器启动后 `property_get` 从 `unset` 变成 `36` |
| TLS 填充 | 自带 TLS 的可执行文件：不链接填充目标文件时垫片拒绝运行（退出码 97）；链接后正常 |
| 加载扫描 | GPU 27/27、XR 11/11、显示 81/85、相机 163/202、音频 22/38（+13 退出时崩）、无线 22/30（+3 退出时崩） |
| 容器 | 启动、getprop、setprop、`service list`、`vndservice list` 通过；四个核心进程在正确的 SELinux 域里；停止后没有残留进程 |
| HAL 试启动 | allocator、composer 被 init 拉起，allocator 以状态 1 反复退出（没有 GPU / 显示硬件，符合预期） |

### 已知问题

1. **BoringSSL（`/system/lib64/libcrypto.so`）经 libhybris 加载时中止**。它是 FIPS 模块，加载时做自检。
   同一个文件用原厂链接器跑自检是通过的（容器里 `boringssl_self_test64` 退出码 0），所以是 libhybris 环境特有的，
   原因没查明（怀疑完整性校验或自检用到了未挂钩的路径）。影响：依赖 libcrypto 的库在 glibc 进程里加载不了
   （扫描里显示 1、音频 2、无线 5 个）。GPU 的 27 个库都不依赖它。
2. **EGL / Vulkan 在模拟环境里崩溃**。驱动已经开始初始化；没有 `/dev/kgsl-3d0` 和 allocator 服务，无法区分
   "缺硬件"和"垫片还有漏的函数"。要上真机才能继续。
3. **相机 38 个库加载时中止**：CamX 设置管理器在静态初始化里主动 abort。相机走容器，这不挡路。
4. **音频 13 个、无线 3 个库在进程退出时崩**（加载和初始化成功）。和 binder 线程池的析构有关，长期运行的进程不受影响。
5. `lshal` 在容器里段错误（它查的是 HIDL，这台设备没有 HIDL HAL）。
6. permissive 下审计日志量很大。

## 9. 真机上才能验证的部分

没有确认 bootloader 解锁和恢复手段之前，下面的都不要做。顺序是从不改变设备状态的开始。

| 步骤 | 做什么 | 判据 |
|---|---|---|
| 0 | 在原厂 Android 上只读采集（adb）：`getprop`、`service list`、`/proc/mounts`、`/dev/kgsl-3d0` 是否存在、GPU 芯片号（`/sys/class/kgsl/kgsl-3d0/gpu_model`）、页大小（`getconf PAGE_SIZE`） | 和本文的假设对照。**页大小如果是 16K**：libhybris 的 q 链接器把页大小写死成 4096，需要先改 |
| 1 | PSL 启动后 `psl-android-mount mount`（分区由 `psl-tool lpmapx` 映射） | `psl-android-mount status` 全部就绪；`/apex/com.android.runtime/bin/linker64` 可执行 |
| 2 | `hybris-run /usr/lib/psl/hybris/tests/hybris-func`、`scan-libs.sh` | 和 QEMU 的结果一致；不同的地方逐个看 |
| 3 | `psl-android-container start`、`wait-ready` | 同 §8 容器一行；另看 `dmesg` 里 ueventd 是否应答了固件请求 |
| 4 | `setprop psl.container.hal.graphics 1` | `service list` 里出现 `vendor.qti.hardware.display.allocator.IQtiAllocator/default`、`android.hardware.graphics.composer3.IComposer/default` |
| 5 | GPU 离屏：libhybris 自带的 `test_egl_configs`、`test_vulkan`（都不需要显示） | 列出 EGL 配置；`vkEnumeratePhysicalDevices` 返回 Adreno。这是 §3.3 垫片的真正考验：崩在哪个函数就补哪个钩子 |
| 6 | GPU 上屏：先用 `test_hwcomposer`（经 composer HAL），再试直接 DRM/KMS | 头显出图。前提是 Vivian 一侧已由 bootsrv 拉起（A4），显示模式见 [`research/reverse-engineering/display-notes.md`](../../research/reverse-engineering/display-notes.md) |
| 7 | 并排试 Turnip + KGSL（§4.1 的备选） | `vulkaninfo` 报告 Turnip；跑通的话 GPU 可以不用专有库 |
| 8 | 相机：`setprop psl.container.hal.camera 1`，容器里用原厂的测试客户端取帧 | provider 注册，取到一帧 |
| 9 | 音频：`setprop psl.container.hal.audio 1`，容器里播放测试音 | 出声 |
| 10 | Wi-Fi：加载 wlan 模块，看 ueventd 应答固件请求，`wpa_supplicant` 关联 | 拿到地址 |

每一步都先在 `PSL_ANDROID_RC_ACTIONS=strip`（默认）下试；HAL 起不来时对照原厂 rc 里被去掉的动作
（建目录、改 sysfs 权限、设属性），把需要的几条加进 `init.psl.rc`，不要整份放开。

## 10. 还缺什么、需要谁配合

| 事项 | 找谁 |
|---|---|
| 自编内核打开 `CONFIG_PID_NS`（和 `USER_NS`）；有了之后容器换成 LXC，§3.4 的三条变通都可以去掉 | 自编内核的会话 |
| rootfs 加 `wayland`、`libglvnd`（libhybris 的 EGL 封装依赖），并预装本目录的三个包 | stageA：2026-12-11 已做（见 [stageA README](../stageA/README.md) §13.1） |
| initramfs 把 `system / system_ext / product / vendor / odm` 映射成只读 dm 设备（现在只映射 PSL 自己的分区），或者把 `psl-tool` 放进 rootfs | stageA：2026-12-11 已做（`system`、`system_ext`、`product`、`odm` 映射成只读设备；`vendor` 原来就映射），见 [stageA README](../stageA/README.md) §13.1 |
| `psl pkg` 接入这三个包（PKGBUILD 在 `pkg/`） | devtools |
| Monado 等自带 TLS 的程序要链接 `psl-tlspad.o`（§3.3 限制 1）；或者决定 GPU 走 Turnip + KGSL | monado-pico |
| `libgbinder`、`libglibutil` 打包（`ApiLevel = 36`），glibc 一侧访问 HAL 用 | 未做 |
| BoringSSL 自检中止的原因 | 未做 |
| 16K 页内核下的 q 链接器 | 取决于真机采集结果 |
| 审计日志限速；容器日志（logd）接到 journald | 未做 |

## 11. 目录

```
README.md            本文
run-all.sh  env.sh   一键验证；公共环境（版本锁定、路径）
pkg/                 三个 PKGBUILD、AOSP 头文件来源的抓取脚本和提交号锁、构建脚本
compat/              libpsl-bionic-compat（垫片）、psl-tlspad、hybris-run
layout/              psl-apex、psl-android-mount、配置示例、systemd 单元
container/           psl-android-container、init.psl.rc、psl-selinux-load、systemd 单元
tests/               hybris-load、hybris-func、tls-exe、scan-libs.sh、guest-run.sh（QEMU 客体）
tools/               tls-audit.py、needed-closure.py
qemu/                build-stock-images.sh、guest-init、run-qemu-test.sh
docker/              工具镜像（QEMU、erofs-utils）
logs/                日志。测试结果、汇总和审计表入库（只有库、服务的文件名和符号名）；其余不入库
out/  cache/         产物和下载物（不进仓库）
```

可以进仓库的：除 `out/`、`cache/` 和 `logs/` 里未审查的日志以外的全部。这些文件里没有原厂二进制、反汇编或密钥；
出现的原厂内容只有库和服务的文件名、导出符号名和属性名。

磁盘占用：`out/` 约 0.9 GB（两个 erofs 镜像 850 MB、三个包、initramfs），`cache/` 约 40 MB，
Docker 镜像 `psl-hybris-tools:1` 约 0.5 GB。`out/stock-images/` 删掉后 `run-all.sh` 一分半钟重建。

来源和许可：libhybris（Apache-2.0）和 AOSP 头文件（Apache-2.0）原样使用，各自的许可随包分发；本目录新写的文件按 MIT。
