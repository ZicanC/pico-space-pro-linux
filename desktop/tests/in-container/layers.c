// SPDX-License-Identifier: BSL-1.0
/*
 * layers - shows scenes made of OpenXR composition layers, so that a picture of what the runtime makes of them can be compared
 * with what the specification says (layers.py writes the scenes and compares, container-layers.sh runs both).
 *
 *     layers SCENES        SCENES is a text of these lines:
 *
 *     image <w> <h> <file>                          raw RGBA, numbered from 0; what is in it is taken as sRGB
 *     scene <name>
 *     quad|cylinder|equirect2|projection <image> <opaque|premultiplied|straight> <plain | scaled r g b a  r g b a>
 *           <x y z  qx qy qz qw> <what the kind needs, see layer_read()>
 *
 * Everything is in VIEW space. A scene is submitted until a line comes on stdin; "SHOWN <name>" is printed when its third
 * frame has been submitted. The first line that is printed are the views, as JSON.
 */
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <poll.h>
#include <unistd.h>

#include <vulkan/vulkan.h>
#define XR_USE_GRAPHICS_API_VULKAN
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>

#define MAX 32

struct image
{
	uint32_t w, h;
	XrSwapchain chain;
};

struct layer
{
	union
	{
		XrCompositionLayerBaseHeader base;
		XrCompositionLayerQuad quad;
		XrCompositionLayerCylinderKHR cylinder;
		XrCompositionLayerEquirect2KHR equirect2;
		XrCompositionLayerProjection projection;
	};
	XrCompositionLayerProjectionView eyes[2];
	XrCompositionLayerColorScaleBiasKHR color;
};

struct scene
{
	char name[64];
	struct layer layers[MAX];
	int n;
};

static XrInstance xr;
static XrSession session;
static XrSpace space;
static VkPhysicalDevice phys;
static VkDevice dev;
static VkQueue queue;
static VkCommandBuffer cmd;
static struct image images[MAX];
static struct scene scenes[MAX];
static int nimages, nscenes;

static void
fail(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	fputs("layers: ", stderr);
	vfprintf(stderr, fmt, ap);
	fputc('\n', stderr);
	va_end(ap);
	exit(1);
}

