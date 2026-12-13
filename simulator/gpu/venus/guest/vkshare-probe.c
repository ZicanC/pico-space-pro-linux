// SPDX-License-Identifier: MIT
// M5.10 Venus, second round: can two guest *processes* share an image through an opaque fd, the way
// monado-service (allocates and exports the swapchain images) and an OpenXR client such as
// psl-spaced (imports them and writes the pixels) do?
//
//   vkshare-probe [--size N] [--frames K] [--mode copy|clear] [--expect venus|lavapipe|any]
//
// The process forks before touching Vulkan; each side creates its own VkInstance and VkDevice
// (with Venus that is a separate virtio-gpu context, i.e. a separate render-server worker on the host).
//   parent ("service"): N x N R8G8B8A8_UNORM image, VK_IMAGE_TILING_OPTIMAL, colour-attachment|sampled|
//     transfer usage, VkExternalMemoryImageCreateInfo(OPAQUE_FD), dedicated device-local allocation with
//     VkExportMemoryAllocateInfo; vkGetMemoryFdKHR; the fd goes to the child over a socketpair (SCM_RIGHTS).
//   child ("client"): imports the fd into its own image (same create info), then per frame writes a
//     frame-dependent pattern into it (copy: vkCmdCopyBufferToImage from a host-visible buffer, like
//     psl-spaced; clear: vkCmdClearColorImage), releases to VK_QUEUE_FAMILY_EXTERNAL, waits on its fence
//     and tells the parent.
//   parent: acquires from VK_QUEUE_FAMILY_EXTERNAL, copies the image into a host-visible buffer at a
//     non-zero offset (guard words around it), waits, compares every pixel with the expected pattern.
// Exit 0 = every frame matches; 2 = wrong pixels; 3 = driver is not the expected one; 4 = export/import
// not supported (first failing call printed); 1 = other failure.
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#define CHECK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { printf("[%s] FAIL %s = %d (line %d)\n", who, #call, r_, __LINE__); exit(1); } } while (0)
#define UNSUP(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { printf("[%s] UNSUPPORTED %s = %d (line %d)\n", who, #call, r_, __LINE__); exit(4); } } while (0)

static const char *who = "parent";
static void peer_gone(void);
static uint32_t N = 1024, FRAMES = 8;
static int mode_clear = 0;
static const char *expect = "any";

static VkInstance inst;
static VkPhysicalDevice phys;
static VkDevice dev;
static VkQueue q;
static uint32_t qfam;
static VkCommandPool pool;
static VkCommandBuffer cb;
static VkFence fence;
static VkPhysicalDeviceMemoryProperties mp;
static VkImage img;
static VkDeviceMemory img_mem;

static double now_ms(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

static uint32_t pick_type(uint32_t bits, VkMemoryPropertyFlags want) {
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want) return i;
    printf("[%s] FAIL no memory type bits=0x%x want=0x%x\n", who, bits, want);
    exit(1);
}

static uint32_t pattern(uint32_t x, uint32_t y, uint32_t f) {
    uint32_t r = (x * 3u + f * 17u) & 0xff, g = (y * 5u + f * 29u) & 0xff, b = (x ^ y ^ (f * 7u)) & 0xff;
    return r | g << 8 | b << 16 | (uint32_t)(0x80 + f) << 24;
}

