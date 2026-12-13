// SPDX-License-Identifier: MIT
// M5.10 客体最小 Vulkan 样例：设备身份、固定输入整数计算、256×256 离屏色块，读回与 CPU 参考逐项比较。
// Venus 和 rutabaga/gfxstream 两条路线共用（docs/simulator/gpu-venus.md）。无窗口，不需要 Wayland。
//
//   vkgpu-sample info                                   设备、驱动、队列、扩展、内存类型（JSON）
//   vkgpu-sample compute [--n N] [--rounds R] [--reps K]
//   vkgpu-sample render  [--size WxH] [--reps K] [--inflight 1|2] [--loops L]
//   vkgpu-sample all                                    info + compute + render（默认参数）
//   vkgpu-sample phases idle:10,compute:10,render:10 [--log FILE] [计算/渲染参数]
//                                                       同一个设备上按时段交替空闲、计算、渲染（宿主抓 GPU 轨迹用），
//                                                       每次提交一行写进 --log
// 共同选项：
//   --expect venus|lavapipe|gfxstream|any   驱动身份不符就不做测试，退出码 3（防止把 CPU 回退算成 GPU 通过）
//
// 退出码：0 全部通过；2 有检查失败；3 驱动身份不符；1 Vulkan 调用失败或用法错误。
// 检查项：
//   compute：派发写进设备内存（非零偏移），信号量串到第二次提交，拷到主机可见缓冲（另一个非零偏移），
//            栅栏等完后逐项比 CPU 参考；读回区前后各 64 个哨兵字不许被改。每次提交换 seed，旧结果会被认出来。
//   wall_ms 含 CPU 写哨兵和逐项检查；fence_ms 只是提交到栅栏返回（含读回拷贝到主机可见内存的 GPU 工作）。
//   render ：每帧清屏色和图案都随帧号变；内部剪裁区是图案，边框是清屏色；拷到缓冲的非零偏移读回，逐像素比较。
//            --inflight 2 时两帧同时在路上，各自的栅栏等完才检查那一帧。
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#include "mix.comp.h"
#include "fill.vert.h"
#include "fill.frag.h"

#define GUARD_WORDS 64u
#define SENTINEL 0xA5A5A5A5u

static VkInstance inst;
static VkPhysicalDevice phys;
static VkDevice dev;
static VkQueue queue;
static uint32_t qfam;
static VkPhysicalDeviceProperties2 props2;
static VkPhysicalDeviceDriverProperties drvprops;
static VkPhysicalDeviceMemoryProperties memprops;
static VkCommandPool cmdpool;
static FILE *sublog;
static int g_fail;
static double g_fence_ms;      /* 最近一次提交到栅栏返回的时间（不含 CPU 检查） */

static void die(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "vkgpu-sample: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
    exit(1);
}

#define VK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) die("%s 失败：VkResult %d（%s:%d）", #call, r_, __FILE__, __LINE__); } while (0)

static uint64_t now_ns(clockid_t c)
{
    struct timespec ts;
    clock_gettime(c, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static uint32_t align_up(uint32_t v, uint32_t a) { return a ? (v + a - 1) / a * a : v; }

/* ---------- CPU 参考 ---------- */

static uint32_t mix32(uint32_t v)
{
    v ^= v >> 16; v *= 0x7feb352du;
    v ^= v >> 15; v *= 0x846ca68bu;
    v ^= v >> 16;
    return v;
}

static uint32_t input_word(uint32_t i) { return i * 2654435761u ^ 0x12345678u; }

static uint32_t ref_mix(uint32_t i, uint32_t seed, uint32_t rounds)
{
    uint32_t v = input_word(i) ^ seed;
    for (uint32_t r = 0; r < rounds; ++r)
        v = mix32(v + r);
    return v + i;
}

static uint32_t ref_pixel(uint32_t x, uint32_t y, uint32_t frame)
{
    uint32_t r = x & 255u, g = y & 255u, b = (x ^ y ^ frame) & 255u, a = (frame * 7u + 1u) & 255u;
    return r | g << 8 | b << 16 | a << 24;          /* R8G8B8A8_UNORM 在小端内存里的 32 位字 */
}

static void clear_rgba(uint32_t frame, uint8_t c[4])
{
    c[0] = (uint8_t)((frame * 37u + 11u) & 255u);
    c[1] = (uint8_t)((frame * 53u + 29u) & 255u);
    c[2] = (uint8_t)((frame * 71u + 3u) & 255u);
    c[3] = 255;
}

/* ---------- 设备 ---------- */

static const char *driver_name(VkDriverId id)
{
    switch (id) {
    case VK_DRIVER_ID_MESA_VENUS: return "venus";
    case VK_DRIVER_ID_MESA_LLVMPIPE: return "lavapipe";
    case VK_DRIVER_ID_GOOGLE_SWIFTSHADER: return "swiftshader";
    case VK_DRIVER_ID_MOLTENVK: return "moltenvk";
    case VK_DRIVER_ID_MESA_GFXSTREAM: return "gfxstream";
    default: return "other";
    }
}

static bool driver_matches(const char *expect)
{
    if (!expect || !strcmp(expect, "any"))
        return true;
    if (!strcmp(expect, "gfxstream"))     /* VK_DRIVER_ID_MESA_GFXSTREAM（29），旧驱动按 driverName 认 */
        return drvprops.driverID == VK_DRIVER_ID_MESA_GFXSTREAM || strstr(drvprops.driverName, "gfxstream") != NULL;
    return !strcmp(driver_name(drvprops.driverID), expect);
}

static bool has_instance_ext(const char *name)
{
    uint32_t n = 0;
    vkEnumerateInstanceExtensionProperties(NULL, &n, NULL);
    VkExtensionProperties *e = calloc(n ? n : 1, sizeof(*e));
    vkEnumerateInstanceExtensionProperties(NULL, &n, e);
    bool found = false;
    for (uint32_t i = 0; i < n; ++i) found |= !strcmp(e[i].extensionName, name);
    free(e);
    return found;
}

static bool has_device_ext(const char *name)
{
    uint32_t n = 0;
    vkEnumerateDeviceExtensionProperties(phys, NULL, &n, NULL);
    VkExtensionProperties *e = calloc(n ? n : 1, sizeof(*e));
    vkEnumerateDeviceExtensionProperties(phys, NULL, &n, e);
    bool found = false;
    for (uint32_t i = 0; i < n; ++i) found |= !strcmp(e[i].extensionName, name);
    free(e);
    return found;
}

static void init_vulkan(bool need_device)
{
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "vkgpu-sample",
                              .apiVersion = VK_API_VERSION_1_2 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    /* 在 macOS 上直接跑（MoltenVK 对照）要 portability 枚举；Linux 客体里没有这个扩展，不影响 */
    const char *iext[1];
    if (has_instance_ext("VK_KHR_portability_enumeration")) {
        iext[0] = "VK_KHR_portability_enumeration";
        ici.enabledExtensionCount = 1;
        ici.ppEnabledExtensionNames = iext;
        ici.flags |= 0x00000001; /* VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR */
    }
    VK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t n = 0;
    VK(vkEnumeratePhysicalDevices(inst, &n, NULL));
    if (!n)
        die("没有 Vulkan 物理设备（VK_DRIVER_FILES / ICD 没装？）");
    VkPhysicalDevice *list = calloc(n, sizeof(*list));
    VK(vkEnumeratePhysicalDevices(inst, &n, list));
    phys = list[0];                                  /* 选哪个 ICD 由 VK_DRIVER_FILES 决定，这里只取第一个 */
    free(list);
    drvprops = (VkPhysicalDeviceDriverProperties){ .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES };
    props2 = (VkPhysicalDeviceProperties2){ .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &drvprops };
    vkGetPhysicalDeviceProperties2(phys, &props2);
    vkGetPhysicalDeviceMemoryProperties(phys, &memprops);
    if (!need_device)
        return;
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, NULL);
    VkQueueFamilyProperties *qf = calloc(nq, sizeof(*qf));
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, qf);
    qfam = UINT32_MAX;
    for (uint32_t i = 0; i < nq; ++i)
        if ((qf[i].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT)) ==
            (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT)) { qfam = i; break; }
    free(qf);
    if (qfam == UINT32_MAX)
        die("没有同时支持图形和计算的队列族");
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = qfam,
                                    .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1,
                               .pQueueCreateInfos = &qci };
    const char *dext[1] = { "VK_KHR_portability_subset" };   /* 规范要求：设备支持就必须启用 */
    if (has_device_ext("VK_KHR_portability_subset")) {
        dci.enabledExtensionCount = 1;
        dci.ppEnabledExtensionNames = dext;
    }
    VK(vkCreateDevice(phys, &dci, NULL, &dev));
    vkGetDeviceQueue(dev, qfam, 0, &queue);
    VkCommandPoolCreateInfo pci = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                    .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = qfam };
    VK(vkCreateCommandPool(dev, &pci, NULL, &cmdpool));
}

