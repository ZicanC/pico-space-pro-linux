// psl-tlspad：bionic TLS 槽 2..17（tp+16 起）的填充区。
// 可执行文件自己带 TLS 段时，把本文件编出的 psl-tlspad.o 作为**第一个**目标文件链接进去，
// 这样它的 .tdata 排在可执行文件 TLS 块的最前面，正好落在 tp+16。
// 并加 -Wl,--export-dynamic-symbol=psl_bionic_tls_pad 把符号导出：libpsl-bionic-compat.so 里有
// 同名定义，导出后库里的引用会绑定到可执行文件这一份。
#include <stdint.h>
__attribute__((tls_model("initial-exec"), visibility("default")))
__thread uintptr_t psl_bionic_tls_pad[16] = {
    [3] = 0x5073a1c0de00f00dULL,   // 槽 5：STACK_GUARD（所有线程相同的固定值，低字节为 0）
};
