cd /qemu-build/src/qemu-*/
grep -n "^static void object_finalize" -A14 qom/object.c
grep -n "libm\b\|'m'" meson.build | head
grep -rln "sin(\|cos(" hw/misc/*.c hw/display/*.c 2>/dev/null | head -3
grep -n "define container_of\|define DIV_ROUND_UP\|define ROUND_UP" include/qemu/osdep.h include/qemu/compiler.h | head
grep -n "cpu_to_le32\b" include/qemu/bswap.h | head -2