static void print_identity(FILE *f)
{
    const VkPhysicalDeviceProperties *p = &props2.properties;
    fprintf(f, "DEVICE name=\"%s\" driver=%s driverName=\"%s\" driverInfo=\"%s\" api=%u.%u.%u type=%d vendor=0x%04x device=0x%08x\n",
            p->deviceName, driver_name(drvprops.driverID), drvprops.driverName, drvprops.driverInfo,
            VK_API_VERSION_MAJOR(p->apiVersion), VK_API_VERSION_MINOR(p->apiVersion), VK_API_VERSION_PATCH(p->apiVersion),
            p->deviceType, p->vendorID, p->deviceID);
}

static uint32_t find_mem(uint32_t bits, VkMemoryPropertyFlags want)
{
    for (uint32_t i = 0; i < memprops.memoryTypeCount; ++i)
        if ((bits & (1u << i)) && (memprops.memoryTypes[i].propertyFlags & want) == want)
            return i;
    return UINT32_MAX;
}

typedef struct { VkBuffer buf; VkDeviceMemory mem; VkDeviceSize size; void *map; } Buf;

static Buf make_buf(VkDeviceSize size, VkBufferUsageFlags usage, bool host)
{
    Buf b = { .size = size };
    VkBufferCreateInfo bci = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = usage,
                               .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    VK(vkCreateBuffer(dev, &bci, NULL, &b.buf));
    VkMemoryRequirements mr;
    vkGetBufferMemoryRequirements(dev, b.buf, &mr);
    uint32_t t = host ? find_mem(mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)
                      : find_mem(mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    if (host && t == UINT32_MAX)
        t = find_mem(mr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT);
    if (t == UINT32_MAX)
        t = find_mem(mr.memoryTypeBits, 0);
    if (t == UINT32_MAX)
        die("找不到合适的内存类型");
    VkMemoryAllocateInfo mai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size, .memoryTypeIndex = t };
    VK(vkAllocateMemory(dev, &mai, NULL, &b.mem));
    VK(vkBindBufferMemory(dev, b.buf, b.mem, 0));
    if (host)
        VK(vkMapMemory(dev, b.mem, 0, VK_WHOLE_SIZE, 0, &b.map));
    return b;
}

static void free_buf(Buf *b)
{
    if (b->map)
        vkUnmapMemory(dev, b->mem);
    vkDestroyBuffer(dev, b->buf, NULL);
    vkFreeMemory(dev, b->mem, NULL);
    memset(b, 0, sizeof(*b));
}

static void flush(Buf *b)
{
    VkMappedMemoryRange r = { .sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, .memory = b->mem, .size = VK_WHOLE_SIZE };
    VK(vkFlushMappedMemoryRanges(dev, 1, &r));
}

static void invalidate(Buf *b)
{
    VkMappedMemoryRange r = { .sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE, .memory = b->mem, .size = VK_WHOLE_SIZE };
    VK(vkInvalidateMappedMemoryRanges(dev, 1, &r));
}

static VkShaderModule make_shader(const uint32_t *code, size_t bytes)
{
    VkShaderModuleCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = bytes, .pCode = code };
    VkShaderModule m;
    VK(vkCreateShaderModule(dev, &ci, NULL, &m));
    return m;
}

