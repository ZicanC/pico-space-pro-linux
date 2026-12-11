# @PSL_NAME@ (PSL local template copro-client): minimal pico-copro client, C11.
# LOCAL ONLY: pico-copro is reverse-engineering-derived research code.
#
# Needs the local package pico-copro (psl.json sdk_deps: psl build installs it from psl-local into
# the SDK container first; when psl-local has no pico-copro yet, psl build stops before starting the
# container and says `psl pkg build local/pkgs/pico-copro`). It provides pico_copro.h and
# libpicocopro (static and/or shared); the static library is preferred so the deployed binary does
# not need libpicocopro.so on the target. psl build installs the result like the openxr-app template
# (prefix /work/build-psl/install, staged through DESTDIR, swapped in as build-psl/install).
cmake_minimum_required(VERSION 3.22)
project(@PSL_NAME@ VERSION 0.1.0 DESCRIPTION "Minimal pico-copro client" LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

include(GNUInstallDirs)
find_package(Threads REQUIRED)

find_path(PICO_COPRO_INCLUDE_DIR pico_copro.h PATH_SUFFIXES pico-copro picocopro)
find_library(PICO_COPRO_LIBRARY NAMES libpicocopro.a picocopro)
if(NOT PICO_COPRO_INCLUDE_DIR OR NOT PICO_COPRO_LIBRARY)
  message(FATAL_ERROR
    "pico-copro not found (pico_copro.h / libpicocopro). It is a local-only package: build it with "
    "`psl pkg build local/pkgs/pico-copro`; psl build then installs it into the SDK container "
    "because psl.json lists it in sdk_deps. Without psl, point CMAKE_PREFIX_PATH at an install of it.")
endif()
message(STATUS "pico-copro: ${PICO_COPRO_INCLUDE_DIR}/pico_copro.h, ${PICO_COPRO_LIBRARY}")
add_library(pico_copro UNKNOWN IMPORTED)
set_target_properties(pico_copro PROPERTIES
  IMPORTED_LOCATION "${PICO_COPRO_LIBRARY}"
  INTERFACE_INCLUDE_DIRECTORIES "${PICO_COPRO_INCLUDE_DIR}"
  INTERFACE_LINK_LIBRARIES Threads::Threads)

add_executable(@PSL_NAME@ main.c)
target_compile_options(@PSL_NAME@ PRIVATE
  -Wall -Wextra -Wpedantic -Wshadow -Wformat=2 -Wstrict-prototypes -Wmissing-prototypes)
target_compile_definitions(@PSL_NAME@ PRIVATE
  APP_NAME="${PROJECT_NAME}" APP_VERSION="${PROJECT_VERSION}")
target_link_libraries(@PSL_NAME@ PRIVATE pico_copro)

install(TARGETS @PSL_NAME@ RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