static void init_vulkan(void) {
    VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "vkshare-probe",
                            .apiVersion = VK_API_VERSION_1_1};
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &ai};
    CHECK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t np = 1;
    VkResult r = vkEnumeratePhysicalDevices(inst, &np, &phys);
    if ((r != VK_SUCCESS && r != VK_INCOMPLETE) || !np) { printf("[%s] FAIL no physical device\n", who); exit(1); }
    VkPhysicalDeviceDriverProperties drv = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES};
    VkPhysicalDeviceProperties2 p2 = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &drv};
    vkGetPhysicalDeviceProperties2(phys, &p2);
    printf("[%s] pid=%d device=\"%s\" driverID=%d driver=\"%s\" info=\"%s\"\n", who, (int)getpid(),
           p2.properties.deviceName, drv.driverID, drv.driverName, drv.driverInfo);
    int ok = !strcmp(expect, "any") ||
             (!strcmp(expect, "venus") && drv.driverID == VK_DRIVER_ID_MESA_VENUS) ||
             (!strcmp(expect, "lavapipe") && drv.driverID == VK_DRIVER_ID_MESA_LLVMPIPE);
    if (!ok) { printf("[%s] FAIL driver is not %s\n", who, expect); exit(3); }

    uint32_t ne = 0;
    vkEnumerateDeviceExtensionProperties(phys, NULL, &ne, NULL);
    VkExtensionProperties *ext = calloc(ne, sizeof(*ext));
    vkEnumerateDeviceExtensionProperties(phys, NULL, &ne, ext);
    int has_fd = 0, has_dmabuf = 0;
    for (uint32_t i = 0; i < ne; i++) {
        has_fd |= !strcmp(ext[i].extensionName, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME);
        has_dmabuf |= !strcmp(ext[i].extensionName, VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME);
    }
    free(ext);
    printf("[%s] VK_KHR_external_memory_fd=%d VK_EXT_external_memory_dma_buf=%d\n", who, has_fd, has_dmabuf);
    if (!has_fd) { printf("[%s] UNSUPPORTED VK_KHR_external_memory_fd missing\n", who); exit(4); }

    uint32_t nq = 0;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, NULL);
    VkQueueFamilyProperties qp[16];
    if (nq > 16) nq = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(phys, &nq, qp);
    for (qfam = 0; qfam < nq && !(qp[qfam].queueFlags & VK_QUEUE_GRAPHICS_BIT); qfam++) {}
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = qfam,
                                   .queueCount = 1, .pQueuePriorities = &prio};
    const char *exts[] = {VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME};
    VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1,
                             .pQueueCreateInfos = &qci, .enabledExtensionCount = 1, .ppEnabledExtensionNames = exts};
    UNSUP(vkCreateDevice(phys, &di, NULL, &dev));
    vkGetDeviceQueue(dev, qfam, 0, &q);
    vkGetPhysicalDeviceMemoryProperties(phys, &mp);
    VkCommandPoolCreateInfo pci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                   .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = qfam};
    CHECK(vkCreateCommandPool(dev, &pci, NULL, &pool));
    VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = pool,
                                       .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    CHECK(vkAllocateCommandBuffers(dev, &cai, &cb));
    VkFenceCreateInfo fci = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(vkCreateFence(dev, &fci, NULL, &fence));
}

static void create_image(void) {
    const VkImageUsageFlags usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT |
                                    VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT;
    VkPhysicalDeviceExternalImageFormatInfo efi = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
                                                   .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT};
    VkPhysicalDeviceImageFormatInfo2 fi = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, .pNext = &efi,
                                           .format = VK_FORMAT_R8G8B8A8_UNORM, .type = VK_IMAGE_TYPE_2D,
                                           .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = usage};
    VkExternalImageFormatProperties efp = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES};
    VkImageFormatProperties2 fp = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, .pNext = &efp};
    UNSUP(vkGetPhysicalDeviceImageFormatProperties2(phys, &fi, &fp));
    const VkExternalMemoryProperties *em = &efp.externalMemoryProperties;
    printf("[%s] external image props: features=0x%x compatible=0x%x exportFrom=0x%x maxExtent=%ux%u layers=%u\n", who,
           em->externalMemoryFeatures, em->compatibleHandleTypes, em->exportFromImportedHandleTypes,
           fp.imageFormatProperties.maxExtent.width, fp.imageFormatProperties.maxExtent.height,
           fp.imageFormatProperties.maxArrayLayers);
    VkExternalMemoryFeatureFlags need = VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT | VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT;
    if ((em->externalMemoryFeatures & need) != need) { printf("[%s] UNSUPPORTED not exportable+importable\n", who); exit(4); }

    VkExternalMemoryImageCreateInfo eci = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
                                           .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT};
    VkImageCreateInfo ii = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = &eci, .imageType = VK_IMAGE_TYPE_2D,
                            .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = {N, N, 1}, .mipLevels = 1, .arrayLayers = 1,
                            .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = usage,
                            .sharingMode = VK_SHARING_MODE_EXCLUSIVE, .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED};
    UNSUP(vkCreateImage(dev, &ii, NULL, &img));
}