static VkCommandBuffer make_cmd(void)
{
    VkCommandBufferAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = cmdpool,
                                       .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer c;
    VK(vkAllocateCommandBuffers(dev, &ai, &c));
    return c;
}

static VkFence make_fence(void)
{
    VkFenceCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkFence f;
    VK(vkCreateFence(dev, &ci, NULL, &f));
    return f;
}

static void begin(VkCommandBuffer c)
{
    VK(vkResetCommandBuffer(c, 0));
    VkCommandBufferBeginInfo bi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                    .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    VK(vkBeginCommandBuffer(c, &bi));
}

/* 时间戳：timestampValidBits 为 0 时不用 */
static VkQueryPool make_tspool(uint32_t count)
{
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, NULL);
    VkQueueFamilyProperties *qf = calloc(nq, sizeof(*qf));
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, qf);
    uint32_t bits = qf[qfam].timestampValidBits;
    free(qf);
    if (!bits)
        return VK_NULL_HANDLE;
    VkQueryPoolCreateInfo ci = { .sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO, .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                 .queryCount = count };
    VkQueryPool p;
    VK(vkCreateQueryPool(dev, &ci, NULL, &p));
    return p;
}

static double ts_delta_ms(VkQueryPool p, uint32_t first)
{
    if (!p)
        return -1;
    uint64_t t[2];
    if (vkGetQueryPoolResults(dev, p, first, 2, sizeof(t), t, sizeof(uint64_t), VK_QUERY_RESULT_64_BIT) != VK_SUCCESS)
        return -1;
    if (t[1] < t[0])          /* 实测：Venus→MoltenVK 下计算派发前后的一对时间戳会倒序。不可信，记 -2 */
        return -2;
    return (double)(t[1] - t[0]) * props2.properties.limits.timestampPeriod / 1e6;
}

static void log_submit(const char *what, uint64_t seq, uint64_t t0, uint64_t t1, double gpu_ms, long bad)
{
    g_fence_ms = (t1 - t0) / 1e6;
    if (sublog)
        fprintf(sublog, "%s %" PRIu64 " %" PRIu64 " %" PRIu64 " %.3f %ld\n", what, seq, t0, t1, gpu_ms, bad);
}

/* ---------- 计算 ---------- */

typedef struct {
    uint32_t n, rounds;
    VkDeviceSize in_off, out_off, rb_off;
    Buf stage, devbuf, rb;
    VkDescriptorSetLayout dsl;
    VkPipelineLayout pl;
    VkPipeline pipe;
    VkDescriptorPool dpool;
    VkDescriptorSet ds;
    VkCommandBuffer ca, cb;
    VkSemaphore sem;
    VkFence fence;
    VkQueryPool ts;
    uint32_t gx, gy;
} Compute;

static void compute_setup(Compute *c, uint32_t n, uint32_t rounds)
{
    memset(c, 0, sizeof(*c));
    c->n = n;
    c->rounds = rounds;
    uint32_t sal = (uint32_t)props2.properties.limits.minStorageBufferOffsetAlignment;
    if (sal < 4)
        sal = 4;
    /* 非零偏移：输入区、输出区、读回区都不从 0 开始，且彼此错开 */
    c->in_off = align_up(1000, sal);
    c->out_off = align_up(3000, sal);
    c->rb_off = align_up(5000, 4) + GUARD_WORDS * 4;
    VkDeviceSize bytes = (VkDeviceSize)n * 4;
    c->stage = make_buf(c->in_off + bytes + 4096, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, true);
    c->devbuf = make_buf(c->out_off + bytes + 4096, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT, false);
    c->rb = make_buf(c->rb_off + bytes + GUARD_WORDS * 4 + 4096, VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
    uint32_t *in = (uint32_t *)((char *)c->stage.map + c->in_off);
    for (uint32_t i = 0; i < n; ++i)
        in[i] = input_word(i);
    flush(&c->stage);

    VkDescriptorSetLayoutBinding b[2] = {
        { .binding = 0, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT },
        { .binding = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT },
    };
    VkDescriptorSetLayoutCreateInfo dlci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 2, .pBindings = b };
    VK(vkCreateDescriptorSetLayout(dev, &dlci, NULL, &c->dsl));
    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT, .size = 12 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1,
                                        .pSetLayouts = &c->dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VK(vkCreatePipelineLayout(dev, &plci, NULL, &c->pl));
    VkShaderModule sm = make_shader(mix_comp, sizeof(mix_comp));
    VkComputePipelineCreateInfo cpci = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = sm, .pName = "main" },
        .layout = c->pl };
    VK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, &c->pipe));
    vkDestroyShaderModule(dev, sm, NULL);
    VkDescriptorPoolSize ps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = 2 };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &ps };
    VK(vkCreateDescriptorPool(dev, &dpci, NULL, &c->dpool));
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, .descriptorPool = c->dpool,
                                         .descriptorSetCount = 1, .pSetLayouts = &c->dsl };
    VK(vkAllocateDescriptorSets(dev, &dsai, &c->ds));
    VkDescriptorBufferInfo bi[2] = { { c->stage.buf, c->in_off, bytes }, { c->devbuf.buf, c->out_off, bytes } };
    VkWriteDescriptorSet w[2];
    for (int i = 0; i < 2; ++i)
        w[i] = (VkWriteDescriptorSet){ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, .dstSet = c->ds, .dstBinding = (uint32_t)i,
                                       .descriptorCount = 1, .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &bi[i] };
    vkUpdateDescriptorSets(dev, 2, w, 0, NULL);
    c->ca = make_cmd();
    c->cb = make_cmd();
    VkSemaphoreCreateInfo sci = { .sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
    VK(vkCreateSemaphore(dev, &sci, NULL, &c->sem));
    c->fence = make_fence();
    c->ts = make_tspool(2);
    uint32_t groups = (n + 63) / 64;
    c->gx = groups < 32768 ? groups : 32768;
    c->gy = (groups + c->gx - 1) / c->gx;
}

