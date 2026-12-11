# @PSL_NAME@ (PSL template systemd-service): heartbeat daemon + systemd unit, C11.
#
# psl build (devtools/psl/project.py) configures it in the SDK container with
# CMAKE_INSTALL_PREFIX=/work/build-psl/install and CMAKE_INSTALL_LIBDIR=lib, installs through
# DESTDIR=build-psl/install.stage and swaps the result in as build-psl/install: bin/@PSL_NAME@ only,
# for psl run. The PKGBUILD builds the same file with CMAKE_INSTALL_PREFIX=/usr:
# /usr/bin/@PSL_NAME@ and /usr/lib/systemd/system/@PSL_NAME@.service.
cmake_minimum_required(VERSION 3.22)
project(@PSL_NAME@ VERSION 0.1.0 DESCRIPTION "Heartbeat daemon" LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

include(GNUInstallDirs)

add_executable(@PSL_NAME@ main.c)
target_compile_options(@PSL_NAME@ PRIVATE
  -Wall -Wextra -Wpedantic -Wshadow -Wformat=2 -Wstrict-prototypes -Wmissing-prototypes)
target_compile_definitions(@PSL_NAME@ PRIVATE
  APP_NAME="${PROJECT_NAME}" APP_VERSION="${PROJECT_VERSION}")
install(TARGETS @PSL_NAME@ RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})

# The unit's ExecStart points at the installed binary (configure_file fills in the bin directory).
configure_file(@PSL_NAME@.service.in @PSL_NAME@.service @ONLY)
# Only system installs (the package, prefix /usr) ship the unit: psl build's tree lives under
# build-psl/install and is started with psl run, where a unit with that prefix would be useless.
# The unit goes to <prefix>/lib/systemd/system, where systemd looks for system units
# (/usr/lib/systemd/system, /usr/local/lib/systemd/system), and deliberately not to
# ${CMAKE_INSTALL_LIBDIR}/systemd/system: that is lib64 or lib/<multiarch> on other layouts.
if(CMAKE_INSTALL_PREFIX MATCHES "^/usr(/local)?/?$")
  install(FILES ${CMAKE_CURRENT_BINARY_DIR}/@PSL_NAME@.service
          DESTINATION lib/systemd/system)
endif()
