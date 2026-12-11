// hybris-func：从 glibc 进程经 libhybris 调用原厂 Android 库里不依赖硬件的函数。
// 每个子测试在 fork 出来的子进程里跑，崩溃不会影响其他项。输出：
//   RESULT <名字> PASS|FAIL|CRASH <说明>
// 退出码 = 失败（FAIL/CRASH）的项数。带 EXPECT-HW 标记的项需要真机硬件，
// 在模拟环境里只要求"不崩溃并返回错误"。
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include <hybris/common/dlfcn.h>

#define CHECK(cond, ...) do { if (!(cond)) { printf(__VA_ARGS__); return 1; } } while (0)

static void *must_open(const char *lib) {
    void *h = hybris_dlopen(lib, RTLD_NOW);
    if (!h) printf("dlopen %s: %s; ", lib, hybris_dlerror());
    return h;
}

static int t_libc_bionic(void) {
    void *h = must_open("libc.so"); if (!h) return 1;
    // 没被 libhybris 换掉、留在 bionic 里的纯计算函数
    size_t (*strlcpy_)(char *, const char *, size_t) = hybris_dlsym(h, "strlcpy");
    int (*b64)(const unsigned char *, size_t, char *, size_t) = hybris_dlsym(h, "__b64_ntop");
    CHECK(strlcpy_ && b64, "缺符号");
    char buf[32];
    CHECK(b64((const unsigned char *)"PSL", 3, buf, sizeof buf) == 4 && !strcmp(buf, "UFNM"), "b64=%s", buf);
    printf("bionic __b64_ntop(\"PSL\")=%s", buf);
    return 0;
}

static int t_zlib(void) {
    void *h = must_open("libz.so"); if (!h) return 1;
    unsigned long (*crc32_)(unsigned long, const unsigned char *, unsigned) = hybris_dlsym(h, "crc32");
    const char *(*ver)(void) = hybris_dlsym(h, "zlibVersion");
    CHECK(crc32_ && ver, "缺符号");
    unsigned long c = crc32_(0, (const unsigned char *)"123456789", 9);
    CHECK(c == 0xCBF43926UL, "crc32=%08lx", c);
    printf("zlib %s crc32 正确", ver());
    return 0;
}

static const unsigned char sha_abc[32] = {
    0xba,0x78,0x16,0xbf,0x8f,0x01,0xcf,0xea,0x41,0x41,0x40,0xde,0x5d,0xae,0x22,0x23,
    0xb0,0x03,0x61,0xa3,0x96,0x17,0x7a,0x9c,0xb4,0x10,0xff,0x61,0xf2,0x00,0x15,0xad};
static unsigned char *(*sha256_)(const unsigned char *, size_t, unsigned char *);

static int t_crypto(void) {
    void *h = must_open("libcrypto.so"); if (!h) return 1;
    sha256_ = hybris_dlsym(h, "SHA256");
    CHECK(sha256_, "缺符号 SHA256");
    unsigned char out[32];
    sha256_((const unsigned char *)"abc", 3, out);
    CHECK(!memcmp(out, sha_abc, 32), "SHA256 结果不对");
    printf("BoringSSL SHA256(\"abc\") 正确");
    return 0;
}

static unsigned long (*crc32_fn)(unsigned long, const unsigned char *, unsigned);

static void *thr(void *arg) {
    for (int i = 0; i < 20000; i++)
        if (crc32_fn(0, (const unsigned char *)"123456789", 9) != 0xCBF43926UL) return (void *)1;
    return arg;
}

// 在 glibc 建的线程里调 bionic 代码：栈保护槽（TLS 槽 5）在每个线程上都要有效
static int t_threads(void) {
    void *h = must_open("libz.so"); if (!h) return 1;
    crc32_fn = hybris_dlsym(h, "crc32");
    CHECK(crc32_fn, "缺符号");
    pthread_t t[8];
    for (int i = 0; i < 8; i++) CHECK(!pthread_create(&t[i], NULL, thr, NULL), "pthread_create");
    for (int i = 0; i < 8; i++) { void *r; pthread_join(t[i], &r); CHECK(r == NULL, "线程 %d 结果不对", i); }
    printf("8 个 glibc 线程各 20000 次 crc32 正确");
    return 0;
}

static int t_cxx(void) {
    // libutils 依赖 libc++：加载时会跑 C++ 静态构造和 locale 初始化
    void *h = must_open("libutils.so"); if (!h) return 1;
    void *(*ctor)(void *, const char *) = hybris_dlsym(h, "_ZN7android7String8C1EPKc");
    void (*dtor)(void *) = hybris_dlsym(h, "_ZN7android7String8D1Ev");
    size_t (*len)(const void *) = hybris_dlsym(h, "_ZNK7android7String86lengthEv");
    CHECK(ctor && dtor, "缺符号 String8");
    void *obj[4] = {0};
    ctor(obj, "pico space linux");
    const char *s = *(const char **)obj;
    CHECK(s && !strcmp(s, "pico space linux"), "String8 内容不对");
    if (len) CHECK(len(obj) == 16, "length 不对");
    dtor(obj);
    printf("libutils android::String8 构造/析构正确");
    return 0;
}