static void compute_teardown(Compute *c)
{
    vkDeviceWaitIdle(dev);
    if (c->ts) vkDestroyQueryPool(dev, c->ts, NULL);
    vkDestroyFence(dev, c->fence, NULL);
    vkDestroySemaphore(dev, c->sem, NULL);
    VkCommandBuffer cbs[2] = { c->ca, c->cb };
    vkFreeCommandBuffers(dev, cmdpool, 2, cbs);
    vkDestroyDescriptorPool(dev, c->dpool, NULL);
    vkDestroyPipeline(dev, c->pipe, NULL);
    vkDestroyPipelineLayout(dev, c->pl, NULL);
    vkDestroyDescriptorSetLayout(dev, c->dsl, NULL);
    free_buf(&c->stage); free_buf(&c->devbuf); free_buf(&c->rb);
}

/* 一次计算：提交 A（派发，发信号量）→ 提交 B（等信号量，拷到读回区，发栅栏）。sparse>0 时只抽查这么多项。返回错项数。 */
static long compute_once(Compute *c, uint32_t seed, uint32_t sparse, uint64_t seq, double *gpu_ms)
{
    uint32_t *rbw = (uint32_t *)((char *)c->rb.map + c->rb_off);
    uint32_t *guard_lo = rbw - GUARD_WORDS, *guard_hi = rbw + c->n;
    for (uint32_t i = 0; i < GUARD_WORDS; ++i) guard_lo[i] = guard_hi[i] = SENTINEL;
    if (sparse) {
        for (uint32_t k = 0; k < sparse; ++k) rbw[(uint32_t)(((uint64_t)k * c->n) / sparse)] = SENTINEL;
    } else {
        for (uint32_t i = 0; i < c->n; ++i) rbw[i] = SENTINEL;
    }
    flush(&c->rb);

    struct { uint32_t n, seed, rounds; } pc = { c->n, seed, c->rounds };
    begin(c->ca);
    if (c->ts) vkCmdResetQueryPool(c->ca, c->ts, 0, 2);
    if (c->ts) vkCmdWriteTimestamp(c->ca, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, c->ts, 0);
    vkCmdBindPipeline(c->ca, VK_PIPELINE_BIND_POINT_COMPUTE, c->pipe);
    vkCmdBindDescriptorSets(c->ca, VK_PIPELINE_BIND_POINT_COMPUTE, c->pl, 0, 1, &c->ds, 0, NULL);
    vkCmdPushConstants(c->ca, c->pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(pc), &pc);
    vkCmdDispatch(c->ca, c->gx, c->gy, 1);
    if (c->ts) vkCmdWriteTimestamp(c->ca, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, c->ts, 1);
    VK(vkEndCommandBuffer(c->ca));

    begin(c->cb);
    VkBufferCopy cp = { .srcOffset = c->out_off, .dstOffset = c->rb_off, .size = (VkDeviceSize)c->n * 4 };
    vkCmdCopyBuffer(c->cb, c->devbuf.buf, c->rb.buf, 1, &cp);
    VkBufferMemoryBarrier hb = { .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                                 .dstAccessMask = VK_ACCESS_HOST_READ_BIT, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                 .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .buffer = c->rb.buf, .size = VK_WHOLE_SIZE };
    vkCmdPipelineBarrier(c->cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 0, NULL, 1, &hb, 0, NULL);
    VK(vkEndCommandBuffer(c->cb));

    /* A 的写入对 B 的拷贝可见：信号量本身带完整的内存依赖（等待阶段 TRANSFER） */
    VkPipelineStageFlags wst = VK_PIPELINE_STAGE_TRANSFER_BIT;
    VkSubmitInfo si[2] = {
        { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &c->ca,
          .signalSemaphoreCount = 1, .pSignalSemaphores = &c->sem },
        { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .waitSemaphoreCount = 1, .pWaitSemaphores = &c->sem, .pWaitDstStageMask = &wst,
          .commandBufferCount = 1, .pCommandBuffers = &c->cb },
    };
    uint64_t t0 = now_ns(CLOCK_MONOTONIC);
    VK(vkQueueSubmit(queue, 1, &si[0], VK_NULL_HANDLE));
    VK(vkQueueSubmit(queue, 1, &si[1], c->fence));
    VK(vkWaitForFences(dev, 1, &c->fence, VK_TRUE, 30ull * 1000000000ull));
    uint64_t t1 = now_ns(CLOCK_MONOTONIC);
    VK(vkResetFences(dev, 1, &c->fence));
    invalidate(&c->rb);
    *gpu_ms = ts_delta_ms(c->ts, 0);

    long bad = 0;
    uint32_t first_bad = UINT32_MAX;
    if (sparse) {
        for (uint32_t k = 0; k < sparse; ++k) {
            uint32_t i = (uint32_t)(((uint64_t)k * c->n) / sparse);
            if (rbw[i] != ref_mix(i, seed, c->rounds)) { if (!bad) first_bad = i; ++bad; }
        }
    } else {
        for (uint32_t i = 0; i < c->n; ++i)
            if (rbw[i] != ref_mix(i, seed, c->rounds)) { if (!bad) first_bad = i; ++bad; }
    }
    long gbad = 0;
    for (uint32_t i = 0; i < GUARD_WORDS; ++i)
        gbad += (guard_lo[i] != SENTINEL) + (guard_hi[i] != SENTINEL);
    if (first_bad != UINT32_MAX)
        fprintf(stderr, "compute seq=%" PRIu64 " 第一个错项 i=%u 读到 0x%08x 应为 0x%08x\n", seq, first_bad, rbw[first_bad],
                ref_mix(first_bad, seed, c->rounds));
    if (gbad)
        fprintf(stderr, "compute seq=%" PRIu64 " 读回区外的哨兵被改了 %ld 个字\n", seq, gbad);
    log_submit("compute", seq, t0, t1, *gpu_ms, bad + gbad);
    return bad + gbad;
}