#define XR(call)                                                                                                       \
	do {                                                                                                               \
		XrResult r_ = call;                                                                                            \
		if (XR_FAILED(r_)) {                                                                                           \
			fail("%s: %d", #call, (int)r_);                                                                            \
		}                                                                                                              \
	} while (0)
#define VK(call)                                                                                                       \
	do {                                                                                                               \
		VkResult r_ = call;                                                                                            \
		if (r_ != VK_SUCCESS) {                                                                                        \
			fail("%s: %d", #call, (int)r_);                                                                            \
		}                                                                                                              \
	} while (0)
#define XR_FN(name)                                                                                                    \
	PFN_##name name = NULL;                                                                                            \
	XR(xrGetInstanceProcAddr(xr, #name, (PFN_xrVoidFunction *)&name))

static void
start(void)
{
	const char *exts[] = {XR_KHR_VULKAN_ENABLE2_EXTENSION_NAME, XR_KHR_COMPOSITION_LAYER_EQUIRECT2_EXTENSION_NAME,
	                      XR_KHR_COMPOSITION_LAYER_CYLINDER_EXTENSION_NAME, XR_KHR_COMPOSITION_LAYER_COLOR_SCALE_BIAS_EXTENSION_NAME};
	XrInstanceCreateInfo ii = {.type = XR_TYPE_INSTANCE_CREATE_INFO,
	                           .applicationInfo = {.applicationName = "layers", .apiVersion = XR_MAKE_VERSION(1, 0, 0)},
	                           .enabledExtensionCount = 4,
	                           .enabledExtensionNames = exts};
	XR(xrCreateInstance(&ii, &xr));
	XrSystemGetInfo gi = {.type = XR_TYPE_SYSTEM_GET_INFO, .formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY};
	XrSystemId sys;
	XR(xrGetSystem(xr, &gi, &sys));

	XR_FN(xrGetVulkanGraphicsRequirements2KHR);
	XR_FN(xrCreateVulkanInstanceKHR);
	XR_FN(xrGetVulkanGraphicsDevice2KHR);
	XR_FN(xrCreateVulkanDeviceKHR);
	XrGraphicsRequirementsVulkan2KHR req = {.type = XR_TYPE_GRAPHICS_REQUIREMENTS_VULKAN2_KHR};
	XR(xrGetVulkanGraphicsRequirements2KHR(xr, sys, &req));
	VkApplicationInfo ai = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_1};
	VkInstanceCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &ai};
	XrVulkanInstanceCreateInfoKHR xvi = {.type = XR_TYPE_VULKAN_INSTANCE_CREATE_INFO_KHR,
	                                     .systemId = sys,
	                                     .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                     .vulkanCreateInfo = &vi};
	VkInstance inst;
	VkResult vr;
	XR(xrCreateVulkanInstanceKHR(xr, &xvi, &inst, &vr));
	VK(vr);
	XrVulkanGraphicsDeviceGetInfoKHR gd = {
	    .type = XR_TYPE_VULKAN_GRAPHICS_DEVICE_GET_INFO_KHR, .systemId = sys, .vulkanInstance = inst};
	XR(xrGetVulkanGraphicsDevice2KHR(xr, &gd, &phys));
	float one = 1; // the software device has one family, which can do everything
	VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, .queueCount = 1, .pQueuePriorities = &one};
	VkDeviceCreateInfo di = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi};
	XrVulkanDeviceCreateInfoKHR xdi = {.type = XR_TYPE_VULKAN_DEVICE_CREATE_INFO_KHR,
	                                   .systemId = sys,
	                                   .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                   .vulkanPhysicalDevice = phys,
	                                   .vulkanCreateInfo = &di};
	XR(xrCreateVulkanDeviceKHR(xr, &xdi, &dev, &vr));
	VK(vr);
	vkGetDeviceQueue(dev, 0, 0, &queue);
	VkCommandPoolCreateInfo pi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
	                              .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT};
	VkCommandPool pool;
	VK(vkCreateCommandPool(dev, &pi, NULL, &pool));
	VkCommandBufferAllocateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
	                                  .commandPool = pool,
	                                  .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
	                                  .commandBufferCount = 1};
	VK(vkAllocateCommandBuffers(dev, &ci, &cmd));

	XrGraphicsBindingVulkan2KHR bind = {.type = XR_TYPE_GRAPHICS_BINDING_VULKAN2_KHR,
	                                    .instance = inst,
	                                    .physicalDevice = phys,
	                                    .device = dev,
	                                    .queueFamilyIndex = 0,
	                                    .queueIndex = 0};
	XrSessionCreateInfo si = {.type = XR_TYPE_SESSION_CREATE_INFO, .next = &bind, .systemId = sys};
	XR(xrCreateSession(xr, &si, &session));
	XrReferenceSpaceCreateInfo ri = {.type = XR_TYPE_REFERENCE_SPACE_CREATE_INFO,
	                                 .referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW,
	                                 .poseInReferenceSpace = {.orientation = {0, 0, 0, 1}}};
	XR(xrCreateReferenceSpace(session, &ri, &space));
}

static void
barrier(VkImage image, VkImageLayout from, VkImageLayout to)
{
	VkImageMemoryBarrier b = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
	                          .srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT,
	                          .dstAccessMask = VK_ACCESS_MEMORY_READ_BIT | VK_ACCESS_MEMORY_WRITE_BIT,
	                          .oldLayout = from,
	                          .newLayout = to,
	                          .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	                          .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	                          .image = image,
	                          .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
	vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0, NULL, 1, &b);
}

