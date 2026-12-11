cd /qemu-build/src/qemu-*/
grep -n "ld.*_le_p\b\|ldn_le_p\|stn_le_p\|static inline.*lduw_le_p\|static inline.*ldl_le_p\|static inline.*stq_le_p" include/qemu/bswap.h | head -12
grep -rn "ldn_le_p\|stn_le_p" include/ | head -5
grep -n "buffer_is_zero(" include/qemu/*.h | head -3
sed -n 2480,2492p include/system/memory.h
sed -n 2720,2730p include/system/memory.h
grep -n "include \"qemu/atomic.h\"\|include \"qemu/bswap.h\"\|qemu/osdep" include/qemu/osdep.h include/system/memory.h include/qemu/timer.h | head
grep -n "^static inline QEMUTimer \*timer_new_ns\|^void timer_mod(\|^void timer_del(\|^void timer_free\|^int64_t qemu_clock_get_ns\|^static inline void timer_free\|timer_mod_anticipate\|^bool timer_pending\|^int64_t timer_expire_time_ns" include/qemu/timer.h | head
grep -n "NANOSECONDS_PER_SECOND\|define SCALE_MS" include/qemu/timer.h | head -3