static int run_compute(uint32_t n, uint32_t rounds, uint32_t reps)
{
    Compute c;
    compute_setup(&c, n, rounds);
    printf("COMPUTE n=%u rounds=%u reps=%u in_off=%" PRIu64 " out_off=%" PRIu64 " rb_off=%" PRIu64 " groups=%ux%u\n",
           n, rounds, reps, (uint64_t)c.in_off, (uint64_t)c.out_off, (uint64_t)c.rb_off, c.gx, c.gy);
    long total = 0;
    for (uint32_t r = 0; r < reps; ++r) {
        uint32_t seed = 0x9E3779B9u * (r + 1);
        double g;
        uint64_t t0 = now_ns(CLOCK_MONOTONIC);
        long bad = compute_once(&c, seed, 0, r, &g);
        double ms = (now_ns(CLOCK_MONOTONIC) - t0) / 1e6;
        printf("  rep=%u seed=0x%08x bad=%ld wall_ms=%.2f fence_ms=%.2f gpu_ms=%.3f\n", r, seed, bad, ms, g_fence_ms, g);
        total += bad;
    }
    compute_teardown(&c);
    printf("RESULT compute ok=%d bad=%ld\n", total == 0, total);
    if (total) g_fail = 1;
    return total == 0;
}

/* ---------- 渲染 ---------- */

typedef struct {
    uint32_t w, h, loops, inflight;
    VkDeviceSize copy_off;
    VkImage img;
    VkDeviceMemory imgmem;
    VkImageView view;
    VkRenderPass rp;
    VkFramebuffer fb;
    VkPipelineLayout pl;
    VkPipeline pipe;
    Buf rb[2];
    VkCommandBuffer cmd[2];
    VkFence fence[2];
    VkQueryPool ts;
    int32_t sx0, sy0, sx1, sy1;     /* 剪裁区 [sx0,sx1)×[sy0,sy1) */
} Render;

static void render_setup(Render *r, uint32_t w, uint32_t h, uint32_t loops, uint32_t inflight)
{
    memset(r, 0, sizeof(*r));
    r->w = w; r->h = h; r->loops = loops; r->inflight = inflight;
    uint32_t border = (w > 64 && h > 64) ? 16 : 0;
    r->sx0 = (int32_t)border; r->sy0 = (int32_t)border; r->sx1 = (int32_t)(w - border); r->sy1 = (int32_t)(h - border);
    r->copy_off = 4096 + 512;                       /* 非零、4 字节对齐的缓冲偏移 */
    VkImageCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .imageType = VK_IMAGE_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = { w, h, 1 }, .mipLevels = 1, .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED };
    VK(vkCreateImage(dev, &ici, NULL, &r->img));
    VkMemoryRequirements mr;
    vkGetImageMemoryRequirements(dev, r->img, &mr);
    uint32_t t = find_mem(mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    if (t == UINT32_MAX) t = find_mem(mr.memoryTypeBits, 0);
    VkMemoryAllocateInfo mai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size, .memoryTypeIndex = t };
    VK(vkAllocateMemory(dev, &mai, NULL, &r->imgmem));
    VK(vkBindImageMemory(dev, r->img, r->imgmem, 0));
    VkImageViewCreateInfo vci = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = r->img, .viewType = VK_IMAGE_VIEW_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    VK(vkCreateImageView(dev, &vci, NULL, &r->view));

    VkAttachmentDescription ad = { .format = VK_FORMAT_R8G8B8A8_UNORM, .samples = VK_SAMPLE_COUNT_1_BIT,
        .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE,
        .stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE, .stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED, .finalLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL };
    VkAttachmentReference ar = { 0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL };
    VkSubpassDescription sd = { .pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .colorAttachmentCount = 1, .pColorAttachments = &ar };
    VkSubpassDependency dep[2] = {
        /* 上一帧的拷贝（读）做完才能清屏写 */
        { .srcSubpass = VK_SUBPASS_EXTERNAL, .dstSubpass = 0, .srcStageMask = VK_PIPELINE_STAGE_TRANSFER_BIT,
          .dstStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, .srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT,
          .dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT },
        /* 渲染写完、换到 TRANSFER_SRC 以后才能拷 */
        { .srcSubpass = 0, .dstSubpass = VK_SUBPASS_EXTERNAL, .srcStageMask = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,
          .dstStageMask = VK_PIPELINE_STAGE_TRANSFER_BIT, .srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT,
          .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT },
    };
    VkRenderPassCreateInfo rpci = { .sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO, .attachmentCount = 1, .pAttachments = &ad,
                                    .subpassCount = 1, .pSubpasses = &sd, .dependencyCount = 2, .pDependencies = dep };
    VK(vkCreateRenderPass(dev, &rpci, NULL, &r->rp));
    VkFramebufferCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO, .renderPass = r->rp, .attachmentCount = 1,
                                    .pAttachments = &r->view, .width = w, .height = h, .layers = 1 };
    VK(vkCreateFramebuffer(dev, &fci, NULL, &r->fb));

    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT, .size = 8 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VK(vkCreatePipelineLayout(dev, &plci, NULL, &r->pl));
    VkShaderModule vs = make_shader(fill_vert, sizeof(fill_vert)), fs = make_shader(fill_frag, sizeof(fill_frag));
    VkPipelineShaderStageCreateInfo st[2] = {
        { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vs, .pName = "main" },
        { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fs, .pName = "main" },
    };
    VkPipelineVertexInputStateCreateInfo vi = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
    VkPipelineInputAssemblyStateCreateInfo ia = { .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
                                                  .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
    VkViewport vp = { 0, 0, (float)w, (float)h, 0, 1 };
    VkRect2D sc = { { r->sx0, r->sy0 }, { (uint32_t)(r->sx1 - r->sx0), (uint32_t)(r->sy1 - r->sy0) } };
    VkPipelineViewportStateCreateInfo vps = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1,
                                              .pViewports = &vp, .scissorCount = 1, .pScissors = &sc };
    VkPipelineRasterizationStateCreateInfo rs = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .polygonMode = VK_POLYGON_MODE_FILL, .cullMode = VK_CULL_MODE_NONE, .frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE, .lineWidth = 1 };
    VkPipelineMultisampleStateCreateInfo ms = { .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
                                                .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
    VkPipelineColorBlendAttachmentState cba = { .colorWriteMask = 0xf };
    VkPipelineColorBlendStateCreateInfo cb = { .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1,
                                               .pAttachments = &cba };
    VkGraphicsPipelineCreateInfo gp = { .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, .stageCount = 2, .pStages = st,
        .pVertexInputState = &vi, .pInputAssemblyState = &ia, .pViewportState = &vps, .pRasterizationState = &rs,
        .pMultisampleState = &ms, .pColorBlendState = &cb, .layout = r->pl, .renderPass = r->rp };
    VK(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &gp, NULL, &r->pipe));
    vkDestroyShaderModule(dev, vs, NULL);
    vkDestroyShaderModule(dev, fs, NULL);
    for (uint32_t i = 0; i < inflight; ++i) {
        r->rb[i] = make_buf(r->copy_off + (VkDeviceSize)w * h * 4 + GUARD_WORDS * 4, VK_BUFFER_USAGE_TRANSFER_DST_BIT, true);
        r->cmd[i] = make_cmd();
        r->fence[i] = make_fence();
    }
    r->ts = make_tspool(4);
}