// One picture for ever: a swapchain with a single image that is written once.
static void
image_read(struct image *im, const char *file)
{
	VkDeviceSize size = (VkDeviceSize)im->w * im->h * 4;
	VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size, .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT};
	VkBuffer buffer;
	VkDeviceMemory memory;
	VK(vkCreateBuffer(dev, &bi, NULL, &buffer));
	VkMemoryRequirements mr;
	vkGetBufferMemoryRequirements(dev, buffer, &mr);
	VkPhysicalDeviceMemoryProperties mp;
	vkGetPhysicalDeviceMemoryProperties(phys, &mp);
	VkMemoryAllocateInfo ma = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = mr.size, .memoryTypeIndex = UINT32_MAX};
	const VkMemoryPropertyFlags want = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
	for (uint32_t i = 0; i < mp.memoryTypeCount && ma.memoryTypeIndex == UINT32_MAX; i++) {
		if (mr.memoryTypeBits >> i & 1 && (mp.memoryTypes[i].propertyFlags & want) == want) {
			ma.memoryTypeIndex = i;
		}
	}
	VK(vkAllocateMemory(dev, &ma, NULL, &memory));
	VK(vkBindBufferMemory(dev, buffer, memory, 0));
	void *px;
	VK(vkMapMemory(dev, memory, 0, size, 0, &px));
	FILE *f = fopen(file, "rb");
	if (!f || fread(px, 1, size, f) != size) {
		fail("cannot read %s", file);
	}
	fclose(f);

	XrSwapchainCreateInfo si = {.type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
	                            .createFlags = XR_SWAPCHAIN_CREATE_STATIC_IMAGE_BIT,
	                            .usageFlags = XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT | XR_SWAPCHAIN_USAGE_SAMPLED_BIT |
	                                          XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT,
	                            .format = VK_FORMAT_R8G8B8A8_SRGB,
	                            .sampleCount = 1,
	                            .width = im->w,
	                            .height = im->h,
	                            .faceCount = 1,
	                            .arraySize = 1,
	                            .mipCount = 1};
	XR(xrCreateSwapchain(session, &si, &im->chain));
	XrSwapchainImageVulkanKHR im1 = {.type = XR_TYPE_SWAPCHAIN_IMAGE_VULKAN_KHR};
	uint32_t n = 0, i = 0;
	XR(xrEnumerateSwapchainImages(im->chain, 1, &n, (XrSwapchainImageBaseHeader *)&im1));
	XR(xrAcquireSwapchainImage(im->chain, NULL, &i));
	XrSwapchainImageWaitInfo wi = {.type = XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO, .timeout = XR_INFINITE_DURATION};
	XR(xrWaitSwapchainImage(im->chain, &wi));
	VkCommandBufferBeginInfo cb = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
	VK(vkBeginCommandBuffer(cmd, &cb));
	barrier(im1.image, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
	VkBufferImageCopy region = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {im->w, im->h, 1}};
	vkCmdCopyBufferToImage(cmd, buffer, im1.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
	barrier(im1.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
	VK(vkEndCommandBuffer(cmd));
	VkSubmitInfo sub = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cmd};
	VK(vkQueueSubmit(queue, 1, &sub, VK_NULL_HANDLE));
	VK(vkQueueWaitIdle(queue));
	XR(xrReleaseSwapchainImage(im->chain, NULL));
	vkDestroyBuffer(dev, buffer, NULL);
	vkFreeMemory(dev, memory, NULL);
}

static void
numbers(FILE *f, float *to, int n)
{
	for (int i = 0; i < n; i++) {
		if (fscanf(f, "%f", &to[i]) != 1) {
			fail("a number is missing");
		}
	}
}

