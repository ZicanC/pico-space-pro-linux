// M5.10：Metal 命令缓冲记录器（替代 Metal System Trace：这台 Mac 只有命令行工具，没有 Xcode/xctrace）。
// 用 DYLD_INSERT_LIBRARIES 注入宿主进程（QEMU → virgl_render_server 及其工作进程，环境变量随 fork/exec 继承）。
// 每个提交到 GPU 的 MTLCommandBuffer 完成时写一行：
//   pid seq realtime_ns gpu_start_s gpu_end_s kernel_start_s kernel_end_s status label
// gpu_start/gpu_end 是 Metal 报的 GPU 实际执行起止（CACurrentMediaTime 时基，秒）；
// realtime_ns 是完成回调时宿主的 CLOCK_REALTIME，用来和客体的提交日志按时段对齐。
// 输出文件：$PSL_MTLTRACE.<pid>（不设 PSL_MTLTRACE 就什么也不做）。
//
// 只在真正用 Metal 的进程里动手：拦截 MTLCopyAllDevices / MTLCreateSystemDefaultDevice（MoltenVK 枚举设备时调用），
// 第一次调用后才找具体的命令缓冲类并替换它的 -commit。构造函数里不碰 Metal：virgl_render_server 会 fork，
// fork 之前初始化 Metal 在子进程里不安全。
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int g_fd = -1;
static atomic_ulong g_seq;
static atomic_ulong g_commits;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static IMP g_orig_commit;
static dispatch_once_t g_once;

static void open_log(void)
{
    const char *base = getenv("PSL_MTLTRACE");
    if (!base || g_fd >= 0)
        return;
    char path[1024];
    snprintf(path, sizeof(path), "%s.%d", base, (int)getpid());
    g_fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (g_fd >= 0) {
        char hdr[256];
        int n = snprintf(hdr, sizeof(hdr), "# pid seq realtime_ns gpu_start_s gpu_end_s kernel_start_s kernel_end_s status label\n");
        write(g_fd, hdr, (size_t)n);
    }
}

static uint64_t realtime_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void psl_commit(id self, SEL cmd)
{
    atomic_fetch_add(&g_commits, 1);
    if (g_fd >= 0) {
        [(id<MTLCommandBuffer>)self addCompletedHandler:^(id<MTLCommandBuffer> cb) {
            unsigned long seq = atomic_fetch_add(&g_seq, 1);
            const char *label = cb.label ? cb.label.UTF8String : "-";
            char line[512];
            int n = snprintf(line, sizeof(line), "%d %lu %llu %.9f %.9f %.9f %.9f %ld %s\n", (int)getpid(), seq,
                             (unsigned long long)realtime_ns(), cb.GPUStartTime, cb.GPUEndTime, cb.kernelStartTime,
                             cb.kernelEndTime, (long)cb.status, label);
            pthread_mutex_lock(&g_lock);
            write(g_fd, line, (size_t)n);
            pthread_mutex_unlock(&g_lock);
        }];
    }
    ((void (*)(id, SEL))g_orig_commit)(self, cmd);
}

static void hook_device(id<MTLDevice> dev)
{
    if (!dev)
        return;
    dispatch_once(&g_once, ^{
        open_log();
        id<MTLCommandQueue> q = [dev newCommandQueue];
        id<MTLCommandBuffer> cb = [q commandBuffer];
        Class c = object_getClass(cb);
        // 替换实现 -commit 的那个类（具体的 AGX 命令缓冲类或其父类）上的方法
        Method m = class_getInstanceMethod(c, @selector(commit));
        if (m) {
            g_orig_commit = method_setImplementation(m, (IMP)psl_commit);
            if (g_fd >= 0) {
                char line[256];
                int n = snprintf(line, sizeof(line), "# hooked -[%s commit] device=%s\n", class_getName(c), dev.name.UTF8String);
                write(g_fd, line, (size_t)n);
            }
        }
        // 这一个临时命令缓冲不提交，直接丢掉
        (void)cb;
    });
}

// ---- dyld 拦截 ----
// 两个 Metal 函数都按 +1 返回（NS_RETURNS_RETAINED），替身也要这样标，否则 ARC 会多放一次
static id<MTLDevice> psl_MTLCreateSystemDefaultDevice(void) NS_RETURNS_RETAINED;
static id<MTLDevice> psl_MTLCreateSystemDefaultDevice(void)
{
    id<MTLDevice> d = MTLCreateSystemDefaultDevice();
    hook_device(d);
    return d;
}

static NSArray<id<MTLDevice>> *psl_MTLCopyAllDevices(void) NS_RETURNS_RETAINED;
static NSArray<id<MTLDevice>> *psl_MTLCopyAllDevices(void)
{
    NSArray<id<MTLDevice>> *a = MTLCopyAllDevices();
    if (a.count)
        hook_device(a[0]);
    return a;
}

__attribute__((used, section("__DATA,__interpose"))) static const struct { const void *replacement, *original; } psl_interpose[] = {
    { (const void *)psl_MTLCreateSystemDefaultDevice, (const void *)MTLCreateSystemDefaultDevice },
    { (const void *)psl_MTLCopyAllDevices, (const void *)MTLCopyAllDevices },
};

__attribute__((destructor)) static void psl_fini(void)
{
    if (g_fd >= 0) {
        char line[128];
        int n = snprintf(line, sizeof(line), "# exit commits=%lu completed=%lu\n", (unsigned long)atomic_load(&g_commits),
                         (unsigned long)atomic_load(&g_seq));
        write(g_fd, line, (size_t)n);
    }
}
