# psl-sim-tools:1 —— simulator/tests/qemu 的测试容器：只用来跑 QEMU（TCG）。
# Debian trixie：QEMU 10.x，和 compositor、desktop 的测试容器同一个版本线。
FROM debian:trixie
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 ca-certificates qemu-system-arm qemu-utils \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* \
 && qemu-system-aarch64 --version | head -1 > /etc/psl-sim-qemu-version
