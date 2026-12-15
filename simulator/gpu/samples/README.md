# M5.10 客体 Vulkan 样例（vkgpu-sample）

[加速与测试策略](../../../docs/simulator/acceleration-and-testing.md) M5.10.2–M5.10.3 用的最小客体样例，Venus（[gpu-venus.md](../../../docs/simulator/gpu-venus.md)）和 rutabaga/gfxstream（[gpu-gfxstream.md](../../../docs/simulator/gpu-gfxstream.md)）两条路线共用。M5.10 的结论（2026-12-14：Venus 接通、要显式选用，gfxstream 停在跨进程共享图像，默认仍是 Lavapipe）见 [gpu-m510-results.md](../../../docs/simulator/gpu-m510-results.md)。无窗口，只需要 Vulkan 1.2 加载器和一个 ICD。

| 子命令 | 做什么 |
|---|---|
| `info` | 设备名、驱动身份（`VkDriverId`、driverName、driverInfo）、API 版本、队列族、内存堆和类型、全部设备扩展，JSON |
| `compute [--n N] [--rounds R] [--reps K]` | 固定输入的整数计算 `y[i] = mix32^R(x[i] ^ seed) + i`。输入、输出、读回区三个不同的非零偏移；派发写设备内存并发信号量，第二次提交等信号量后拷到主机可见缓冲，栅栏等完逐项比 CPU 参考；读回区前后各 64 个哨兵字。每次换 seed，旧结果会被认出来 |
| `render [--size WxH] [--reps K] [--inflight 1\|2] [--loops L]` | 离屏 `R8G8B8A8_UNORM` 色块：内部剪裁区 `r=x, g=y, b=x^y^frame, a=frame*7+1`，16 像素边框是随帧变化的清屏色。拷到缓冲的非零偏移，逐像素比较。`--inflight 2` 两帧同时在路上；`--loops` 加大每像素的整数运算量（结果不变） |
| `all` | `compute` + `render`（默认参数） |
| `phases idle:10,compute:10,render:10 [--log FILE]` | 同一个设备上按时段交替空闲、计算、渲染（抽查读回），每次提交一行日志（客体单调时钟），给宿主对齐 GPU 轨迹用 |

共同选项 `--expect venus|lavapipe|gfxstream|moltenvk|any`：驱动身份不符时不做测试，退出码 3。**自动回退到 CPU 的结果不能算成 GPU 通过**（文档第 1 节），所以加速路线的验收一律带 `--expect`。

退出码：0 全部通过；2 有检查失败；3 驱动身份不符；1 Vulkan 调用失败或用法错误。输出里 `wall_ms` 含 CPU 写哨兵和逐项检查，`fence_ms` 只是提交到栅栏返回，`gpu_ms` 是两次时间戳之差（不可信时记 -2：实测 Venus→MoltenVK 下计算派发前后的一对时间戳会倒序）。

## 构建

Builder VM 里（着色器用 glslangValidator 编成 SPIR-V 头文件嵌进可执行文件，客体不需要着色器编译器）：

```bash
tools/workspace.py psl builder job --start --collect gpu/samples/bin simulator/gpu/samples/build.sh
```

产物在构建副本的 `gpu/samples/bin/`（`vkgpu-sample`、`SHA256SUMS`、`toolchain.txt`）。

也能直接在 Mac 上编译，对着 MoltenVK 跑（宿主原生对照）：

```bash
T=$(mktemp -d); for s in mix.comp fill.vert fill.frag; do glslangValidator -V --target-env vulkan1.1 --vn "${s//./_}" -o "$T/$s.h" simulator/gpu/samples/shaders/$s; done
clang -std=c11 -O2 -I"$T" -I/opt/homebrew/include -L/opt/homebrew/lib -o "$T/vkgpu-sample" simulator/gpu/samples/vkgpu-sample.c -lvulkan
"$T/vkgpu-sample" all --expect moltenvk
```

## 客体里选驱动

```bash
VK_DRIVER_FILES=/usr/share/vulkan/icd.d/virtio_icd.json vkgpu-sample all --expect venus      # Venus（vulkan-virtio）
VK_DRIVER_FILES=/usr/share/vulkan/icd.d/lvp_icd.json vkgpu-sample all --expect lavapipe      # Lavapipe 对照
```

ICD 清单的文件名以包实际装的为准（Arch Linux ARM 26.3.1：`virtio_icd.json`、`lvp_icd.json`）。
