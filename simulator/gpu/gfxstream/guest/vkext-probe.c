// SPDX-License-Identifier: MIT
// M5.10.5 probe: can a guest Vulkan driver share image memory between two VkDevices through an fd,
// the way Monado's service and its OpenXR clients share swapchain images?
//
//   vkext-probe opaque|dmabuf [--size N] [--frames K]
//
// Device A creates an N x N R8G8B8A8_UNORM image with VkExternalMemoryImageCreateInfo(handle type),
// a dedicated allocation with VkExportMemoryAllocateInfo, and exports it (vkGetMemoryFdKHR).
// Device B (a second VkDevice on the same physical device, standing in for the other process)
// imports the fd into its own image. Per frame: A clears the image to a frame-dependent colour,
// waits on its fence; B copies the image into a host-visible buffer at a non-zero offset, waits,
// and the CPU compares every pixel. Exit 0 = all frames match; 2 = wrong pixels; 4 = the export or
// import step is not supported (first failing call printed); 1 = other Vulkan failure.
// Ownership transfer uses VK_QUEUE_FAMILY_EXTERNAL; sync is fence + CPU wait (no external sync).
#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <vulkan/vulkan.h>

#define CHECK(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { printf("FAIL %s = %d (line %d)\n", #call, r_, __LINE__); exit(1); } } while (0)
#define UNSUP(call) do { VkResult r_ = (call); if (r_ != VK_SUCCESS) { printf("UNSUPPORTED %s = %d (line %d)\n", #call, r_, __LINE__); exit(4); } } while (0)

typedef struct {
    VkDevice dev;
    VkQueue q;
    VkCommandPool pool;
    VkCommandBuffer cb;
    VkFence fence;
} Dev;

static VkInstance inst;
static VkPhysicalDevice phys;
static uint32_t qfam;
static VkPhysicalDeviceMemoryProperties mp;
static VkExternalMemoryHandleTypeFlagBits htype;
static PFN_vkGetMemoryFdKHR pGetMemoryFd;
static PFN_vkGetMemoryFdPropertiesKHR pGetMemoryFdProps;

static uint32_t memtype(uint32_t bits, VkMemoryPropertyFlags want)
{
    for (uint32_t i = 0; i < mp.memoryTypeCount; ++i)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want)
            return i;
    printf("FAIL no memory type bits=0x%x want=0x%x\n", bits, want);
    exit(1);
}

static void dev_create(Dev *d)
{
    const char *exts[] = { VK_KHR_EXTERNAL_MEMORY_EXTENSION_NAME, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,
                           VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME, VK_KHR_DEDICATED_ALLOCATION_EXTENSION_NAME,
                           VK_KHR_GET_MEMORY_REQUIREMENTS_2_EXTENSION_NAME };
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qi = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueFamilyIndex = qfam,
                                   .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo di = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi,
                              .enabledExtensionCount = 5, .ppEnabledExtensionNames = exts };
    CHECK(vkCreateDevice(phys, &di, NULL, &d->dev));
    vkGetDeviceQueue(d->dev, qfam, 0, &d->q);
    VkCommandPoolCreateInfo pi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                   .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = qfam };
    CHECK(vkCreateCommandPool(d->dev, &pi, NULL, &d->pool));
    VkCommandBufferAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = d->pool,
                                       .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    CHECK(vkAllocateCommandBuffers(d->dev, &ai, &d->cb));
    VkFenceCreateInfo fi = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    CHECK(vkCreateFence(d->dev, &fi, NULL, &d->fence));
}

static VkImage ext_image(Dev *d, uint32_t n)
{
    VkExternalMemoryImageCreateInfo ei = { .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, .handleTypes = htype };
    VkImageCreateInfo ii = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = &ei, .imageType = VK_IMAGE_TYPE_2D,
                             .format = VK_FORMAT_R8G8B8A8_UNORM, .extent = { n, n, 1 }, .mipLevels = 1, .arrayLayers = 1,
                             .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
                             .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT |
                                      VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT,
                             .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED };
    VkImage img;
    UNSUP(vkCreateImage(d->dev, &ii, NULL, &img));
    return img;
}

static void submit_wait(Dev *d)
{
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &d->cb };
    CHECK(vkQueueSubmit(d->q, 1, &si, d->fence));
    CHECK(vkWaitForFences(d->dev, 1, &d->fence, VK_TRUE, 10ull * 1000000000ull));
    CHECK(vkResetFences(d->dev, 1, &d->fence));
}

