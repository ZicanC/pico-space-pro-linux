/* psl_xr_vk.h - the room application's rendering path: a Vulkan session through
 * XR_KHR_vulkan_enable2, one swapchain per eye, and CPU-rendered images copied into the
 * swapchain images. Included by psl-room-app.c when built with -DPSL_ROOM_APP_VULKAN (the
 * program then links against libvulkan). The picture itself comes from psl_roomrender.h. */
#ifndef PSL_XR_VK_H
#define PSL_XR_VK_H

/* psl-room-app.c has already included <vulkan/vulkan.h> and the OpenXR headers with
 * XR_USE_GRAPHICS_API_VULKAN defined. */

#define GFX_MAX_IMAGES 8

struct gfx_eye {
    uint32_t w, h;
    XrSwapchain swapchain;
    uint32_t image_count;
    VkImage images[GFX_MAX_IMAGES];
    VkBuffer staging;
    VkDeviceMemory staging_mem;
    uint8_t *map;               /* w * h * 4, stays mapped */
    uint8_t *rgb;               /* w * h * 3, what the renderer wrote last */
};

struct gfx {
    VkInstance instance;
    VkPhysicalDevice phys;
    VkDevice device;
    uint32_t queue_family;
    VkQueue queue;
    VkCommandPool pool;
    VkCommandBuffer cmd;
    int bgra;
    int64_t format;
    struct gfx_eye eye[2];
    char device_name[256];
};

static void gfx_vk(VkResult r, const char *what)
{
    if (r != VK_SUCCESS)
        die("%s failed: VkResult %d", what, (int)r);
}

/* Vulkan instance and device created through the runtime; fills the session binding. */
static void gfx_init(struct gfx *g, XrInstance inst, XrSystemId system, XrGraphicsBindingVulkan2KHR *binding)
{
    PFN_xrGetVulkanGraphicsRequirements2KHR get_req;
    PFN_xrCreateVulkanInstanceKHR create_instance;
    PFN_xrGetVulkanGraphicsDevice2KHR get_device;
    PFN_xrCreateVulkanDeviceKHR create_device;
    PFN_xrVoidFunction fn;
    resolve(inst, "xrGetVulkanGraphicsRequirements2KHR", &fn, 1); get_req = (PFN_xrGetVulkanGraphicsRequirements2KHR)fn;
    resolve(inst, "xrCreateVulkanInstanceKHR", &fn, 1); create_instance = (PFN_xrCreateVulkanInstanceKHR)fn;
    resolve(inst, "xrGetVulkanGraphicsDevice2KHR", &fn, 1); get_device = (PFN_xrGetVulkanGraphicsDevice2KHR)fn;
    resolve(inst, "xrCreateVulkanDeviceKHR", &fn, 1); create_device = (PFN_xrCreateVulkanDeviceKHR)fn;

    XrGraphicsRequirementsVulkan2KHR req = { .type = XR_TYPE_GRAPHICS_REQUIREMENTS_VULKAN2_KHR };
    CHECK_XR(get_req(inst, system, &req));
    VkResult vr = VK_SUCCESS;
    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .pApplicationName = "psl-room-app",
                              .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    XrVulkanInstanceCreateInfoKHR xici = { .type = XR_TYPE_VULKAN_INSTANCE_CREATE_INFO_KHR, .systemId = system,
                                           .pfnGetInstanceProcAddr = vkGetInstanceProcAddr, .vulkanCreateInfo = &ici };
    CHECK_XR(create_instance(inst, &xici, &g->instance, &vr));
    gfx_vk(vr, "vkCreateInstance (through the runtime)");
    XrVulkanGraphicsDeviceGetInfoKHR gdi = { .type = XR_TYPE_VULKAN_GRAPHICS_DEVICE_GET_INFO_KHR, .systemId = system,
                                             .vulkanInstance = g->instance };
    CHECK_XR(get_device(inst, &gdi, &g->phys));
    VkPhysicalDeviceProperties pdp;
    vkGetPhysicalDeviceProperties(g->phys, &pdp);
    snprintf(g->device_name, sizeof g->device_name, "%s", pdp.deviceName);

    uint32_t qn = 32;
    VkQueueFamilyProperties qf[32];
    vkGetPhysicalDeviceQueueFamilyProperties(g->phys, &qn, qf);
    g->queue_family = UINT32_MAX;
    for (uint32_t i = 0; i < qn && g->queue_family == UINT32_MAX; i++)
        if (qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT)
            g->queue_family = i;
    if (g->queue_family == UINT32_MAX)
        die("no Vulkan graphics queue");
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                    .queueFamilyIndex = g->queue_family, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1,
                               .pQueueCreateInfos = &qci };
    XrVulkanDeviceCreateInfoKHR xdci = { .type = XR_TYPE_VULKAN_DEVICE_CREATE_INFO_KHR, .systemId = system,
                                         .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
                                         .vulkanPhysicalDevice = g->phys, .vulkanCreateInfo = &dci };
    CHECK_XR(create_device(inst, &xdci, &g->device, &vr));
    gfx_vk(vr, "vkCreateDevice (through the runtime)");
    vkGetDeviceQueue(g->device, g->queue_family, 0, &g->queue);
    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                    .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
                                    .queueFamilyIndex = g->queue_family };
    gfx_vk(vkCreateCommandPool(g->device, &cpi, NULL, &g->pool), "vkCreateCommandPool");
    VkCommandBufferAllocateInfo cai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = g->pool,
                                        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    gfx_vk(vkAllocateCommandBuffers(g->device, &cai, &g->cmd), "vkAllocateCommandBuffers");
    *binding = (XrGraphicsBindingVulkan2KHR){ .type = XR_TYPE_GRAPHICS_BINDING_VULKAN2_KHR, .instance = g->instance,
                                              .physicalDevice = g->phys, .device = g->device,
                                              .queueFamilyIndex = g->queue_family, .queueIndex = 0 };
}