static void
layer_read(FILE *f, const char *kind, struct layer *l)
{
	int image;
	char alpha[16], color[8];
	if (fscanf(f, "%d %15s %7s", &image, alpha, color) != 3 || image < 0 || image >= nimages) {
		fail("a wrong layer: %s", kind);
	}
	XrCompositionLayerFlags flags = !strcmp(alpha, "opaque") ? 0
	                                : !strcmp(alpha, "straight")
	                                    ? XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT | XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT
	                                    : XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT;
	void *next = NULL;
	if (!strcmp(color, "scaled")) {
		l->color.type = XR_TYPE_COMPOSITION_LAYER_COLOR_SCALE_BIAS_KHR;
		numbers(f, &l->color.colorScale.r, 4);
		numbers(f, &l->color.colorBias.r, 4);
		next = &l->color;
	}
	float p[7], v[6];
	numbers(f, p, 7);
	XrPosef pose = {{p[3], p[4], p[5], p[6]}, {p[0], p[1], p[2]}};
	XrSwapchainSubImage sub = {.swapchain = images[image].chain,
	                           .imageRect = {{0, 0}, {(int32_t)images[image].w, (int32_t)images[image].h}}};
	if (!strcmp(kind, "quad")) { // width, height
		numbers(f, v, 2);
		l->quad = (XrCompositionLayerQuad){.type = XR_TYPE_COMPOSITION_LAYER_QUAD, .next = next, .layerFlags = flags, .space = space,
		                                   .eyeVisibility = XR_EYE_VISIBILITY_BOTH, .subImage = sub, .pose = pose, .size = {v[0], v[1]}};
	} else if (!strcmp(kind, "cylinder")) { // radius, angle, width / height
		numbers(f, v, 3);
		l->cylinder = (XrCompositionLayerCylinderKHR){.type = XR_TYPE_COMPOSITION_LAYER_CYLINDER_KHR, .next = next, .layerFlags = flags,
		                                              .space = space, .eyeVisibility = XR_EYE_VISIBILITY_BOTH, .subImage = sub,
		                                              .pose = pose, .radius = v[0], .centralAngle = v[1], .aspectRatio = v[2]};
	} else if (!strcmp(kind, "equirect2")) { // radius, horizontal, upper and lower angle, first row and number of rows
		numbers(f, v, 6);
		sub.imageRect.offset.y = (int32_t)v[4];
		sub.imageRect.extent.height = (int32_t)v[5];
		l->equirect2 = (XrCompositionLayerEquirect2KHR){.type = XR_TYPE_COMPOSITION_LAYER_EQUIRECT2_KHR, .next = next, .layerFlags = flags,
		                                                .space = space, .eyeVisibility = XR_EYE_VISIBILITY_BOTH, .subImage = sub,
		                                                .pose = pose, .radius = v[0], .centralHorizontalAngle = v[1],
		                                                .upperVerticalAngle = v[2], .lowerVerticalAngle = v[3]};
	} else { // the same picture for both eyes; where they are is filled in with every frame
		for (int e = 0; e < 2; e++) {
			l->eyes[e] = (XrCompositionLayerProjectionView){.type = XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW, .subImage = sub};
		}
		l->projection = (XrCompositionLayerProjection){.type = XR_TYPE_COMPOSITION_LAYER_PROJECTION, .next = next, .layerFlags = flags,
		                                               .space = space, .viewCount = 2, .views = l->eyes};
	}
}

static void
scenes_read(const char *path)
{
	FILE *f = fopen(path, "r");
	if (!f) {
		fail("cannot read %s", path);
	}
	char word[64], file[256];
	while (fscanf(f, "%63s", word) == 1) {
		if (!strcmp(word, "image")) {
			struct image *im = &images[nimages];
			if (nimages == MAX || fscanf(f, "%u %u %255s", &im->w, &im->h, file) != 3) {
				fail("a wrong image");
			}
			image_read(im, file);
			nimages++;
		} else if (!strcmp(word, "scene")) {
			if (nscenes == MAX || fscanf(f, "%63s", scenes[nscenes].name) != 1) {
				fail("a wrong scene");
			}
			nscenes++;
		} else if (nscenes == 0 || scenes[nscenes - 1].n == MAX) {
			fail("%s in the wrong place", word);
		} else {
			layer_read(f, word, &scenes[nscenes - 1].layers[scenes[nscenes - 1].n++]);
		}
	}
	fclose(f);
}