static void barrier(VkCommandBuffer cb, VkImage img, VkImageLayout from, VkImageLayout to, uint32_t srcq, uint32_t dstq,
                    VkAccessFlags sa, VkAccessFlags da)
{
    VkImageMemoryBarrier b = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, .srcAccessMask = sa, .dstAccessMask = da,
                               .oldLayout = from, .newLayout = to, .srcQueueFamilyIndex = srcq, .dstQueueFamilyIndex = dstq,
                               .image = img, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
    vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0, NULL, 1, &b);
}

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: vkext-probe opaque|dmabuf [--size N] [--frames K]\n"); return 1; }
    htype = !strcmp(argv[1], "dmabuf") ? VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT : VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
    uint32_t n = 512, frames = 8;
    for (int i = 2; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--size")) n = (uint32_t)atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--frames")) frames = (uint32_t)atoi(argv[i + 1]);
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "vkext-probe", .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    CHECK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t np = 1;
    vkEnumeratePhysicalDevices(inst, &np, &phys);
    if (!np) { printf("FAIL no physical device\n"); return 1; }
    VkPhysicalDeviceDriverProperties drv = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES };
    VkPhysicalDeviceProperties2 p2 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &drv };
    vkGetPhysicalDeviceProperties2(phys, &p2);
    printf("DEVICE name=\"%s\" driverID=%d driverName=\"%s\" handle=%s size=%u frames=%u\n", p2.properties.deviceName,
           drv.driverID, drv.driverName, argv[1], n, frames);
    vkGetPhysicalDeviceMemoryProperties(phys, &mp);
    qfam = 0;

    // What the driver claims for this handle type on this image.
    VkPhysicalDeviceExternalImageFormatInfo efi = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO, .handleType = htype };
    VkPhysicalDeviceImageFormatInfo2 fi2 = { .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, .pNext = &efi,
                                             .format = VK_FORMAT_R8G8B8A8_UNORM, .type = VK_IMAGE_TYPE_2D, .tiling = VK_IMAGE_TILING_OPTIMAL,
                                             .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT |
                                                      VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT };
    VkExternalImageFormatProperties eip = { .sType = VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES };
    VkImageFormatProperties2 ip2 = { .sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, .pNext = &eip };
    VkResult fr = vkGetPhysicalDeviceImageFormatProperties2(phys, &fi2, &ip2);
    VkExternalMemoryFeatureFlags ef = eip.externalMemoryProperties.externalMemoryFeatures;
    printf("CLAIM result=%d exportable=%d importable=%d dedicated_only=%d\n", fr,
           !!(ef & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT), !!(ef & VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT),
           !!(ef & VK_EXTERNAL_MEMORY_FEATURE_DEDICATED_ONLY_BIT));

    Dev A, B;
    dev_create(&A);
    dev_create(&B);
    pGetMemoryFd = (PFN_vkGetMemoryFdKHR)vkGetDeviceProcAddr(A.dev, "vkGetMemoryFdKHR");
    pGetMemoryFdProps = (PFN_vkGetMemoryFdPropertiesKHR)vkGetDeviceProcAddr(B.dev, "vkGetMemoryFdPropertiesKHR");

    // A: exportable image + dedicated allocation
    VkImage ia = ext_image(&A, n);
    VkMemoryRequirements mr;
    vkGetImageMemoryRequirements(A.dev, ia, &mr);
    VkMemoryDedicatedAllocateInfo dai = { .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = ia };
    VkExportMemoryAllocateInfo xai = { .sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO, .pNext = &dai, .handleTypes = htype };
    VkMemoryAllocateInfo mai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &xai, .allocationSize = mr.size,
                                 .memoryTypeIndex = memtype(mr.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT) };
    VkDeviceMemory ma;
    UNSUP(vkAllocateMemory(A.dev, &mai, NULL, &ma));
    CHECK(vkBindImageMemory(A.dev, ia, ma, 0));
    VkMemoryGetFdInfoKHR gfi = { .sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, .memory = ma, .handleType = htype };
    int fd = -1;
    UNSUP(pGetMemoryFd(A.dev, &gfi, &fd));
    printf("EXPORT ok fd=%d size=%llu\n", fd, (unsigned long long)mr.size);

    // B: import into its own image
    VkImage ib = ext_image(&B, n);
    VkMemoryRequirements mrb;
    vkGetImageMemoryRequirements(B.dev, ib, &mrb);
    uint32_t bits = mrb.memoryTypeBits;
    if (htype == VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT && pGetMemoryFdProps) {
        VkMemoryFdPropertiesKHR fp = { .sType = VK_STRUCTURE_TYPE_MEMORY_FD_PROPERTIES_KHR };
        if (pGetMemoryFdProps(B.dev, htype, fd, &fp) == VK_SUCCESS && fp.memoryTypeBits)
            bits &= fp.memoryTypeBits;
    }
    VkMemoryDedicatedAllocateInfo daib = { .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = ib };
    VkImportMemoryFdInfoKHR imp = { .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR, .pNext = &daib, .handleType = htype, .fd = fd };
    VkMemoryAllocateInfo maib = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &imp, .allocationSize = mrb.size,
                                  .memoryTypeIndex = memtype(bits ? bits : mrb.memoryTypeBits, 0) };
    VkDeviceMemory mb;
    UNSUP(vkAllocateMemory(B.dev, &maib, NULL, &mb));
    CHECK(vkBindImageMemory(B.dev, ib, mb, 0));
    printf("IMPORT ok\n");

    // B: host-visible readback buffer, copy target at a non-zero offset
    const VkDeviceSize off = 4096, sz = (VkDeviceSize)n * n * 4;
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = off + sz, .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT };
    VkBuffer rb;
    CHECK(vkCreateBuffer(B.dev, &bi, NULL, &rb));
    VkMemoryRequirements rr;
    vkGetBufferMemoryRequirements(B.dev, rb, &rr);
    VkMemoryAllocateInfo rai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = rr.size,
                                 .memoryTypeIndex = memtype(rr.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) };
    VkDeviceMemory rm;
    CHECK(vkAllocateMemory(B.dev, &rai, NULL, &rm));
    CHECK(vkBindBufferMemory(B.dev, rb, rm, 0));
    uint8_t *map;
    CHECK(vkMapMemory(B.dev, rm, 0, VK_WHOLE_SIZE, 0, (void **)&map));

    long badtotal = 0;
    for (uint32_t f = 1; f <= frames; ++f) {
        uint8_t want[4] = { (uint8_t)(f * 37), (uint8_t)(255 - f * 11), (uint8_t)(f * 5 + 3), 255 };
        // A: clear, release to external
        VkCommandBufferBeginInfo cbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
        CHECK(vkBeginCommandBuffer(A.cb, &cbi));
        barrier(A.cb, ia, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_QUEUE_FAMILY_IGNORED, VK_QUEUE_FAMILY_IGNORED,
                0, VK_ACCESS_TRANSFER_WRITE_BIT);
        VkClearColorValue cc = { .float32 = { want[0] / 255.0f, want[1] / 255.0f, want[2] / 255.0f, 1.0f } };
        VkImageSubresourceRange rng = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 };
        vkCmdClearColorImage(A.cb, ia, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &cc, 1, &rng);
        barrier(A.cb, ia, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_GENERAL, qfam, VK_QUEUE_FAMILY_EXTERNAL,
                VK_ACCESS_TRANSFER_WRITE_BIT, 0);
        CHECK(vkEndCommandBuffer(A.cb));
        submit_wait(&A);
        // B: acquire from external, copy to buffer
        memset(map, 0x5a, off + sz);
        CHECK(vkBeginCommandBuffer(B.cb, &cbi));
        barrier(B.cb, ib, VK_IMAGE_LAYOUT_GENERAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_QUEUE_FAMILY_EXTERNAL, qfam,
                0, VK_ACCESS_TRANSFER_READ_BIT);
        VkBufferImageCopy bic = { .bufferOffset = off, .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 }, .imageExtent = { n, n, 1 } };
        vkCmdCopyImageToBuffer(B.cb, ib, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, rb, 1, &bic);
        VkBufferMemoryBarrier hb = { .sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                                     .dstAccessMask = VK_ACCESS_HOST_READ_BIT, .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                     .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .buffer = rb, .size = VK_WHOLE_SIZE };
        vkCmdPipelineBarrier(B.cb, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 0, NULL, 1, &hb, 0, NULL);
        CHECK(vkEndCommandBuffer(B.cb));
        submit_wait(&B);
        long bad = 0;
        size_t first = (size_t)-1;
        for (size_t i = 0; i < (size_t)n * n; ++i) {
            const uint8_t *p = map + off + i * 4;
            if (memcmp(p, want, 4)) { if (first == (size_t)-1) first = i; ++bad; }
        }
        for (VkDeviceSize i = 0; i < off; ++i) bad += map[i] != 0x5a;
        printf("frame=%u want=%02x%02x%02x%02x bad=%ld", f, want[0], want[1], want[2], want[3], bad);
        if (first != (size_t)-1) {
            const uint8_t *p = map + off + first * 4;
            printf(" first_bad=%zu got=%02x%02x%02x%02x", first, p[0], p[1], p[2], p[3]);
        }
        printf("\n");
        badtotal += bad;
    }
    printf("RESULT ext-%s ok=%d bad=%ld\n", argv[1], badtotal == 0, badtotal);
    return badtotal ? 2 : 0;
}
