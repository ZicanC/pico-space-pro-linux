# 工具

固件全量分析的脚本在 [analysis/](../analysis/README.md)。

## 自研工具

| 工具 | 用途 |
|---|---|
| [`ota_inspect.py`](ota_inspect.py) | 只读查看 A/B OTA 包（zip 或 `payload.bin`）的元数据和分区清单，不解包。只用 Python 标准库。 |
| [`workspace.py`](workspace.py) | 生成和核对构建副本，再转给 `psl` 或旧脚本：`check`、`prepare`、`run`、`psl …`。见 [工作区指南](../docs/workspace.md) |
| [`clean-checkout.py`](clean-checkout.py) | 做一份只带列出输入的干净检出，给无 Docker 全量回归用（M5.9） |
| [`sync-work.sh`](sync-work.sh) | 已停用，只打印提示。改用 `tools/workspace.py prepare` |

```bash
python3 tools/ota_inspect.py ota.zip              # 文本
python3 tools/ota_inspect.py ota.zip --markdown   # Markdown 表格，可贴进 docs/firmware/
python3 tools/ota_inspect.py ota.zip --json       # JSON
```

## 外部工具

| 分析对象 | 工具 | 输出 |
|---|---|---|
| 镜像类型与校验 | `file`、`shasum`、Binwalk | 镜像清单与来源 |
| 动态分区 / OTA | [payload-dumper-go](https://github.com/ssut/payload-dumper-go)、`lpunpack`、`simg2img` | 分区镜像 |
| 文件系统 | `e2fsprogs`、`erofs-utils` | 只读文件清单 |
| 内核与设备树 | `unpack_bootimg`、`dtc` | 启动结构、硬件节点 |
| 二进制与服务 | `readelf`、Ghidra、JADX | 接口与依赖说明 |
| 启动验证 | `avbtool` | 签名与验证结构 |

## 获取 OTA 链接

使用第三方工具 [AmeChanRain/pico_ota_checker](https://github.com/AmeChanRain/pico_ota_checker)。它内置了从官方应用里提取的接口密钥，所以**本仓库不收录它的代码**，只引用链接。
