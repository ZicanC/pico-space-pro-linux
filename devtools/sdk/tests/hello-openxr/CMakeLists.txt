# SDK 自测：用 /opt/psl-sdk/toolchain.cmake 编一个链接 libopenxr_loader 的 C 程序。
#   cmake -S . -B build -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake && cmake --build build
# 同时走两条查找路径：find_package(OpenXR)（CMake 配置文件）和 pkg-config（openxr.pc），交叉模式下都应落在 sysroot 里。
cmake_minimum_required(VERSION 3.22)
project(psl_sdk_hello_openxr C)

find_package(OpenXR REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(XRPC REQUIRED openxr)

add_executable(hello-openxr hello.c)
target_link_libraries(hello-openxr PRIVATE OpenXR::openxr_loader)

get_target_property(_xr_inc OpenXR::headers INTERFACE_INCLUDE_DIRECTORIES)
message(STATUS "PSL: PSL_SDK=${PSL_SDK} PSL_SDK_MODE=${PSL_SDK_MODE} CMAKE_CROSSCOMPILING=${CMAKE_CROSSCOMPILING}")
message(STATUS "PSL: C compiler=${CMAKE_C_COMPILER} (${CMAKE_C_COMPILER_ID} ${CMAKE_C_COMPILER_VERSION}) target=${CMAKE_C_COMPILER_TARGET} sysroot=${CMAKE_SYSROOT}")
message(STATUS "PSL: OpenXR_DIR=${OpenXR_DIR} headers=${_xr_inc}")
message(STATUS "PSL: pkg-config openxr ${XRPC_VERSION}: cflags=${XRPC_CFLAGS} ldflags=${XRPC_LDFLAGS}")
install(TARGETS hello-openxr)