static void bind_image(VkDeviceMemory m) { CHECK(vkBindImageMemory(dev, img, m, 0)); img_mem = m; }

static void mem_reqs(VkMemoryRequirements *r, VkMemoryDedicatedRequirements *d) {
    *d = (VkMemoryDedicatedRequirements){.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_REQUIREMENTS};
    VkMemoryRequirements2 r2 = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2, .pNext = d};
    VkImageMemoryRequirementsInfo2 ri = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_REQUIREMENTS_INFO_2, .image = img};
    vkGetImageMemoryRequirements2(dev, &ri, &r2);
    *r = r2.memoryRequirements;
    printf("[%s] image reqs size=%llu align=%llu types=0x%x dedicated prefers=%u requires=%u\n", who,
           (unsigned long long)r->size, (unsigned long long)r->alignment, r->memoryTypeBits,
           d->prefersDedicatedAllocation, d->requiresDedicatedAllocation);
}

typedef struct { VkBuffer buf; VkDeviceMemory mem; uint8_t *map; } HostBuf;

static HostBuf host_buffer(VkDeviceSize size, VkBufferUsageFlags usage) {
    HostBuf h;
    VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = usage};
    CHECK(vkCreateBuffer(dev, &bi, NULL, &h.buf));
    VkMemoryRequirements r;
    vkGetBufferMemoryRequirements(dev, h.buf, &r);
    VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = r.size,
                               .memoryTypeIndex = pick_type(r.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                                                               VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)};
    CHECK(vkAllocateMemory(dev, &ai, NULL, &h.mem));
    CHECK(vkBindBufferMemory(dev, h.buf, h.mem, 0));
    CHECK(vkMapMemory(dev, h.mem, 0, VK_WHOLE_SIZE, 0, (void **)&h.map));
    return h;
}

static void barrier(VkImageLayout from, VkImageLayout to, uint32_t src_q, uint32_t dst_q, VkAccessFlags sa,
                    VkAccessFlags da) {
    VkImageMemoryBarrier b = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .srcAccessMask = sa, .dstAccessMask = da,
                              .oldLayout = from, .newLayout = to, .srcQueueFamilyIndex = src_q,
                              .dstQueueFamilyIndex = dst_q, .image = img,
                              .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0,
                         NULL, 1, &b);
}

static void begin(void) {
    CHECK(vkResetCommandBuffer(cb, 0));
    VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                   .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    CHECK(vkBeginCommandBuffer(cb, &bi));
}

static double submit_wait(void) {
    CHECK(vkEndCommandBuffer(cb));
    VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb};
    double t0 = now_ms();
    CHECK(vkQueueSubmit(q, 1, &si, fence));
    CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 10ull * 1000 * 1000 * 1000));
    CHECK(vkResetFences(dev, 1, &fence));
    return now_ms() - t0;
}

static void send_fd(int sock, int fd, uint64_t size) {
    char cbuf[CMSG_SPACE(sizeof(int))] = {0};
    struct iovec io = {.iov_base = &size, .iov_len = sizeof(size)};
    struct msghdr m = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = cbuf, .msg_controllen = sizeof(cbuf)};
    struct cmsghdr *c = CMSG_FIRSTHDR(&m);
    c->cmsg_level = SOL_SOCKET; c->cmsg_type = SCM_RIGHTS; c->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(c), &fd, sizeof(int));
    if (sendmsg(sock, &m, 0) != sizeof(size)) peer_gone();
}

static int recv_fd(int sock, uint64_t *size) {
    char cbuf[CMSG_SPACE(sizeof(int))] = {0};
    struct iovec io = {.iov_base = size, .iov_len = sizeof(*size)};
    struct msghdr m = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = cbuf, .msg_controllen = sizeof(cbuf)};
    if (recvmsg(sock, &m, 0) != sizeof(*size)) return -1;
    struct cmsghdr *c = CMSG_FIRSTHDR(&m);
    if (!c || c->cmsg_type != SCM_RIGHTS) return -1;
    int fd; memcpy(&fd, CMSG_DATA(c), sizeof(int));
    return fd;
}

