# openxr-hello (PSL template openxr-app): headless OpenXR client, C11.
#
# psl build runs this in the SDK container (project mounted at /work; devtools/psl/project.py):
#   cmake -S . -B build-psl/debug -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake \
#         -DCMAKE_BUILD_TYPE=Debug -DCMAKE_C_FLAGS_DEBUG='-g -O0' \
#         -DCMAKE_INSTALL_PREFIX=/work/build-psl/install -DCMAKE_INSTALL_LIBDIR=lib \
#         -DCMAKE_INSTALL_RPATH='$ORIGIN/../lib'
#   cmake --build build-psl/debug
#   DESTDIR=/work/build-psl/install.stage cmake --install build-psl/debug
# The staged prefix becomes build-psl/install.new, which replaces build-psl/install only when the
# psl.json run file (bin/openxr-hello) is in it. psl build --release: RelWithDebInfo in
# build-psl/relwithdebinfo. The PKGBUILD builds the same file with CMAKE_INSTALL_PREFIX=/usr.
cmake_minimum_required(VERSION 3.22)
project(openxr-hello VERSION 0.1.0 DESCRIPTION "Headless OpenXR client" LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

include(GNUInstallDirs)

# OpenXR loader via pkg-config (openxr.pc from the openxr package; on the target psl-devkit pulls it in).
find_package(PkgConfig REQUIRED)
pkg_check_modules(OPENXR REQUIRED IMPORTED_TARGET openxr)

add_executable(openxr-hello main.c)
target_compile_options(openxr-hello PRIVATE
  -Wall -Wextra -Wpedantic -Wshadow -Wformat=2 -Wstrict-prototypes -Wmissing-prototypes)
target_compile_definitions(openxr-hello PRIVATE
  APP_NAME="${PROJECT_NAME}" APP_VERSION="${PROJECT_VERSION}")
target_link_libraries(openxr-hello PRIVATE PkgConfig::OPENXR m)

install(TARGETS openxr-hello RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
