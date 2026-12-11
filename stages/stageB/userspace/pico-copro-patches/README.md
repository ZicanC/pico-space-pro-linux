# pico-copro 补丁（提案，构建时可选应用）

`userspace/pico-copro/` 是 `WORK/pico-copro` 的逐字节副本（`SOURCE.txt` 记来源与 sha256，`userspace/tools/copy-pico-copro.sh --check` 校验），作为 P3 基线**不改**。修正只以补丁形式放在这里，由 `userspace/build.sh --patches 1`（或环境变量 `PICO_PATCHES=1`）在暂存副本 `out/userspace/build/pico-copro-p1/` 上按文件名顺序 `patch -p1 -F0` 应用；默认 `PICO_PATCHES=0`（基线）。两种构建每次都编，两份 `test_host` 都必须通过【确认】`logs/p1-userspace-build.log`（p0、p1 各 `90 checks, 0 failures`）。

这些补丁是给主会话的提案（是否合回 `WORK/pico-copro` 由主会话决定）。

| 补丁 | 问题（依据） | 对 P3 的影响 | 默认 |
|---|---|---|---|
| `0001-literpc-reuse-unopened-endpoint.patch` | `open_eptdev` 的同名端点复用条件反了：pico-copro 在 `addr == -1`（存在但无人打开）时返回 `-EEXIST`，有地址（正被占用）时反而去复用。原厂库与内核相反：未打开 → 复用；已打开 → `Duplicate name`，`-EINVAL`【确认】`docs/p0-dep-literpc-litequeue.md` Part III #1 | 15 步场景单次运行**不触发**（客户端名含 pid/tid/计数，`drv_echo` 在第 14 步销毁）【推断：代码路径】。但同一次启动里先后跑多次场景、且前一次没走到第 14 步（超时被杀）时，遗留的 `svr-drv_echo` 让下一次第 5 步失败（基线）/ 被复用（补丁，同原厂）。P3 规定一次启动只跑一次场景（`payloads/scenario`），所以不是必需 | 0 |
| `0002-literpc-server-no-empty-reply.patch` | 服务端回调输出长度 0 时 pico-copro 照样写 16 字节，内核拒绝（write 长度 17..1016，`-EINVAL`）；原厂内核服务端的做法是"空输出不回复"【确认】同上 Part III #2、Part I §3 | 场景里唯一的服务端 `drv_echo` 总有输出（≥ 5 字节）→ **不触发**。补丁只去掉一次必然失败的 write 与日志，对端看到的结果相同（都收不到回复） | 0 |

未做补丁的已知差异（判断为不影响 P3 场景，记录备查）：
- Part III #2 客户端发空请求（`in_len == 0`）：原厂库行为未核对，保持原样（内核 `-EINVAL` → pico-copro 折成 `-EIO`）。场景没有空请求。
- Part III #4 write 错误一律折成 `-EIO`：场景第 15 步 stall 期间不发 LiteRPC 调用（`driver-plan.md` §7.2），不触发。
- Part III #7 `lq_open` 用 `pthread_once` 缓存第一次失败的 `/dev/lq` 打开：`driver-native` 在第一次 `lq_*` 前等 `/dev/lq` 出现且状态页 +4 == 1（`p0-feasibility.md` §8 (d)），copro-cli payload 先 `psl-waitfor`。
- Part III #3 488 字节告警：只在 `PICO_COPRO_DEBUG=1` 时打印，无功能影响。