static void
events(bool *running)
{
	XrEventDataBuffer e = {.type = XR_TYPE_EVENT_DATA_BUFFER};
	while (xrPollEvent(xr, &e) == XR_SUCCESS) {
		if (e.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
			XrSessionState s = ((XrEventDataSessionStateChanged *)&e)->state;
			if (s == XR_SESSION_STATE_READY) {
				XrSessionBeginInfo b = {.type = XR_TYPE_SESSION_BEGIN_INFO,
				                        .primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO};
				XR(xrBeginSession(session, &b));
				*running = true;
			}
		}
		e = (XrEventDataBuffer){.type = XR_TYPE_EVENT_DATA_BUFFER};
	}
}

static void
frame(struct scene *s, XrView views[2])
{
	XrFrameState fs = {.type = XR_TYPE_FRAME_STATE};
	XR(xrWaitFrame(session, NULL, &fs));
	XR(xrBeginFrame(session, NULL));
	XrViewLocateInfo vl = {.type = XR_TYPE_VIEW_LOCATE_INFO,
	                       .viewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO,
	                       .displayTime = fs.predictedDisplayTime,
	                       .space = space};
	XrViewState vs = {.type = XR_TYPE_VIEW_STATE};
	uint32_t n = 0;
	views[0] = views[1] = (XrView){.type = XR_TYPE_VIEW};
	XR(xrLocateViews(session, &vl, &vs, 2, &n, views));
	const XrCompositionLayerBaseHeader *list[MAX];
	for (int i = 0; i < s->n; i++) {
		struct layer *l = &s->layers[i];
		for (int e = 0; e < 2; e++) {
			l->eyes[e].pose = views[e].pose;
			l->eyes[e].fov = views[e].fov;
		}
		list[i] = &l->base;
	}
	XrFrameEndInfo ei = {.type = XR_TYPE_FRAME_END_INFO,
	                     .displayTime = fs.predictedDisplayTime,
	                     .environmentBlendMode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE,
	                     .layerCount = (uint32_t)s->n,
	                     .layers = list};
	XR(xrEndFrame(session, &ei));
}

int
main(int argc, char **argv)
{
	if (argc != 2) {
		fprintf(stderr, "usage: layers SCENES\n");
		return 2;
	}
	setvbuf(stdout, NULL, _IOLBF, 0);
	start();
	scenes_read(argv[1]);
	bool running = false;
	while (!running) {
		events(&running);
		usleep(20000);
	}
	XrView v[2];
	for (int i = 0; i < nscenes; i++) {
		struct pollfd in = {.fd = 0, .events = POLLIN};
		for (int n = 1; poll(&in, 1, 0) == 0; n++) {
			events(&running);
			frame(&scenes[i], v);
			if (i == 0 && n == 1) {
				printf("[");
				for (int e = 0; e < 2; e++) {
					const XrPosef *p = &v[e].pose;
					const XrFovf *a = &v[e].fov;
					printf("%s{\"pos\":[%.6f,%.6f,%.6f],\"ori\":[%.6f,%.6f,%.6f,%.6f],\"fov\":[%.6f,%.6f,%.6f,%.6f]}", e ? "," : "",
					       p->position.x, p->position.y, p->position.z, p->orientation.x, p->orientation.y, p->orientation.z,
					       p->orientation.w, a->angleLeft, a->angleRight, a->angleUp, a->angleDown);
				}
				printf("]\n");
			}
			if (n == 3) {
				printf("SHOWN %s\n", scenes[i].name);
			}
		}
		char c;
		do {
			if (read(0, &c, 1) != 1) {
				return 1;
			}
		} while (c != '\n');
	}
	return 0;
}