static uint32_t gfx_memory_type(struct gfx *g, uint32_t bits, VkMemoryPropertyFlags want)
{
    VkPhysicalDeviceMemoryProperties mp;
    vkGetPhysicalDeviceMemoryProperties(g->phys, &mp);
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want)
            return i;
    die("no host-visible Vulkan memory type");
}

/* One swapchain per eye of w x h pixels, and a staging buffer each. */
static void gfx_swapchains(struct gfx *g, XrSession session, uint32_t w, uint32_t h)
{
    int64_t formats[64];
    uint32_t fn = 0;
    CHECK_XR(xrEnumerateSwapchainFormats_(session, 64, &fn, formats));
    /* sRGB first: the bytes written are then the bytes shown (see compositor/src/psl-xr-bars). */
    static const int64_t wanted[] = { VK_FORMAT_R8G8B8A8_SRGB, VK_FORMAT_B8G8R8A8_SRGB, VK_FORMAT_R8G8B8A8_UNORM,
                                      VK_FORMAT_B8G8R8A8_UNORM };
    for (size_t k = 0; k < 4 && !g->format; k++)
        for (uint32_t i = 0; i < fn && !g->format; i++)
            if (formats[i] == wanted[k])
                g->format = wanted[k];
    if (!g->format)
        die("the runtime offers no 8-bit RGBA / BGRA swapchain format");
    g->bgra = g->format == VK_FORMAT_B8G8R8A8_SRGB || g->format == VK_FORMAT_B8G8R8A8_UNORM;
    for (int i = 0; i < 2; i++) {
        struct gfx_eye *e = &g->eye[i];
        e->w = w;
        e->h = h;
        XrSwapchainCreateInfo sw = { .type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
                                     .usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
                                                   XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT | XR_SWAPCHAIN_USAGE_SAMPLED_BIT,
                                     .format = g->format, .sampleCount = 1, .width = w, .height = h, .faceCount = 1,
                                     .arraySize = 1, .mipCount = 1 };
        CHECK_XR(xrCreateSwapchain_(session, &sw, &e->swapchain));
        XrSwapchainImageVulkan2KHR imgs[GFX_MAX_IMAGES];
        for (int k = 0; k < GFX_MAX_IMAGES; k++)
            imgs[k] = (XrSwapchainImageVulkan2KHR){ .type = XR_TYPE_SWAPCHAIN_IMAGE_VULKAN2_KHR };
        CHECK_XR(xrEnumerateSwapchainImages_(e->swapchain, GFX_MAX_IMAGES, &e->image_count,
                                             (XrSwapchainImageBaseHeader *)imgs));
        for (uint32_t k = 0; k < e->image_count; k++)
            e->images[k] = imgs[k].image;

        const VkDeviceSize size = (VkDeviceSize)w * h * 4;
        VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
                                  .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
        gfx_vk(vkCreateBuffer(g->device, &bi, NULL, &e->staging), "vkCreateBuffer");
        VkMemoryRequirements mr;
        vkGetBufferMemoryRequirements(g->device, e->staging, &mr);
        VkMemoryAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size,
                                    .memoryTypeIndex = gfx_memory_type(g, mr.memoryTypeBits,
                                                                       VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                                                           VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) };
        gfx_vk(vkAllocateMemory(g->device, &ai, NULL, &e->staging_mem), "vkAllocateMemory");
        gfx_vk(vkBindBufferMemory(g->device, e->staging, e->staging_mem, 0), "vkBindBufferMemory");
        void *map = NULL;
        gfx_vk(vkMapMemory(g->device, e->staging_mem, 0, size, 0, &map), "vkMapMemory");
        e->map = map;
        e->rgb = malloc((size_t)w * h * 3);
        if (!e->rgb)
            die("out of memory");
    }
}