static void render_teardown(Render *r)
{
    vkDeviceWaitIdle(dev);
    if (r->ts) vkDestroyQueryPool(dev, r->ts, NULL);
    for (uint32_t i = 0; i < r->inflight; ++i) {
        vkDestroyFence(dev, r->fence[i], NULL);
        vkFreeCommandBuffers(dev, cmdpool, 1, &r->cmd[i]);
        free_buf(&r->rb[i]);
    }
    vkDestroyPipeline(dev, r->pipe, NULL);
    vkDestroyPipelineLayout(dev, r->pl, NULL);
    vkDestroyFramebuffer(dev, r->fb, NULL);
    vkDestroyRenderPass(dev, r->rp, NULL);
    vkDestroyImageView(dev, r->view, NULL);
    vkDestroyImage(dev, r->img, NULL);
    vkFreeMemory(dev, r->imgmem, NULL);
}

/* 录制并提交第 frame 帧到 slot（不等待）。读回区先写哨兵，旧帧或没写到都能认出来。 */
static uint64_t render_submit(Render *r, uint32_t slot, uint32_t frame, uint32_t sparse)
{
    uint32_t *px = (uint32_t *)((char *)r->rb[slot].map + r->copy_off);
    uint32_t *guard = px + (size_t)r->w * r->h;
    if (sparse) {
        for (uint32_t k = 0; k < sparse; ++k) px[(size_t)(((uint64_t)k * r->w * r->h) / sparse)] = SENTINEL;
    } else {
        for (size_t i = 0; i < (size_t)r->w * r->h; ++i) px[i] = SENTINEL;
    }
    for (uint32_t i = 0; i < GUARD_WORDS; ++i) guard[i] = SENTINEL;
    ((uint32_t *)((char *)r->rb[slot].map + r->copy_off))[-1] = SENTINEL;
    flush(&r->rb[slot]);

    VkCommandBuffer c = r->cmd[slot];
    begin(c);
    uint32_t q = slot * 2;
    if (r->ts) vkCmdResetQueryPool(c, r->ts, q, 2);
    if (r->ts) vkCmdWriteTimestamp(c, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, r->ts, q);
    uint8_t cc[4];
    clear_rgba(frame, cc);
    VkClearValue cv = { .color = { .float32 = { cc[0] / 255.0f, cc[1] / 255.0f, cc[2] / 255.0f, cc[3] / 255.0f } } };
    VkRenderPassBeginInfo rbi = { .sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO, .renderPass = r->rp, .framebuffer = r->fb,
                                  .renderArea = { { 0, 0 }, { r->w, r->h } }, .clearValueCount = 1, .pClearValues = &cv };
    vkCmdBeginRenderPass(c, &rbi, VK_SUBPASS_CONTENTS_INLINE);
    vkCmdBindPipeline(c, VK_PIPELINE_BIND_POINT_GRAPHICS, r->pipe);
    uint32_t pc[2] = { frame, r->loops };
    vkCmdPushConstants(c, r->pl, VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof(pc), pc);
    vkCmdDraw(c, 3, 1, 0, 0);
    vkCmdEndRenderPass(c);
    VkBufferImageCopy bic = { .bufferOffset = r->copy_off, .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
                              .imageExtent = { r->w, r->h, 1 } };
    vkCmdCopyImageToBuffer(c, r->img, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, r->rb[slot].buf, 1, &bic);
    VkBufferMemoryBarrier hb = { .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                                 .dstAccessMask = VK_ACCESS_HOST_READ_BIT, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                 .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .buffer = r->rb[slot].buf, .size = VK_WHOLE_SIZE };
    vkCmdPipelineBarrier(c, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 0, NULL, 1, &hb, 0, NULL);
    if (r->ts) vkCmdWriteTimestamp(c, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, r->ts, q + 1);
    VK(vkEndCommandBuffer(c));
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &c };
    uint64_t t0 = now_ns(CLOCK_MONOTONIC);
    VK(vkQueueSubmit(queue, 1, &si, r->fence[slot]));
    return t0;
}

static uint32_t expect_px(Render *r, uint32_t x, uint32_t y, uint32_t frame)
{
    if ((int32_t)x >= r->sx0 && (int32_t)x < r->sx1 && (int32_t)y >= r->sy0 && (int32_t)y < r->sy1)
        return ref_pixel(x, y, frame);
    uint8_t cc[4];
    clear_rgba(frame, cc);
    return cc[0] | cc[1] << 8 | cc[2] << 16 | (uint32_t)cc[3] << 24;
}

