// hybris-load：在 glibc 进程里用 libhybris 加载一个 Android 库，可选地解析符号。
//   hybris-load <库路径或名字> [符号…]
// 输出一行：LOAD-OK / LOAD-FAIL: <链接器的错误信息>；每个符号一行 SYM-OK / SYM-MISSING。
// 退出码：0 加载成功，2 加载失败。崩溃由调用方按信号判断。
#include <stdio.h>
#include <string.h>
#include <dlfcn.h>
#include <hybris/common/dlfcn.h>

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s lib [sym...]\n", argv[0]); return 64; }
    void *h = hybris_dlopen(argv[1], RTLD_NOW);
    if (!h) {
        const char *e = hybris_dlerror();
        printf("LOAD-FAIL: %s\n", e ? e : "(null)");
        return 2;
    }
    printf("LOAD-OK %s\n", argv[1]);
    for (int i = 2; i < argc; i++)
        printf("%s %s\n", hybris_dlsym(h, argv[i]) ? "SYM-OK" : "SYM-MISSING", argv[i]);
    fflush(stdout);
    return 0;
}
