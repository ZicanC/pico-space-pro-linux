# psl-desktop-tools:1 —— 本目录的测试容器：跑 QEMU（TCG）、处理截图。
# Debian trixie：QEMU 10.x（和 compositor 的测试容器同一个版本线）。检查脚本只用 python 标准库。
FROM debian:trixie
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 ca-certificates qemu-system-arm qemu-utils e2fsprogs \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* \
 && qemu-system-aarch64 --version | head -1 > /etc/psl-desktop-qemu-version