/* 等 slot 的栅栏，检查第 frame 帧。返回错像素数（含哨兵）。 */
static long render_check(Render *r, uint32_t slot, uint32_t frame, uint32_t sparse, uint64_t seq, uint64_t t0, double *gpu_ms)
{
    VK(vkWaitForFences(dev, 1, &r->fence[slot], VK_TRUE, 30ull * 1000000000ull));
    uint64_t t1 = now_ns(CLOCK_MONOTONIC);
    VK(vkResetFences(dev, 1, &r->fence[slot]));
    invalidate(&r->rb[slot]);
    *gpu_ms = ts_delta_ms(r->ts, slot * 2);
    uint32_t *px = (uint32_t *)((char *)r->rb[slot].map + r->copy_off);
    long bad = 0;
    size_t first = SIZE_MAX;
    size_t total = (size_t)r->w * r->h;
    for (size_t k = 0; k < (sparse ? sparse : total); ++k) {
        size_t i = sparse ? (size_t)(((uint64_t)k * total) / sparse) : k;
        uint32_t x = (uint32_t)(i % r->w), y = (uint32_t)(i / r->w);
        if (px[i] != expect_px(r, x, y, frame)) { if (first == SIZE_MAX) first = i; ++bad; }
    }
    uint32_t *guard = px + total;
    long gbad = (px[-1] != SENTINEL);
    for (uint32_t i = 0; i < GUARD_WORDS; ++i) gbad += guard[i] != SENTINEL;
    if (first != SIZE_MAX)
        fprintf(stderr, "render frame=%u 第一个错像素 (%zu,%zu) 读到 0x%08x 应为 0x%08x\n", frame, first % r->w, first / r->w,
                px[first], expect_px(r, (uint32_t)(first % r->w), (uint32_t)(first / r->w), frame));
    if (gbad)
        fprintf(stderr, "render frame=%u 读回区外的哨兵被改了 %ld 个字\n", frame, gbad);
    log_submit("render", seq, t0, t1, *gpu_ms, bad + gbad);
    return bad + gbad;
}

static int run_render(uint32_t w, uint32_t h, uint32_t reps, uint32_t inflight, uint32_t loops)
{
    Render r;
    render_setup(&r, w, h, loops, inflight);
    printf("RENDER size=%ux%u reps=%u inflight=%u loops=%u copy_off=%" PRIu64 " scissor=[%d,%d)x[%d,%d)\n",
           w, h, reps, inflight, loops, (uint64_t)r.copy_off, r.sx0, r.sx1, r.sy0, r.sy1);
    long total = 0;
    uint64_t t0s[2] = { 0, 0 };
    uint32_t frames[2] = { 0, 0 };
    for (uint32_t f = 0; f < reps + inflight; ++f) {
        uint32_t slot = f % inflight;
        if (f >= inflight) {                     /* 先收这个槽上一帧 */
            double g;
            long bad = render_check(&r, slot, frames[slot], 0, frames[slot], t0s[slot], &g);
            printf("  frame=%u slot=%u bad=%ld wall_ms=%.2f fence_ms=%.2f gpu_ms=%.3f\n", frames[slot], slot, bad,
                   (now_ns(CLOCK_MONOTONIC) - t0s[slot]) / 1e6, g_fence_ms, g);
            total += bad;
        }
        if (f < reps) {
            frames[slot] = f + 1;                /* 帧号从 1 开始，0 留给“从没渲染过” */
            t0s[slot] = render_submit(&r, slot, frames[slot], 0);
        }
    }
    render_teardown(&r);
    printf("RESULT render ok=%d bad=%ld\n", total == 0, total);
    if (total) g_fail = 1;
    return total == 0;
}

/* ---------- info ---------- */

static void jstr(const char *s)
{
    putchar('"');
    for (; *s; ++s) { if (*s == '"' || *s == '\\') putchar('\\'); putchar(*s); }
    putchar('"');
}

static void run_info(void)
{
    const VkPhysicalDeviceProperties *p = &props2.properties;
    printf("{\n  \"deviceName\": "); jstr(p->deviceName);
    printf(",\n  \"driver\": \"%s\",\n  \"driverID\": %d,\n  \"driverName\": ", driver_name(drvprops.driverID), drvprops.driverID);
    jstr(drvprops.driverName); printf(",\n  \"driverInfo\": "); jstr(drvprops.driverInfo);
    printf(",\n  \"conformanceVersion\": \"%u.%u.%u.%u\"", drvprops.conformanceVersion.major, drvprops.conformanceVersion.minor,
           drvprops.conformanceVersion.subminor, drvprops.conformanceVersion.patch);
    printf(",\n  \"apiVersion\": \"%u.%u.%u\",\n  \"driverVersion\": %u,\n  \"vendorID\": %u,\n  \"deviceID\": %u,\n  \"deviceType\": %d",
           VK_API_VERSION_MAJOR(p->apiVersion), VK_API_VERSION_MINOR(p->apiVersion), VK_API_VERSION_PATCH(p->apiVersion),
           p->driverVersion, p->vendorID, p->deviceID, p->deviceType);
    printf(",\n  \"limits\": {\"maxImageDimension2D\": %u, \"maxComputeWorkGroupCount\": [%u,%u,%u], \"minStorageBufferOffsetAlignment\": %" PRIu64
           ", \"timestampPeriod\": %g, \"nonCoherentAtomSize\": %" PRIu64 "}",
           p->limits.maxImageDimension2D, p->limits.maxComputeWorkGroupCount[0], p->limits.maxComputeWorkGroupCount[1],
           p->limits.maxComputeWorkGroupCount[2], (uint64_t)p->limits.minStorageBufferOffsetAlignment, p->limits.timestampPeriod,
           (uint64_t)p->limits.nonCoherentAtomSize);
    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, NULL);
    VkQueueFamilyProperties *qf = calloc(nq, sizeof(*qf));
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, qf);
    printf(",\n  \"queueFamilies\": [");
    for (uint32_t i = 0; i < nq; ++i)
        printf("%s{\"flags\": %u, \"count\": %u, \"timestampValidBits\": %u}", i ? ", " : "", qf[i].queueFlags, qf[i].queueCount,
               qf[i].timestampValidBits);
    free(qf);
    printf("],\n  \"memoryHeaps\": [");
    for (uint32_t i = 0; i < memprops.memoryHeapCount; ++i)
        printf("%s{\"size\": %" PRIu64 ", \"flags\": %u}", i ? ", " : "", (uint64_t)memprops.memoryHeaps[i].size, memprops.memoryHeaps[i].flags);
    printf("],\n  \"memoryTypes\": [");
    for (uint32_t i = 0; i < memprops.memoryTypeCount; ++i)
        printf("%s{\"heap\": %u, \"flags\": %u}", i ? ", " : "", memprops.memoryTypes[i].heapIndex, memprops.memoryTypes[i].propertyFlags);
    uint32_t ne = 0;
    vkEnumerateDeviceExtensionProperties(phys, NULL, &ne, NULL);
    VkExtensionProperties *ex = calloc(ne ? ne : 1, sizeof(*ex));
    vkEnumerateDeviceExtensionProperties(phys, NULL, &ne, ex);
    printf("],\n  \"deviceExtensions\": [");
    for (uint32_t i = 0; i < ne; ++i) { printf("%s", i ? ", " : ""); jstr(ex[i].extensionName); }
    free(ex);
    printf("]\n}\n");
}

