# 校验清单

只存哈希值，不存固件。校验本地文件：

```bash
cd /path/to/firmware
shasum -a 256 -c /path/to/pico-space-linux/manifests/SHA256SUMS
```

| 版本 | 文件 | 来源 |
|---|---|---|
| 6.3.1 b19307 | `6.3.1-202612040221-RELEASE-user-swan-b19307-8776509601.zip` | PICO 官方 CDN，见 [docs/firmware/6.3.1-b19307.md](../docs/firmware/6.3.1-b19307.md) |

新增固件时：在这里加一行，并在 `docs/firmware/` 写一份对应的报告。按计划书要求，原始文件保留两份备份。