static int t_log(void) {
    void *h = must_open("liblog.so"); if (!h) return 1;
    int (*w)(int, const char *, const char *) = hybris_dlsym(h, "__android_log_write");
    CHECK(w, "缺符号");
    int r = w(4, "psl-hybris", "hello from glibc");
    printf("__android_log_write 返回 %d（没有 logd 时为负或 1）", r);
    return 0;
}

static int t_props(void) {
    void *h = must_open("libcutils.so"); if (!h) return 1;
    int (*get)(const char *, char *, const char *) = hybris_dlsym(h, "property_get");
    CHECK(get, "缺符号");
    char v[128] = "";
    int n = get("ro.build.version.sdk", v, "unset");
    printf("property_get(ro.build.version.sdk)=%s (%d)%s", v, n,
           strcmp(v, "unset") ? "" : "：属性区不可用，容器起来后应为 36");
    return 0;
}

static int t_bddisplay(void) {
    void *h = must_open("/vendor/lib64/libbddisplay.so"); if (!h) return 1;
    int (*chk)(unsigned, unsigned) = hybris_dlsym(h, "bddisplay_check_power_state");
    CHECK(chk, "缺符号");
    errno = 0;
    int r = chk(0, 0);
    printf("bddisplay_check_power_state(0,0)=%d errno=%d（没有 /dev/bd_display0 时应失败）", r, errno);
    return 0;
}

static int t_literpc(void) {
    void *h = must_open("/vendor/lib64/literpc.so"); if (!h) return 1;
    void *h2 = must_open("/vendor/lib64/lite_queue.so"); if (!h2) return 1;
    printf("literpc.so、lite_queue.so 加载并完成初始化");
    return 0;
}

static int t_egl(void) {
    void *h = must_open("libEGL.so"); if (!h) return 1;
    void *(*getdpy)(void *) = hybris_dlsym(h, "eglGetDisplay");
    unsigned (*init)(void *, int *, int *) = hybris_dlsym(h, "eglInitialize");
    int (*err)(void) = hybris_dlsym(h, "eglGetError");
    CHECK(getdpy && init && err, "缺符号");
    void *d = getdpy(NULL);
    int maj = 0, min = 0;
    unsigned ok = d ? init(d, &maj, &min) : 0;
    printf("eglGetDisplay=%p eglInitialize=%u (%d.%d) eglGetError=0x%x", d, ok, maj, min, err());
    return 0;
}

static int t_vulkan(void) {
    void *h = must_open("libvulkan.so"); if (!h) return 1;
    int (*ver)(uint32_t *) = hybris_dlsym(h, "vkEnumerateInstanceVersion");
    int (*ext)(const char *, uint32_t *, void *) = hybris_dlsym(h, "vkEnumerateInstanceExtensionProperties");
    CHECK(ver && ext, "缺符号");
    uint32_t v = 0, n = 0;
    int r1 = ver(&v);
    int r2 = ext(NULL, &n, NULL);
    printf("vkEnumerateInstanceVersion=%d (%u.%u.%u) 扩展数=%u (r=%d)", r1, v >> 22, (v >> 12) & 0x3ff, v & 0xfff, n, r2);
    return 0;
}

static const struct { const char *name; int (*fn)(void); int hw; } tests[] = {
    {"bionic-libc", t_libc_bionic, 0}, {"zlib", t_zlib, 0}, {"boringssl", t_crypto, 0},
    {"threads", t_threads, 0}, {"libc++/libutils", t_cxx, 0}, {"liblog", t_log, 0},
    {"properties", t_props, 0}, {"libbddisplay", t_bddisplay, 1}, {"literpc", t_literpc, 1},
    {"egl", t_egl, 1}, {"vulkan", t_vulkan, 1},
};

int main(int argc, char **argv) {
    int fails = 0;
    setvbuf(stdout, NULL, _IONBF, 0);
    for (size_t i = 0; i < sizeof tests / sizeof tests[0]; i++) {
        if (argc > 1 && strcmp(argv[1], tests[i].name)) continue;
        int p[2];
        if (pipe(p)) return 99;
        pid_t pid = fork();
        if (pid == 0) {
            dup2(p[1], 1); close(p[0]); close(p[1]);
            alarm(120);
            int r = tests[i].fn();
            fflush(stdout);
            _exit(r ? 1 : 0);
        }
        close(p[1]);
        char detail[1024]; size_t n = 0; ssize_t k;
        while (n < sizeof detail - 1 && (k = read(p[0], detail + n, sizeof detail - 1 - n)) > 0) n += (size_t)k;
        detail[n] = 0; close(p[0]);
        for (char *c = detail; *c; c++) if (*c == '\n') *c = ' ';
        int st; waitpid(pid, &st, 0);
        const char *tag = tests[i].hw ? " [EXPECT-HW]" : "";
        if (WIFSIGNALED(st)) { printf("RESULT %s CRASH signal %d %s%s\n", tests[i].name, WTERMSIG(st), detail, tag); fails++; }
        else if (WEXITSTATUS(st)) { printf("RESULT %s FAIL %s%s\n", tests[i].name, detail, tag); fails++; }
        else printf("RESULT %s PASS %s%s\n", tests[i].name, detail, tag);
    }
    return fails;
}
