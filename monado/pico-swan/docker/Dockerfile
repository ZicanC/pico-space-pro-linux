# monado-pico 构建环境（arm64 Debian）
FROM debian:bookworm
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential cmake ninja-build pkg-config git python3 ca-certificates \
    libeigen3-dev libvulkan-dev glslang-tools clang libgl-dev libegl-dev libglx-dev libopengl-dev \
    libx11-dev libxxf86vm-dev libxrandr-dev libxcb-randr0-dev libx11-xcb-dev \
    libwayland-dev wayland-protocols libbsd-dev libusb-1.0-0-dev libudev-dev \
    libhidapi-dev libcjson-dev libdbus-1-dev libsystemd-dev \
    mesa-vulkan-drivers vulkan-tools xvfb procps \
 && rm -rf /var/lib/apt/lists/*
