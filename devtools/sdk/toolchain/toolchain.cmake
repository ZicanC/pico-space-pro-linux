# PSL SDK 的 CMake 工具链文件（SDK 镜像里在 /opt/psl-sdk/toolchain.cmake）。
#
# 两种模式：
#
# 1. 原生（默认）—— 在 SDK 容器里用（psl build、psl sdk run/shell）：
#      cmake -S . -B build -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake
#    SDK 容器本身就是 aarch64 的 PSL 系统（锁定 rootfs + 锁定的开发包），编译器是 /usr/bin/gcc、g++，
#    头文件和库就在 /usr，与目标逐包一致，所以不需要 sysroot。Apple Silicon / arm64 Linux 上原生运行，
#    x86_64 宿主上由 Docker 的 qemu-user 透明运行。
#    这里刻意不设置 CMAKE_SYSTEM_NAME：设置了 CMake 就会把原生构建当成交叉编译（CMAKE_CROSSCOMPILING=TRUE，
#    try_run 不能跑等）。环境变量 CC/CXX 或 -DCMAKE_C_COMPILER 仍然优先。
#
# 2. 交叉 —— 设置环境变量 PSL_SYSROOT=<sysroot 目录>（或 -DPSL_SYSROOT=<目录>）后切换：
#      PSL_SYSROOT=$HOME/psl-sysroot cmake -S . -B build -G Ninja -DCMAKE_TOOLCHAIN_FILE=.../toolchain.cmake
#    - 编译器：clang --target=aarch64-unknown-linux-gnu --sysroot=$PSL_SYSROOT（PSL_CLANG / PSL_CLANGXX 可指定，
#      例如 macOS 上 brew 的 /opt/homebrew/opt/llvm/bin/clang；Apple 自带的 clang 没有 ld.lld）
#    - 链接器：-fuse-ld=lld（PSL_LD 可改），GCC 的 crt/libgcc/libstdc++ 由 clang 在 sysroot 的
#      usr/lib/gcc/aarch64-unknown-linux-gnu/<版本>/ 自动找到（Arch 的 GCC 三元组与 --target 相同）
#    - find_library/find_path/find_package 只在 sysroot 里找，find_program 只在宿主上找
#    - pkg-config：PKG_CONFIG_SYSROOT_DIR=$PSL_SYSROOT，PKG_CONFIG_LIBDIR=$PSL_SYSROOT/usr/{lib,share}/pkgconfig
#    sysroot 就是 SDK 镜像的根（psl sdk sysroot --out DIR 是后续命令，尚未实现；目前可以
#    `docker create psl-sdk:latest` + `docker export` 解出 usr/ 和 lib 软链接）。
#    macOS：sysroot 必须解到**区分大小写**的卷上（例如用磁盘工具建一个 “APFS（区分大小写）” 的卷或磁盘映像）。
#    默认的 APFS 不区分大小写，linux-api-headers 里只差大小写的头文件（netfilter 的 xt_CONNMARK.h/xt_connmark.h、
#    xt_DSCP.h/xt_dscp.h、ipt_TTL.h/ipt_ttl.h 等）会互相覆盖，解出来的 sysroot 悄悄就是坏的。
#    将来的 psl sdk sysroot 要检测目标目录是否区分大小写，不区分就拒绝。PSL_SYSROOT 路径里也不要有空格（env.sh 会拒绝）。
#    状态：交叉模式只在 SDK 容器里用 clang + 指向 SDK 自身的 sysroot 测过（见 devtools/logs/sdk-cross.log），
#    没有在 macOS 宿主上测过。
#
# 项目里可以用 PSL_SDK（总是 TRUE）和 PSL_SDK_MODE（native / cross）判断。

set(PSL_SDK TRUE)

# PSL_SYSROOT：命令行 -D 优先，其次环境变量。try_compile 子项目也要拿到它，所以登记到平台变量里。
if(NOT PSL_SYSROOT AND DEFINED ENV{PSL_SYSROOT} AND NOT "$ENV{PSL_SYSROOT}" STREQUAL "")
  set(PSL_SYSROOT "$ENV{PSL_SYSROOT}")
endif()
if(NOT "PSL_SYSROOT" IN_LIST CMAKE_TRY_COMPILE_PLATFORM_VARIABLES)
  list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES PSL_SYSROOT)
endif()

if(PSL_SYSROOT)
  # ------------------------------------------------------------ 交叉模式
  set(PSL_SDK_MODE cross)
  if(NOT IS_DIRECTORY "${PSL_SYSROOT}/usr/include")
    message(FATAL_ERROR "PSL_SYSROOT=${PSL_SYSROOT} 不像 PSL sysroot（没有 usr/include）")
  endif()
  set(PSL_TRIPLE aarch64-unknown-linux-gnu)
  set(CMAKE_SYSTEM_NAME Linux)
  set(CMAKE_SYSTEM_PROCESSOR aarch64)
  set(CMAKE_SYSROOT "${PSL_SYSROOT}")

  if(DEFINED ENV{PSL_CLANG} AND NOT "$ENV{PSL_CLANG}" STREQUAL "")
    set(_psl_cc "$ENV{PSL_CLANG}")
  else()
    set(_psl_cc clang)
  endif()
  if(DEFINED ENV{PSL_CLANGXX} AND NOT "$ENV{PSL_CLANGXX}" STREQUAL "")
    set(_psl_cxx "$ENV{PSL_CLANGXX}")
  else()
    set(_psl_cxx clang++)
  endif()
  if(DEFINED ENV{PSL_LD} AND NOT "$ENV{PSL_LD}" STREQUAL "")
    set(_psl_ld "$ENV{PSL_LD}")
  else()
    set(_psl_ld lld)
  endif()

  set(CMAKE_C_COMPILER "${_psl_cc}")
  set(CMAKE_CXX_COMPILER "${_psl_cxx}")
  set(CMAKE_ASM_COMPILER "${_psl_cc}")
  set(CMAKE_C_COMPILER_TARGET ${PSL_TRIPLE})
  set(CMAKE_CXX_COMPILER_TARGET ${PSL_TRIPLE})
  set(CMAKE_ASM_COMPILER_TARGET ${PSL_TRIPLE})
  foreach(_kind EXE SHARED MODULE)
    set(CMAKE_${_kind}_LINKER_FLAGS_INIT "-fuse-ld=${_psl_ld}")
  endforeach()

  set(CMAKE_FIND_ROOT_PATH "${PSL_SYSROOT}")
  set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
  set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
  set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
  set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)

  # pkg-config（FindPkgConfig 在配置阶段调用，环境变量在这里设置即可）
  set(ENV{PKG_CONFIG_SYSROOT_DIR} "${PSL_SYSROOT}")
  set(ENV{PKG_CONFIG_LIBDIR} "${PSL_SYSROOT}/usr/lib/pkgconfig:${PSL_SYSROOT}/usr/share/pkgconfig")
  unset(ENV{PKG_CONFIG_PATH})
else()
  # ------------------------------------------------------------ 原生模式（SDK 容器里）
  set(PSL_SDK_MODE native)
  if(NOT CMAKE_C_COMPILER AND NOT DEFINED ENV{CC} AND EXISTS /usr/bin/gcc)
    set(CMAKE_C_COMPILER /usr/bin/gcc)
  endif()
  if(NOT CMAKE_CXX_COMPILER AND NOT DEFINED ENV{CXX} AND EXISTS /usr/bin/g++)
    set(CMAKE_CXX_COMPILER /usr/bin/g++)
  endif()
endif()
