# SPDX-License-Identifier: MIT
#
# driver-native builds (run inside psl-stageb-base:1; userspace/build.sh calls this).
#
#   make -C difftest/native OUT=<bindir> PICO=<built pico-copro tree> static dl
#   make -C difftest/native OUT=<dir> BIONIC_RT=<dir with bionic libc.so libdl.so> bionic
#
# static : driver-native-static, pico-copro (libpicocopro.a) linked in, glibc static
# dl     : driver-native-dl, resolves LiteRPC/LiteQueue with dlopen like difftest/driver.c
#          (glibc, dynamic; run: driver-native-dl /payload/lib/libpicocopro.so /payload/lib/libpicocopro.so)
# bionic : driver-native-bionic, same source for the vendor literpc.so / lite_queue.so
#          (flags as pico-copro/difftest/run.sh; BIONIC_RT = the runtime APEX bionic dir,
#          used only at build time, output must stay below S/out). Used by the bionic agent.
# The source uses no system headers (native-mini.h + the unchanged difftest mini.h).

HERE   := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
OUT    ?= $(HERE)out
PICO   ?=
MINI   ?= $(abspath $(HERE)../../userspace/pico-copro/difftest)
CC     := gcc
CLANG  ?= clang-19
BASE   := -O2 -g -Wall -Wextra -Wno-unused-variable -nostdinc -ffreestanding -fno-stack-protector -I$(HERE) -I$(MINI)
SRC    := $(HERE)driver-native.c $(HERE)native-mini.h

static: $(OUT)/driver-native-static
dl: $(OUT)/driver-native-dl
bionic: $(OUT)/driver-native-bionic

$(OUT)/driver-native-static: $(SRC)
	@test -n "$(PICO)" || { echo "PICO=<pico-copro build dir with libpicocopro.a> required"; exit 2; }
	@mkdir -p $(OUT)
	$(CC) $(BASE) -DTARGET_GLIBC -DDRIVER_STATIC -static -o $@ $(HERE)driver-native.c $(PICO)/libpicocopro.a -lpthread

$(OUT)/driver-native-dl: $(SRC)
	@mkdir -p $(OUT)
	$(CC) $(BASE) -DTARGET_GLIBC -fPIC -o $@ $(HERE)driver-native.c -ldl

# as pico-copro/difftest/run.sh (BCFLAGS + crt_bionic.c), PIE for linker64
$(OUT)/driver-native-bionic: $(SRC)
	@test -n "$(BIONIC_RT)" || { echo "BIONIC_RT=<dir with bionic libc.so libdl.so> required"; exit 2; }
	@mkdir -p $(OUT)
	$(CLANG) --target=aarch64-linux-android30 -DTARGET_BIONIC -O2 -nostdinc -ffreestanding -fno-stack-protector \
	  -fPIC -fuse-ld=lld-19 -nostdlib -I$(HERE) -I$(MINI) -pie -fPIE -Wl,--dynamic-linker=/system/bin/linker64 -Wl,-z,now \
	  -o $@ $(HERE)driver-native.c $(MINI)/crt_bionic.c $(BIONIC_RT)/libc.so $(BIONIC_RT)/libdl.so

# compile-only check of the bionic variant (no bionic libraries needed)
bionic-syntax:
	$(CLANG) --target=aarch64-linux-android30 -DTARGET_BIONIC -O2 -nostdinc -ffreestanding -fno-stack-protector \
	  -Wall -Wextra -Wno-unused-variable -I$(HERE) -I$(MINI) -fsyntax-only $(HERE)driver-native.c

.PHONY: static dl bionic bionic-syntax
