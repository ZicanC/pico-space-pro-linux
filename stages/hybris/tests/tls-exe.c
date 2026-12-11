// tls-exe：可执行文件自己带 TLS 变量时的两种情况。
//   不链接 psl-tlspad.o：兼容垫片应当报告填充区不在 tp+16（退出码 97，STRICT 模式）；
//   把 psl-tlspad.o 放在第一个链接：应当通过，并且 bionic 代码能正常调用。
#include <dlfcn.h>
#include <stdio.h>
#include <hybris/common/dlfcn.h>
__thread long my_tls_counter = 42;
int main(void) {
    my_tls_counter++;
    void *h = hybris_dlopen("libz.so", RTLD_NOW);
    if (!h) { printf("TLSEXE dlopen 失败\n"); return 1; }
    unsigned long (*crc)(unsigned long, const unsigned char *, unsigned) = hybris_dlsym(h, "crc32");
    unsigned long c = crc(0, (const unsigned char *)"123456789", 9);
    printf("TLSEXE crc32=%08lx tls=%ld\n", c, my_tls_counter);
    return !(c == 0xCBF43926UL && my_tls_counter == 43);
}