static void gfx_barrier(VkCommandBuffer cmd, VkImage image, VkImageLayout from, VkImageLayout to)
{
    VkImageMemoryBarrier b = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = from == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT : 0,
        .dstAccessMask = to == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT
                                                                    : VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT,
        .oldLayout = from, .newLayout = to,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = image, .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 },
    };
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0,
                         NULL, 1, &b);
}

/* Put eye->rgb into the next swapchain image of that eye (acquire, copy, release). */
static void gfx_present_eye(struct gfx *g, struct gfx_eye *e)
{
    const size_t n = (size_t)e->w * e->h;
    for (size_t i = 0; i < n; i++) {
        e->map[4 * i + 0] = e->rgb[3 * i + (g->bgra ? 2 : 0)];
        e->map[4 * i + 1] = e->rgb[3 * i + 1];
        e->map[4 * i + 2] = e->rgb[3 * i + (g->bgra ? 0 : 2)];
        e->map[4 * i + 3] = 255;
    }
    uint32_t idx = 0;
    CHECK_XR(xrAcquireSwapchainImage_(e->swapchain, NULL, &idx));
    XrSwapchainImageWaitInfo wi = { .type = XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO, .timeout = XR_INFINITE_DURATION };
    CHECK_XR(xrWaitSwapchainImage_(e->swapchain, &wi));
    /* XR_KHR_vulkan_enable2: the image is in COLOR_ATTACHMENT_OPTIMAL when acquired and must
     * be back in it when released. */
    gfx_vk(vkResetCommandBuffer(g->cmd, 0), "vkResetCommandBuffer");
    VkCommandBufferBeginInfo bi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                    .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
    gfx_vk(vkBeginCommandBuffer(g->cmd, &bi), "vkBeginCommandBuffer");
    gfx_barrier(g->cmd, e->images[idx], VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
    VkBufferImageCopy region = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
                                 .imageExtent = { e->w, e->h, 1 } };
    vkCmdCopyBufferToImage(g->cmd, e->staging, e->images[idx], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
    gfx_barrier(g->cmd, e->images[idx], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
    gfx_vk(vkEndCommandBuffer(g->cmd), "vkEndCommandBuffer");
    VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &g->cmd };
    gfx_vk(vkQueueSubmit(g->queue, 1, &si, VK_NULL_HANDLE), "vkQueueSubmit");
    gfx_vk(vkQueueWaitIdle(g->queue), "vkQueueWaitIdle");
    CHECK_XR(xrReleaseSwapchainImage_(e->swapchain, NULL));
}

static void gfx_fini(struct gfx *g)
{
    for (int i = 0; i < 2; i++) {
        if (g->eye[i].swapchain)
            xrDestroySwapchain_(g->eye[i].swapchain);
        if (g->eye[i].staging) {
            vkDestroyBuffer(g->device, g->eye[i].staging, NULL);
            vkFreeMemory(g->device, g->eye[i].staging_mem, NULL);
        }
        free(g->eye[i].rgb);
    }
}

static void gfx_destroy_device(struct gfx *g)
{
    if (g->device) {
        vkDestroyCommandPool(g->device, g->pool, NULL);
        vkDestroyDevice(g->device, NULL);
    }
    if (g->instance)
        vkDestroyInstance(g->instance, NULL);
}

#endif /* PSL_XR_VK_H */