/* ---------- phases ---------- */

static int run_phases(const char *spec, uint32_t n, uint32_t rounds, uint32_t w, uint32_t h, uint32_t loops)
{
    Compute c;
    Render r;
    compute_setup(&c, n, rounds);
    render_setup(&r, w, h, loops, 1);
    char *s = strdup(spec), *save = NULL;
    uint64_t seq = 0;
    long total = 0;
    for (char *tok = strtok_r(s, ",", &save); tok; tok = strtok_r(NULL, ",", &save)) {
        char *colon = strchr(tok, ':');
        double secs = colon ? atof(colon + 1) : 10;
        if (colon) *colon = 0;
        uint64_t t_start = now_ns(CLOCK_MONOTONIC), t_end = t_start + (uint64_t)(secs * 1e9);
        printf("PHASE %s start mono=%" PRIu64 " real=%" PRIu64 " seconds=%g\n", tok, t_start, now_ns(CLOCK_REALTIME), secs);
        fflush(stdout);
        uint64_t iters = 0;
        long bad = 0;
        double gsum = 0;
        while (now_ns(CLOCK_MONOTONIC) < t_end) {
            double g = 0;
            if (!strcmp(tok, "compute")) {
                bad += compute_once(&c, 0x9E3779B9u * (uint32_t)(seq + 1), 1024, seq, &g);
            } else if (!strcmp(tok, "render")) {
                uint64_t t0 = render_submit(&r, 0, (uint32_t)(seq + 1), 4096);
                bad += render_check(&r, 0, (uint32_t)(seq + 1), 4096, seq, t0, &g);
            } else {
                usleep(100000);
                continue;
            }
            ++seq; ++iters;
            if (g > 0) gsum += g;
        }
        uint64_t t_done = now_ns(CLOCK_MONOTONIC);
        printf("PHASE %s end mono=%" PRIu64 " real=%" PRIu64 " submissions=%" PRIu64 " bad=%ld gpu_ms_sum=%.1f rate=%.1f/s\n", tok, t_done,
               now_ns(CLOCK_REALTIME), iters, bad, gsum, iters / ((t_done - t_start) / 1e9));
        fflush(stdout);
        total += bad;
    }
    free(s);
    render_teardown(&r);
    compute_teardown(&c);
    printf("RESULT phases ok=%d bad=%ld\n", total == 0, total);
    if (total) g_fail = 1;
    return total == 0;
}

/* ---------- main ---------- */

static void usage(void)
{
    fprintf(stderr, "用法：vkgpu-sample info|compute|render|all|phases SPEC [--expect venus|lavapipe|gfxstream|any] "
                    "[--n N] [--rounds R] [--reps K] [--size WxH] [--inflight 1|2] [--loops L] [--log FILE]\n");
    exit(1);
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc < 2) usage();
    const char *cmd = argv[1], *expect = "any", *spec = NULL, *logpath = NULL;
    uint32_t n = 1u << 20, rounds = 16, reps = 8, w = 256, h = 256, inflight = 2, loops = 0;
    int i = 2;
    if (!strcmp(cmd, "phases")) {
        if (argc < 3) usage();
        spec = argv[2];
        i = 3;
    }
    for (; i < argc; i += 2) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (!v) usage();
        if (!strcmp(a, "--expect")) expect = v;
        else if (!strcmp(a, "--n")) n = (uint32_t)strtoul(v, NULL, 0);
        else if (!strcmp(a, "--rounds")) rounds = (uint32_t)strtoul(v, NULL, 0);
        else if (!strcmp(a, "--reps")) reps = (uint32_t)strtoul(v, NULL, 0);
        else if (!strcmp(a, "--size")) { if (sscanf(v, "%ux%u", &w, &h) != 2) usage(); }
        else if (!strcmp(a, "--inflight")) inflight = (uint32_t)strtoul(v, NULL, 0);
        else if (!strcmp(a, "--loops")) loops = (uint32_t)strtoul(v, NULL, 0) & 0x7fffffffu;
        else if (!strcmp(a, "--log")) logpath = v;
        else usage();
    }
    if (inflight < 1 || inflight > 2 || !n || !w || !h) usage();
    if (logpath && !(sublog = fopen(logpath, "w")))
        die("打不开 %s：%s", logpath, strerror(errno));
    if (sublog)
        fprintf(sublog, "# kind seq t_submit_mono_ns t_done_mono_ns gpu_ms bad\n");

    init_vulkan(strcmp(cmd, "info") != 0);
    print_identity(stdout);
    if (!driver_matches(expect)) {
        printf("DRIVER_MISMATCH expect=%s got=%s (%s)\n", expect, driver_name(drvprops.driverID), drvprops.driverName);
        return 3;
    }
    if (!strcmp(cmd, "info")) run_info();
    else if (!strcmp(cmd, "compute")) run_compute(n, rounds, reps);
    else if (!strcmp(cmd, "render")) run_render(w, h, reps, inflight, loops);
    else if (!strcmp(cmd, "all")) { run_compute(n, rounds, reps); run_render(w, h, reps, inflight, loops); }
    else if (!strcmp(cmd, "phases")) run_phases(spec, n, rounds, w, h, loops);
    else usage();
    if (dev) { vkDeviceWaitIdle(dev); vkDestroyCommandPool(dev, cmdpool, NULL); vkDestroyDevice(dev, NULL); }
    vkDestroyInstance(inst, NULL);
    if (sublog) fclose(sublog);
    printf("SUMMARY driver=%s fail=%d\n", driver_name(drvprops.driverID), g_fail);
    return g_fail ? 2 : 0;
}
