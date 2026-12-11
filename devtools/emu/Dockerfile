# psl emu 的 QEMU 容器镜像（common.EMU_IMAGE = psl-emu-qemu:1），由 `psl emu start` 按需构建。
#   Debian bookworm + qemu-system-aarch64（Docker Desktop 里没有 KVM，只能 TCG）
#   qemu-utils：qemu-img（建 qcow2 覆盖层）；socat：串口控制台 / 监视器套接字；lz4 + cpio：打包伪 vendor_boot ramdisk。
# 按 Docker 的本机平台构建和运行（psl 不加 --platform）：qemu-system-aarch64 在 x86_64 宿主上也是原生程序，
# 不会在 qemu-user 里再翻译一层。
# 只装必需的包（--no-install-recommends：不要 GUI、EFI 固件、iPXE 选项 ROM；virtio-net-pci 用 romfile= 关掉 ROM）。
# 运行脚本（emu/in-container/）在运行时只读挂载到 /opt/psl-emu，改脚本不需要重建镜像。
#
# 可复现性：基础镜像按摘要固定（debian:bookworm 的多架构索引，arm64/amd64 都能用）。apt 装的包版本没有固定
# （Debian 的普通源只有当前版本；要逐位可复现得改用 snapshot.debian.org 并写死版本），所以不同时间构建的镜像
# QEMU 的补丁版本可能不同：实际版本写在镜像的 /etc/psl-emu-qemu-version 里，psl emu 每次启动时记进 emu.json。
FROM debian:bookworm@sha256:1d04200c2ece1d4d75a2a6f8e11ebce7d86a2ae28b34bb2c9cbb3ee9f4953e75
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      qemu-system-arm qemu-utils socat lz4 cpio \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* /usr/share/locale/* \
 && qemu-system-aarch64 --version | head -1 > /etc/psl-emu-qemu-version \
 && cat /etc/psl-emu-qemu-version
LABEL org.opencontainers.image.title="psl-emu-qemu" \
      org.opencontainers.image.description="PSL devtools virtual device: qemu-system-aarch64 (TCG) for psl emu"
