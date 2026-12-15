# difftest：原厂库 vs pico-copro 差分测试（只在本地跑，不发布）

没有实机时，用 SpaceOS 自己的用户空间验证 pico-copro 与原厂 `literpc.so` / `lite_queue.so`
**对内核驱动的行为逐字节一致**。

```
┌ chroot：SpaceOS 用户空间（bionic）┐     ┌ Debian（glibc）──────────────┐
│ copro-driver（bionic 版）          │     │ copro-driver（glibc 版，同一源码）│
│  → /vendor/lib64/literpc.so        │     │  → libpicocopro.so              │
│  → /vendor/lib64/lite_queue.so     │     │                                 │
│  → shim.so（LD_PRELOAD，bionic 版）│     │  → shim.so（LD_PRELOAD，glibc 版）│
└────────────────┬──────────────────┘     └──────────────┬──────────────────┘
                 └──── /dev/literpc_ctrl* /dev/literpc* /dev/lq，sysfs ─────┘
                                       ↓
            copro-sim：模拟 copro_literpc + copro_litequeue 驱动和 Vivian 侧服务
            （名字服务、brpc_tracking_svr、队列生产者、状态页），输出规范化记录
```

## 运行

```bash
./difftest.sh          # 结果在 out/：vendor.out / mine.out（API 结果）、*.transcript（设备操作记录）、diff.*
```

前提：Docker（arm64）、已解包的分区 `/Volumes/psl-casefs/6.3.1-b19307/fs/{system,vendor,system_ext}`、
解出的 runtime APEX `/Volumes/psl-casefs/6.3.1-b19307/apex/com.android.runtime`（`com.android.runtime.apex` → `apex_payload.img` → debugfs rdump）。

**仍只走 Docker（2026-12-14 复核）。** 其它本地工具都换成了 Builder VM 和原生 QEMU，这个没有换，原因：

- 要用户自己解包的原厂分区：system 一个就约 11 GB，在区分大小写的卷上，不在构建副本里。Builder VM 只经 9p 看得到构建副本，
  别处的目录要先复制进去，每次复制十几 GB 不合理；只复制用到的库，要在宿主上按 Android 的绝对软链接（`/apex/...`）解析依赖，
  搭出来的就不是原来那份 chroot 了。
- bionic 一侧要 clang 和 lld（`--target=aarch64-linux-android30`）。SDK 根刻意不装 clang；Builder VM 自己有，但要改成在虚拟机里
  另搭一次性的根。
- 记录里有端点名，端点名是程序的完整路径（`/data/copro-driver`）：glibc 一侧也要在这个路径上运行，要一个一次性的根。
- 它是一次性的核对工具（最后一次运行 2026-12-10），不在 CI、`psl test all` 和任何默认流程里。

要在没有 Docker 的机器上跑，得先解决前两条。

## 文件

| 文件 | 作用 |
|---|---|
| `sim.c` | copro-sim：驱动 + Vivian 服务模拟，写规范化记录（进程号、随机 seqno 已归一化） |
| `shim.c` | LD_PRELOAD 拦截层：设备节点 → 连接模拟器的套接字；ioctl / mmap / close 转发；记录 sysfs 访问 |
| `driver.c` | 测试场景（15 步），bionic 与 glibc 两个版本用同一源码，通过 dlopen 调被测库 |
| `crt_bionic.c` | 不依赖 NDK 的 bionic 启动桩（`_start` → `__libc_init`） |
| `mini.h` / `proto.h` | 两种 libc 共用的最小声明 / 拦截层与模拟器的消息格式 |
| `run.sh` | 容器内：构建、搭 chroot、两边各跑一次、比对 |

## 覆盖范围（15 步）

按名字连接（含名字服务查询）、带超时调用、同步调用、异步调用、建服务端并被反向调用、
600 / 1001 字节负载、回复缓冲区过小、连接不存在的服务；
LiteQueue 打开 / geometry / 可读数量 / 读取内容与顺序 / 溢出覆盖 / 打开不存在的队列；
状态页：PCIe 卡住、离线、挂起（WAKEUP）、离线时关闭、重复关闭；断开 / 销毁。

比对内容：每一步的 API 返回值和数据；每一次 open / close、ioctl（命令号、完整参数字节）、
写给驱动的消息（目标地址、seqno、保留字节、负载）、驱动回送的消息、mmap 偏移和长度、sysfs 打开和目录遍历的路径及顺序。

## 结果（2026-12-10）

连续 3 次：**API 输出一致，设备操作记录 155 行一致（含 44 次 sysfs 访问）**。

差分测试发现并修复了 pico-copro 的 6 处不一致：
1. LiteQueue 没有检查驱动状态页（在线 / PCIe 卡住 / 挂起 / 用户计数）
2. LiteQueue 句柄关闭后释放内存，原厂是固定 64 槽位表，关闭后使用安全地返回 −1（原为释放后使用风险）
3. `lq_close` 的顺序和返回值（先 munmap，驱动不可用时跳过 CLOSE，总返回 0；重复关闭的原厂行为也已复现）
4. 端点设备打开顺序：原厂在打开 `/dev/literpcN` 之后才关闭控制设备
5. 销毁服务端时多发了一次 DESTROY_EPT
6. 客户端端点名应使用完整程序路径（先前已修）

另外确认：原厂 `literpc_disconnect_server` / `destroy_server` 的返回值无意义（尾调用日志函数）。

## 局限

- 只证明两个库**对驱动的行为一致**；驱动和 Vivian 的真实反应是模拟的，需要真机验证。
- 模拟器的地址分配、队列偏移是自定的，真实内核可能不同（两个库都只是透传，不影响一致性结论）。
- 未覆盖：`copro_sensor` 字符设备（原厂没有对应的用户态库可比）、追踪服务的上层代理库（`libpxrproxyservice`，C++，需要 binder 环境）。
