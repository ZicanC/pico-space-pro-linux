cd /qemu-build/src/qemu-*/
sed -n 380,420p include/qemu/bswap.h
grep -n "ldn_le_p\|stn_le_p\|ldn_he_p" include/qemu/bswap.h | head
