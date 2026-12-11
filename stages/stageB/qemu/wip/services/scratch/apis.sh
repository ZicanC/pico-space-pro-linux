cd /qemu-build/src/qemu-*/
grep -n "ldn_le_p\|stn_le_p" include/qemu/bswap.h | head -5
grep -n "buffer_is_zero" include/qemu/cutils.h | head -3
grep -n "^void memory_region_init_io" -A5 include/system/memory.h
grep -n "^bool memory_region_init_ram(" -A4 include/system/memory.h
grep -n "memory_region_get_ram_ptr" include/system/memory.h | head -3
grep -n "MemTxResult address_space_read(\|MemTxResult address_space_write(" include/system/memory.h
grep -n "void address_space_init\|void address_space_destroy" include/system/memory.h
grep -n "define smp_wmb\|define qatomic_set" include/qemu/atomic.h | head -4
grep -n "int qemu_strtou64\|int qemu_strtoui" include/qemu/cutils.h | head -3
grep -n "ROUND_UP\b" include/qemu/osdep.h | head -2
grep -n "include" include/qemu/osdep.h | head -40
