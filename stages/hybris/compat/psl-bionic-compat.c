// libpsl-bionic-compat：让 libhybris 能配合"没有打过 hybris 补丁的原厂 bionic"使用。
//
// 背景（README §3）：Halium / Sailfish 都重新编译 /system，在 bionic 里把 TLS 槽访问改成
// 调用 libhybris 的 __get_tls_hooks()。PSL 用的是原厂 /system，bionic 没改，所以：
//   1. bionic libc.so 里有些函数直接读写 tpidr_el0[-1]（bionic_tls）和 [1]（pthread_internal_t），
//      在 glibc 线程上这两个位置不是 bionic 的数据 → 崩溃。libhybris 已经把大部分 libc 函数
//      换成 glibc 实现，这里用 hybris_set_hook_callback() 把剩下的那些也换掉。
//   2. Android 16 arm64 的栈保护金丝雀放在 TLS 槽 5（tp+40），GL 的分发表在槽 3/4（tp+24/32）。
//      glibc 的静态 TLS 从 tp+16 开始，所以要让这一段落在一块没人用的填充区里：
//      本库定义一个 initial-exec 的 TLS 数组；只有当它排在静态 TLS 最前面时才有效
//      （可执行文件自己没有 TLS 段且本库是第一个带 TLS 的模块，或者把 psl-tlspad.o
//      作为第一个目标文件链接进可执行文件）。构造函数会检查并报告。
//
// 用法：LD_PRELOAD=libpsl-bionic-compat.so <程序>，或者用 hybris-run 包装脚本。
// 环境变量：PSL_BIONIC_COMPAT_DEBUG=1 打印每次符号替换；PSL_BIONIC_COMPAT_STRICT=1 时
// 填充区位置不对就直接退出（默认只警告）。
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <locale.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <hybris/common/hooks.h>

// ---- TLS 填充区 ---------------------------------------------------------------------------
// 槽 2..17（tp+16 .. tp+143）。槽 5 的初值是所有线程共用的固定金丝雀（.tdata 映像）。
// 定义在 psl-tlspad.c（两处共用同一份定义）
#include "psl-tlspad.c"

static int debug;

static inline uintptr_t thread_pointer(void) {
    uintptr_t tp;
    __asm__("mrs %0, tpidr_el0" : "=r"(tp));
    return tp;
}

int psl_bionic_compat_pad_ok(void) {
    return (uintptr_t)&psl_bionic_tls_pad[0] == thread_pointer() + 16;
}

// ---- 额外的 libc 钩子 ---------------------------------------------------------------------
// 签名在 bionic 和 glibc（aarch64 LP64）下相同、可以直接转给 glibc 的函数。
static const char *const direct_names[] = {
    "__ctype_get_mb_cur_max",
    "__open_2", "__openat_2", "open64", "openat", "openat64",
    "dup", "dup2", "dup3", "pipe", "pipe2", "socket", "socketpair", "accept4",
    "eventfd", "epoll_create", "epoll_create1", "fcntl", "pidfd_open", "pidfd_getfd",
    "exit", "vfork",
    "setpwent", "endpwent", "getpwent", "setgrent", "endgrent", "getgrent", "getlogin_r",
    "pthread_getaffinity_np", "pthread_setaffinity_np", "pthread_getcpuclockid", "pthread_sigqueue",
    "__cxa_thread_atexit_impl",
    NULL,
};

// bionic 的 locale_t 不是 glibc 的：忽略 locale 参数
static char *compat_strerror_l(int e, void *loc) { (void)loc; return strerror(e); }
// fdtrack / fdsan 的开关：在 glibc 进程里没有意义
static int compat_fdtrack_get_enabled(void) { return 0; }
static int compat_fdtrack_set_enabled(int v) { (void)v; return 0; }
// 线程退出回调：bionic 在 pthread_exit 里调用；glibc 线程不会走到，直接忽略
static void compat_cxa_thread_finalize(void) {}

static const struct { const char *name; void *fn; } wrapped[] = {
    {"strerror_l", compat_strerror_l},
    {"android_fdtrack_get_enabled", compat_fdtrack_get_enabled},
    {"android_fdtrack_set_enabled", compat_fdtrack_set_enabled},
    {"__cxa_thread_finalize", compat_cxa_thread_finalize},
    {NULL, NULL},
};

static void *compat_hook(const char *sym, const char *requester) {
    for (int i = 0; wrapped[i].name; i++)
        if (strcmp(sym, wrapped[i].name) == 0) {
            if (debug) fprintf(stderr, "psl-bionic-compat: %s -> wrapper (%s)\n", sym, requester);
            return wrapped[i].fn;
        }
    for (int i = 0; direct_names[i]; i++)
        if (strcmp(sym, direct_names[i]) == 0) {
            void *p = dlsym(RTLD_NEXT, sym);
            if (!p) p = dlsym(RTLD_DEFAULT, sym);
            if (debug) fprintf(stderr, "psl-bionic-compat: %s -> glibc %p (%s)\n", sym, p, requester);
            return p;
        }
    return NULL;
}

__attribute__((constructor)) static void psl_bionic_compat_init(void) {
    debug = getenv("PSL_BIONIC_COMPAT_DEBUG") != NULL;
    hybris_set_hook_callback(compat_hook);
    if (!psl_bionic_compat_pad_ok()) {
        fprintf(stderr,
                "psl-bionic-compat: 警告：TLS 填充区不在 tp+16（实际偏移 %ld）。"
                "本进程的可执行文件或更早加载的库自带 TLS，bionic 的槽 2–7 会和它重叠；"
                "请把 psl-tlspad.o 作为第一个目标文件链接进可执行文件，并加 "
                "-Wl,--export-dynamic-symbol=psl_bionic_tls_pad。\n",
                (long)((uintptr_t)&psl_bionic_tls_pad[0] - thread_pointer()));
        if (getenv("PSL_BIONIC_COMPAT_STRICT")) _exit(97);
    } else if (debug) {
        fprintf(stderr, "psl-bionic-compat: TLS 填充区位于 tp+16，槽 2–17 已保留\n");
    }
}