// In the parent: the child's pid. When the child stops early (for instance exit 4 because the import is not
// supported), the parent sees the socket close; it then reports the child's own exit code, not "peer gone".
static pid_t peer_pid;
static void peer_gone(void) {
    if (peer_pid > 0) {
        int st = 0;
        if (waitpid(peer_pid, &st, 0) == peer_pid && WIFEXITED(st) && WEXITSTATUS(st)) {
            printf("[%s] child exited %d\n", who, WEXITSTATUS(st));
            exit(WEXITSTATUS(st));
        }
    }
    printf("[%s] FAIL peer gone\n", who);
    exit(1);
}
static void xread(int s, void *p, size_t n) { if (read(s, p, n) != (ssize_t)n) peer_gone(); }
static void xwrite(int s, const void *p, size_t n) { if (write(s, p, n) != (ssize_t)n) peer_gone(); }

static int child(int sock) {
    who = "child";
    init_vulkan();
    create_image();
    VkMemoryRequirements r; VkMemoryDedicatedRequirements d;
    mem_reqs(&r, &d);
    uint64_t size = 0;
    int fd = recv_fd(sock, &size);
    if (fd < 0) { printf("[child] FAIL no fd\n"); return 1; }
    VkImportMemoryFdInfoKHR imp = {.sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR,
                                   .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT, .fd = fd};
    VkMemoryDedicatedAllocateInfo ded = {.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .pNext = &imp, .image = img};
    VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &ded, .allocationSize = size,
                               .memoryTypeIndex = pick_type(r.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)};
    VkDeviceMemory m;
    UNSUP(vkAllocateMemory(dev, &ai, NULL, &m));
    bind_image(m);
    printf("[child] imported fd %d size=%llu type=%u\n", fd, (unsigned long long)size, ai.memoryTypeIndex);
    HostBuf up = host_buffer((VkDeviceSize)N * N * 4, VK_BUFFER_USAGE_TRANSFER_SRC_BIT);
    for (uint32_t f = 0; f < FRAMES; f++) {
        uint32_t *px = (uint32_t *)up.map;
        for (uint32_t y = 0; y < N; y++)
            for (uint32_t x = 0; x < N; x++) px[y * N + x] = pattern(x, y, f);
        begin();
        barrier(VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_QUEUE_FAMILY_IGNORED,
                VK_QUEUE_FAMILY_IGNORED, 0, VK_ACCESS_TRANSFER_WRITE_BIT);
        if (mode_clear) {
            uint32_t v = pattern(0, 0, f);
            VkClearColorValue cv = {.float32 = {(v & 0xff) / 255.0f, ((v >> 8) & 0xff) / 255.0f,
                                                ((v >> 16) & 0xff) / 255.0f, (v >> 24) / 255.0f}};
            VkImageSubresourceRange rr = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
            vkCmdClearColorImage(cb, img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &cv, 1, &rr);
        } else {
            VkBufferImageCopy c = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {N, N, 1}};
            vkCmdCopyBufferToImage(cb, up.buf, img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &c);
        }
        barrier(VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_GENERAL, qfam, VK_QUEUE_FAMILY_EXTERNAL,
                VK_ACCESS_TRANSFER_WRITE_BIT, 0);
        double ms = submit_wait();
        printf("[child] frame %u written (%.2f ms)\n", f, ms);
        xwrite(sock, &f, sizeof(f));
        uint32_t ack; xread(sock, &ack, sizeof(ack));
    }
    return 0;
}

