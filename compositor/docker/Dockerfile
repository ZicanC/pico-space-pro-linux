# psl-compositor-tools:1 —— 本目录的构建 / 测试容器：编测试内核、跑 QEMU（TCG）、处理镜像和截图。
# Debian trixie：QEMU 10.x（virtio-gpu 支持 xres/yres/refresh_rate 和多输出）。
FROM debian:trixie
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential bc bison flex libssl-dev libelf-dev xz-utils cpio kmod python3 ca-certificates \
      gnupg dirmngr patch \
      qemu-system-arm qemu-utils socat lz4 e2fsprogs \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* \
 && qemu-system-aarch64 --version | head -1 > /etc/psl-compositor-qemu-version
