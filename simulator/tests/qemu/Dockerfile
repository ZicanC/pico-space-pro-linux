# psl-sim-tools:2 —— simulator/tests/qemu 的测试容器：跑 QEMU（TCG），以及给 Vivian 后端的场景做一个小 initramfs（busybox-static、cpio）。
# Debian trixie：QEMU 10.x，和 compositor、desktop 的测试容器同一个版本线。
FROM debian:trixie
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 ca-certificates qemu-system-arm qemu-utils busybox-static cpio \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* \
 && qemu-system-aarch64 --version | head -1 > /etc/psl-sim-qemu-version