int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--size") && i + 1 < argc) N = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--frames") && i + 1 < argc) FRAMES = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--mode") && i + 1 < argc) mode_clear = !strcmp(argv[++i], "clear");
        else if (!strcmp(argv[i], "--expect") && i + 1 < argc) expect = argv[++i];
        else { fprintf(stderr, "usage: %s [--size N] [--frames K] [--mode copy|clear] [--expect venus|lavapipe|any]\n", argv[0]); return 1; }
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);                    // a peer that stopped early shows up as a failed write, see peer_gone()
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv)) { perror("socketpair"); return 1; }
    pid_t pid = fork();
    if (pid < 0) { perror("fork"); return 1; }
    if (pid == 0) { close(sv[0]); _exit(child(sv[1])); }
    peer_pid = pid;
    close(sv[1]);
    int sock = sv[0];

    init_vulkan();
    create_image();
    VkMemoryRequirements r; VkMemoryDedicatedRequirements d;
    mem_reqs(&r, &d);
    VkExportMemoryAllocateInfo exp = {.sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
                                      .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT};
    VkMemoryDedicatedAllocateInfo ded = {.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .pNext = &exp, .image = img};
    VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &ded, .allocationSize = r.size,
                               .memoryTypeIndex = pick_type(r.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)};
    VkDeviceMemory m;
    UNSUP(vkAllocateMemory(dev, &ai, NULL, &m));
    bind_image(m);
    PFN_vkGetMemoryFdKHR get_fd = (PFN_vkGetMemoryFdKHR)vkGetDeviceProcAddr(dev, "vkGetMemoryFdKHR");
    VkMemoryGetFdInfoKHR gi = {.sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, .memory = m,
                               .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT};
    int fd = -1;
    UNSUP(get_fd(dev, &gi, &fd));
    printf("[parent] exported fd %d size=%llu type=%u\n", fd, (unsigned long long)r.size, ai.memoryTypeIndex);
    send_fd(sock, fd, r.size);
    close(fd);

    const VkDeviceSize off = 4096, guard = 256;
    const VkDeviceSize bytes = (VkDeviceSize)N * N * 4;
    HostBuf rb = host_buffer(off + bytes + guard, VK_BUFFER_USAGE_TRANSFER_DST_BIT);
    int bad_frames = 0;
    for (uint32_t f = 0; f < FRAMES; f++) {
        uint32_t got_f;
        xread(sock, &got_f, sizeof(got_f));
        memset(rb.map, 0xa5, off + bytes + guard);
        begin();
        barrier(VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_QUEUE_FAMILY_EXTERNAL, qfam, 0,
                VK_ACCESS_TRANSFER_READ_BIT);
        VkBufferImageCopy c = {.bufferOffset = off, .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                               .imageExtent = {N, N, 1}};
        vkCmdCopyImageToBuffer(cb, img, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, rb.buf, 1, &c);
        double ms = submit_wait();
        const uint32_t *px = (const uint32_t *)(rb.map + off);
        uint64_t bad = 0, first = UINT64_MAX;
        for (uint32_t y = 0; y < N; y++)
            for (uint32_t x = 0; x < N; x++) {
                uint32_t want = mode_clear ? pattern(0, 0, f) : pattern(x, y, f);
                if (px[y * N + x] != want) { if (first == UINT64_MAX) first = (uint64_t)y * N + x; bad++; }
            }
        int guard_ok = 1;
        for (VkDeviceSize i = 0; i < off; i++) guard_ok &= rb.map[i] == 0xa5;
        for (VkDeviceSize i = 0; i < guard; i++) guard_ok &= rb.map[off + bytes + i] == 0xa5;
        if (bad || !guard_ok) {
            bad_frames++;
            printf("[parent] frame %u: %llu wrong pixels, guard %s", f, (unsigned long long)bad, guard_ok ? "ok" : "BROKEN");
            if (first != UINT64_MAX)
                printf(", first at (%llu,%llu) got 0x%08x want 0x%08x", (unsigned long long)(first % N),
                       (unsigned long long)(first / N), px[first],
                       mode_clear ? pattern(0, 0, f) : pattern((uint32_t)(first % N), (uint32_t)(first / N), f));
            printf(" (%.2f ms)\n", ms);
        } else {
            printf("[parent] frame %u: all %u x %u pixels match (%.2f ms)\n", f, N, N, ms);
        }
        xwrite(sock, &f, sizeof(f));
    }
    int st = 0;
    waitpid(pid, &st, 0);
    int crc = WIFEXITED(st) ? WEXITSTATUS(st) : 1;
    if (crc) { printf("[parent] child exited %d\n", crc); return crc; }
    printf("RESULT %s frames=%u bad_frames=%d size=%u mode=%s\n", bad_frames ? "FAIL" : "PASS", FRAMES, bad_frames, N,
           mode_clear ? "clear" : "copy");
    return bad_frames ? 2 : 0;
}
