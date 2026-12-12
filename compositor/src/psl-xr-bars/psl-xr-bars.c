// SPDX-License-Identifier: BSL-1.0
/*
 * psl-xr-bars - OpenXR client (Vulkan, XR_KHR_vulkan_enable2) that submits a known test
 * pattern to each eye, so that a screenshot of the runtime's output can be checked.
 *
 * Each eye image is split into four quadrants with fixed colours (top-left, top-right,
 * bottom-left, bottom-right, as the application sees its own image):
 *
 *   left eye :  red     green        right eye :  cyan     magenta
 *               blue    yellow                    white    orange
 *
 * The projection layer is submitted in VIEW space (head locked), so the runtime does not
 * reproject it and the picture on the display does not depend on the head pose. The head
 * pose (VIEW located in LOCAL) is still queried and printed every frame: with a tracking
 * driver behind the runtime the numbers change from frame to frame.
 *
 * With --pattern eyemark each eye image instead carries an eye number and four asymmetric
 * corner marks, to tell apart "both panels show the whole link frame" from "each panel shows
 * one half" further down the display chain (stages/stageB/docs/display-plan.md, B14).
 * With S = min(w, h) / 24 and everything in the application's own image coordinates:
 *
 *   background      left eye blue (0,0,255), right eye red (255,0,0)
 *   corner marks    white S x S squares, 2S apart, in rows that start one S in from the corner:
 *                   top-left 1 square, top-right 2, bottom-left 3, bottom-right 4
 *   eye number      green 2S x 2S squares, 4S apart, centred: left eye 1, right eye 2
 *
 * With --pattern dfsgrid each eye image is a coordinate grid, to check where the zones of the
 * DFS compression of the DPU link mode end and how much each zone is compressed
 * (compositor/docs/07-dfs-encode.md). Every edge is a multiple of 4 pixels, so a 2x2 or 4x4
 * box average of it is exact. In the application's own image coordinates:
 *
 *   background      left eye blue (0,0,255), right eye red (255,0,0)
 *   grid            white lines 4 pixels wide every 64 pixels in x and in y (x % 64 < 4 or y % 64 < 4)
 *   corner marks    green (0,255,0) 128 x 128 squares, 256 apart, in rows that start 128 in from
 *                   the corner: top-left 1 square, top-right 2, bottom-left 3, bottom-right 4
 *   eye number      yellow (255,255,0) 256 x 256 squares, 512 apart, centred: left eye 1, right eye 2
 *
 * With --pattern mr the application is an MR passthrough application: it selects the
 * ALPHA_BLEND environment blend mode (and fails if the runtime does not offer it), and its
 * layer carries straight (not premultiplied) alpha. Each eye image has fully transparent,
 * half transparent and fully opaque areas (compositor/docs/08-mr-alpha.md). With
 * X(n) = w * n / 16 and Y(n) = h * n / 16, both rounded down to a multiple of 64, in the
 * application's own image coordinates and as (R, G, B, alpha):
 *
 *   background      (0, 0, 0, 0): fully transparent
 *   virtual window  x in [X(2), X(10)), y in [Y(3), Y(9)), opaque (alpha 255):
 *                   the top 64 rows white (title bar), the rest cyan (0,255,255) in the left
 *                   eye and yellow (255,255,0) in the right eye; inside, 128 x 128 opaque
 *                   black squares (0,0,0,255) starting 128 below and 128 right of the window's
 *                   top-left corner, 256 apart: left eye 1, right eye 2
 *   half transparent  x in [X(6), X(14)), y in [Y(11), Y(14)), alpha 128:
 *                   left half of the area white, right half green (0,255,0)
 *   corner marks    opaque white 64 x 64 squares, 128 apart, in rows that start 64 in from the
 *                   corner: top-left 1 square, top-right 2, bottom-left 3, bottom-right 4
 *
 * With --pattern mrquads the application submits three layers, in this order: the projection
 * layer of --pattern mr and two quad layers in VIEW space (head locked, both eyes), each
 * with a static 256 x 256 texture with straight alpha, (R, G, B, alpha), texture y down:
 *
 *   quad 0, opaque     centre (-0.25, 0.20, -1.0) m, 0.6 x 0.5 m, facing the viewer:
 *                      top-left quarter of the texture white, the rest magenta (255,0,255), alpha 255
 *   quad 1, on top     centre (0.10, 0.0, -0.8) m, 0.6 x 0.6 m, facing the viewer:
 *                      the top quarter (rows 0..63) fully transparent (0,0,0,0); below it the
 *                      left half white with alpha 128, the right half blue (0,0,255) with alpha 255
 *
 * How the eye images end up in the link frame (side by side, rotation) is decided by the
 * runtime's device driver and is an assumption until checked against the real device.
 *
 * The view poses located in VIEW space are the eye poses: they must not change while the head
 * moves. Every frame line ends with how far each eye's located orientation is from the first
 * frame's (degrees), and the last line counts the distinct poses. A runtime that lets head motion
 * leak into these poses makes its compositor reproject the (head locked) projection layer.
 *
 * Usage: psl-xr-bars [--frames N] [--pattern bars|eyemark|dfsgrid|mr|mrquads] [--late-swapchain N]
 *                    [--view-yaw DEG]
 *   --view-yaw DEG  negative test: turn the pose of each submitted projection view by DEG degrees
 *                about +Y, as if head motion had leaked into it (the runtime must then reproject
 *                the layer, so the picture no longer matches the pattern)
 *   --frames N   stop after N submitted frames (default 0 = run until SIGTERM/SIGINT)
 *   --late-swapchain N   after N submitted frames create one more (unused) 1024x768 swapchain,
 *                print "late swapchain: <result>" and carry on whatever the result: creating a
 *                swapchain while the compositor is busy is an error path of the runtime
 *   --pattern P  bars (default, the quadrants above), eyemark, dfsgrid, mr or mrquads
 * Output (stdout, line buffered):
 *   psl-xr-bars: runtime <name> <version>
 *   psl-xr-bars: system "<name>", views <w>x<h> + <w>x<h>, format <vk format>
 *   psl-xr-bars: frame <n> submitted, head pos (x y z) ori (x y z w) flags 0x..
 *   psl-xr-bars: done, <n> frames submitted, <m> distinct head poses
 */
#define _GNU_SOURCE
#include <math.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <vulkan/vulkan.h>
#define XR_USE_GRAPHICS_API_VULKAN
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>

#define NVIEWS 2
#define PSL_PI 3.14159265358979323846
#define MAX_IMAGES 16

static volatile sig_atomic_t g_stop;

static void
on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

#define DIE(...)                                                                                                       \
	do {                                                                                                           \
		fprintf(stderr, "psl-xr-bars: error: " __VA_ARGS__);                                                   \
		fprintf(stderr, "\n");                                                                                 \
		exit(1);                                                                                               \
	} while (0)

static XrInstance g_instance;

static void
xr_check(XrResult r, const char *what)
{
	if (XR_SUCCEEDED(r)) {
		return;
	}
	char buf[XR_MAX_RESULT_STRING_SIZE] = "?";
	if (g_instance != XR_NULL_HANDLE) {
		xrResultToString(g_instance, r, buf);
	}
	DIE("%s failed: %s (%d)", what, buf, (int)r);
}

static void
vk_check(VkResult r, const char *what)
{
	if (r != VK_SUCCESS) {
		DIE("%s failed: VkResult %d", what, (int)r);
	}
}

// Quadrant colours, RGBA. [eye][quadrant: TL, TR, BL, BR]
static const uint8_t k_colors[NVIEWS][4][4] = {
    {{255, 0, 0, 255}, {0, 255, 0, 255}, {0, 0, 255, 255}, {255, 255, 0, 255}},
    {{0, 255, 255, 255}, {255, 0, 255, 255}, {255, 255, 255, 255}, {255, 128, 0, 255}},
};

struct eye
{
	uint32_t w, h;
	XrSwapchain swapchain;
	uint32_t image_count;
	VkImage images[MAX_IMAGES];
	VkBuffer staging;
	VkDeviceMemory staging_mem;
};

struct vk
{
	VkInstance instance;
	VkPhysicalDevice phys;
	VkDevice device;
	uint32_t queue_family;
	VkQueue queue;
	VkCommandPool pool;
	VkCommandBuffer cmd;
};

static uint32_t
find_memory_type(VkPhysicalDevice phys, uint32_t bits, VkMemoryPropertyFlags want)
{
	VkPhysicalDeviceMemoryProperties mp;
	vkGetPhysicalDeviceMemoryProperties(phys, &mp);
	for (uint32_t i = 0; i < mp.memoryTypeCount; i++) {
		if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want) {
			return i;
		}
	}
	DIE("no host visible Vulkan memory type");
}

// --pattern eyemark: colour of pixel (x, y) of the w x h image of one eye. See the top of the file.
static const uint8_t *
eyemark_color(uint32_t w, uint32_t h, int eye_index, uint32_t x, uint32_t y)
{
	static const uint8_t white[4] = {255, 255, 255, 255}, green[4] = {0, 255, 0, 255};
	static const uint8_t background[NVIEWS][4] = {{0, 0, 255, 255}, {255, 0, 0, 255}};
	const uint32_t s = (w < h ? w : h) / 24;
	if (s == 0) {
		return background[eye_index];
	}
	// Corner marks: rows of n squares, counted from the corner towards the middle.
	for (int corner = 0; corner < 4; corner++) {
		const bool right = corner & 1, bottom = corner & 2;
		const uint32_t n = (uint32_t)corner + 1;
		const uint32_t y0 = bottom ? h - 2 * s : s;
		if (y < y0 || y >= y0 + s) {
			continue;
		}
		for (uint32_t k = 0; k < n; k++) {
			const uint32_t x0 = right ? w - 2 * s - 2 * s * k : s + 2 * s * k;
			if (x >= x0 && x < x0 + s) {
				return white;
			}
		}
	}
	// Eye number: eye_index + 1 squares in the middle.
	const uint32_t n = (uint32_t)eye_index + 1;
	const uint32_t total = n * 2 * s + (n - 1) * 2 * s;
	const uint32_t bx = (w - total) / 2, by = (h - 2 * s) / 2;
	if (y >= by && y < by + 2 * s) {
		for (uint32_t k = 0; k < n; k++) {
			if (x >= bx + 4 * s * k && x < bx + 4 * s * k + 2 * s) {
				return green;
			}
		}
	}
	return background[eye_index];
}

// --pattern dfsgrid: colour of pixel (x, y) of the w x h image of one eye. See the top of the file.
static const uint8_t *
dfsgrid_color(uint32_t w, uint32_t h, int eye_index, uint32_t x, uint32_t y)
{
	static const uint8_t white[4] = {255, 255, 255, 255}, green[4] = {0, 255, 0, 255}, yellow[4] = {255, 255, 0, 255};
	static const uint8_t background[NVIEWS][4] = {{0, 0, 255, 255}, {255, 0, 0, 255}};
	if (w >= 1536 && h >= 1024) {
		for (int corner = 0; corner < 4; corner++) {
			const bool right = corner & 1, bottom = corner & 2;
			const uint32_t n = (uint32_t)corner + 1;
			const uint32_t y0 = bottom ? h - 256 : 128;
			if (y < y0 || y >= y0 + 128) {
				continue;
			}
			for (uint32_t k = 0; k < n; k++) {
				const uint32_t x0 = right ? w - 256 - 256 * k : 128 + 256 * k;
				if (x >= x0 && x < x0 + 128) {
					return green;
				}
			}
		}
		const uint32_t n = (uint32_t)eye_index + 1;
		const uint32_t bx = (w - (n * 256 + (n - 1) * 256)) / 2, by = (h - 256) / 2;
		if (y >= by && y < by + 256) {
			for (uint32_t k = 0; k < n; k++) {
				if (x >= bx + 512 * k && x < bx + 512 * k + 256) {
					return yellow;
				}
			}
		}
	}
	if (x % 64 < 4 || y % 64 < 4) {
		return white;
	}
	return background[eye_index];
}

// --pattern mr: colour and alpha of pixel (x, y) of the w x h image of one eye. See the top of the file.
static const uint8_t *
mr_color(uint32_t w, uint32_t h, int eye_index, uint32_t x, uint32_t y)
{
	static const uint8_t clear[4] = {0, 0, 0, 0}, white[4] = {255, 255, 255, 255}, black[4] = {0, 0, 0, 255};
	static const uint8_t window[NVIEWS][4] = {{0, 255, 255, 255}, {255, 255, 0, 255}};
	static const uint8_t half_white[4] = {255, 255, 255, 128}, half_green[4] = {0, 255, 0, 128};
#define MR_X(n) ((w * (n) / 16) / 64 * 64)
#define MR_Y(n) ((h * (n) / 16) / 64 * 64)
	for (int corner = 0; corner < 4; corner++) {
		const bool right = corner & 1, bottom = corner & 2;
		const uint32_t y0 = bottom ? h - 128 : 64;
		if (y < y0 || y >= y0 + 64) {
			continue;
		}
		for (uint32_t k = 0; k <= (uint32_t)corner; k++) {
			const uint32_t x0 = right ? w - 128 - 128 * k : 64 + 128 * k;
			if (x >= x0 && x < x0 + 64) {
				return white;
			}
		}
	}
	const uint32_t wx0 = MR_X(2), wx1 = MR_X(10), wy0 = MR_Y(3), wy1 = MR_Y(9);
	if (x >= wx0 && x < wx1 && y >= wy0 && y < wy1) {
		if (y < wy0 + 64) {
			return white;
		}
		if (y >= wy0 + 128 && y < wy0 + 256) {
			for (uint32_t k = 0; k <= (uint32_t)eye_index; k++) {
				if (x >= wx0 + 128 + 256 * k && x < wx0 + 256 + 256 * k) {
					return black;
				}
			}
		}
		return window[eye_index];
	}
	const uint32_t hx0 = MR_X(6), hx1 = MR_X(14), hy0 = MR_Y(11), hy1 = MR_Y(14);
	if (x >= hx0 && x < hx1 && y >= hy0 && y < hy1) {
		return x < (hx0 + hx1) / 2 ? half_white : half_green;
	}
#undef MR_X
#undef MR_Y
	return clear;
}

// --pattern mrquads: colour and alpha of texel (x, y) of the 256 x 256 texture of quad `index`. See the top of the file.
static const uint8_t *
quad_color(int index, uint32_t x, uint32_t y)
{
	static const uint8_t white[4] = {255, 255, 255, 255}, magenta[4] = {255, 0, 255, 255};
	static const uint8_t clear[4] = {0, 0, 0, 0}, half_white[4] = {255, 255, 255, 128}, blue[4] = {0, 0, 255, 255};
	if (index == 0) {
		return x < 128 && y < 128 ? white : magenta;
	}
	if (y < 64) {
		return clear;
	}
	return x < 128 ? half_white : blue;
}

enum pattern
{
	PATTERN_BARS,
	PATTERN_EYEMARK,
	PATTERN_DFSGRID,
	PATTERN_MR,
	PATTERN_MRQUADS,
	PATTERN_QUAD_TEXTURE, // internal: the texture of a quad layer, eye_index = quad index
};

static void
make_staging(struct vk *vk, struct eye *e, int eye_index, bool bgra, enum pattern pattern)
{
	VkDeviceSize size = (VkDeviceSize)e->w * e->h * 4;
	VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
	                         .size = size,
	                         .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
	                         .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
	vk_check(vkCreateBuffer(vk->device, &bi, NULL, &e->staging), "vkCreateBuffer");
	VkMemoryRequirements req;
	vkGetBufferMemoryRequirements(vk->device, e->staging, &req);
	VkMemoryAllocateInfo ai = {
	    .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
	    .allocationSize = req.size,
	    .memoryTypeIndex = find_memory_type(vk->phys, req.memoryTypeBits,
	                                        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
	                                            VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)};
	vk_check(vkAllocateMemory(vk->device, &ai, NULL, &e->staging_mem), "vkAllocateMemory");
	vk_check(vkBindBufferMemory(vk->device, e->staging, e->staging_mem, 0), "vkBindBufferMemory");
	void *map = NULL;
	vk_check(vkMapMemory(vk->device, e->staging_mem, 0, size, 0, &map), "vkMapMemory");
	uint8_t *px = map;
	for (uint32_t y = 0; y < e->h; y++) {
		for (uint32_t x = 0; x < e->w; x++) {
			const uint8_t *c =
			    pattern == PATTERN_EYEMARK   ? eyemark_color(e->w, e->h, eye_index, x, y)
			    : pattern == PATTERN_DFSGRID ? dfsgrid_color(e->w, e->h, eye_index, x, y)
			    : pattern == PATTERN_MR || pattern == PATTERN_MRQUADS ? mr_color(e->w, e->h, eye_index, x, y)
			    : pattern == PATTERN_QUAD_TEXTURE ? quad_color(eye_index, x, y)
			                                 : k_colors[eye_index][(y >= e->h / 2 ? 2 : 0) + (x >= e->w / 2 ? 1 : 0)];
			uint8_t *p = px + ((size_t)y * e->w + x) * 4;
			p[0] = bgra ? c[2] : c[0];
			p[1] = c[1];
			p[2] = bgra ? c[0] : c[2];
			p[3] = c[3];
		}
	}
	vkUnmapMemory(vk->device, e->staging_mem);
}

static void
barrier(VkCommandBuffer cmd, VkImage image, VkImageLayout from, VkImageLayout to)
{
	VkImageMemoryBarrier b = {
	    .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
	    .srcAccessMask = from == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT : 0,
	    .dstAccessMask = to == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT
	                                                                : VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT,
	    .oldLayout = from,
	    .newLayout = to,
	    .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .image = image,
	    .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
	};
	vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0,
	                     NULL, 1, &b);
}

// Copy the pattern into the acquired swapchain image. XR_KHR_vulkan_enable2: the image is in
// COLOR_ATTACHMENT_OPTIMAL when acquired and must be back in it when released.
static void
fill_image(struct vk *vk, struct eye *e, VkImage image)
{
	vk_check(vkResetCommandBuffer(vk->cmd, 0), "vkResetCommandBuffer");
	VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
	                               .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
	vk_check(vkBeginCommandBuffer(vk->cmd, &bi), "vkBeginCommandBuffer");
	barrier(vk->cmd, image, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
	VkBufferImageCopy region = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
	                            .imageExtent = {e->w, e->h, 1}};
	vkCmdCopyBufferToImage(vk->cmd, e->staging, image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
	barrier(vk->cmd, image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
	vk_check(vkEndCommandBuffer(vk->cmd), "vkEndCommandBuffer");
	VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &vk->cmd};
	vk_check(vkQueueSubmit(vk->queue, 1, &si, VK_NULL_HANDLE), "vkQueueSubmit");
	vk_check(vkQueueWaitIdle(vk->queue), "vkQueueWaitIdle");
}

int
main(int argc, char **argv)
{
	long max_frames = 0, late_swapchain = 0;
	double view_yaw_deg = 0.0;
	enum pattern pattern = PATTERN_BARS;
	static const char *const pattern_names[] = {"bars", "eyemark", "dfsgrid", "mr", "mrquads"};
	for (int i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--frames") && i + 1 < argc) {
			max_frames = atol(argv[++i]);
		} else if (!strcmp(argv[i], "--late-swapchain") && i + 1 < argc) {
			late_swapchain = atol(argv[++i]);
		} else if (!strcmp(argv[i], "--view-yaw") && i + 1 < argc) {
			view_yaw_deg = atof(argv[++i]);
		} else if (!strcmp(argv[i], "--pattern") && i + 1 < argc &&
		           (!strcmp(argv[i + 1], "bars") || !strcmp(argv[i + 1], "eyemark") ||
		            !strcmp(argv[i + 1], "dfsgrid") || !strcmp(argv[i + 1], "mr") ||
		            !strcmp(argv[i + 1], "mrquads"))) {
			i++;
			pattern = !strcmp(argv[i], "eyemark")   ? PATTERN_EYEMARK
			          : !strcmp(argv[i], "dfsgrid") ? PATTERN_DFSGRID
			          : !strcmp(argv[i], "mr")      ? PATTERN_MR
			          : !strcmp(argv[i], "mrquads") ? PATTERN_MRQUADS
			                                        : PATTERN_BARS;
		} else {
			fprintf(stderr, "usage: psl-xr-bars [--frames N] [--pattern bars|eyemark|dfsgrid|mr|mrquads] [--late-swapchain N] [--view-yaw DEG]\n");
			return 2;
		}
	}
	setvbuf(stdout, NULL, _IOLBF, 0);
	// SA_RESTART: a signal must not interrupt the runtime's IPC calls (the loop polls g_stop).
	struct sigaction sa = {.sa_handler = on_signal, .sa_flags = SA_RESTART};
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	// --- instance ---
	const char *exts[] = {XR_KHR_VULKAN_ENABLE2_EXTENSION_NAME};
	XrInstanceCreateInfo ici = {.type = XR_TYPE_INSTANCE_CREATE_INFO,
	                            .applicationInfo = {.applicationName = "psl-xr-bars",
	                                                .applicationVersion = 1,
	                                                .apiVersion = XR_MAKE_VERSION(1, 0, 0)},
	                            .enabledExtensionCount = 1,
	                            .enabledExtensionNames = exts};
	XrResult r = xrCreateInstance(&ici, &g_instance);
	if (XR_FAILED(r)) {
		DIE("xrCreateInstance failed (%d). Is the OpenXR runtime's service running and does it support %s?",
		    (int)r, XR_KHR_VULKAN_ENABLE2_EXTENSION_NAME);
	}
	XrInstanceProperties ip = {.type = XR_TYPE_INSTANCE_PROPERTIES};
	xr_check(xrGetInstanceProperties(g_instance, &ip), "xrGetInstanceProperties");
	printf("psl-xr-bars: runtime %s %u.%u.%u\n", ip.runtimeName, XR_VERSION_MAJOR(ip.runtimeVersion),
	       XR_VERSION_MINOR(ip.runtimeVersion), XR_VERSION_PATCH(ip.runtimeVersion));

	XrSystemGetInfo sgi = {.type = XR_TYPE_SYSTEM_GET_INFO, .formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY};
	XrSystemId system;
	xr_check(xrGetSystem(g_instance, &sgi, &system), "xrGetSystem");
	XrSystemProperties sp = {.type = XR_TYPE_SYSTEM_PROPERTIES};
	xr_check(xrGetSystemProperties(g_instance, system, &sp), "xrGetSystemProperties");

	XrViewConfigurationView vcv[NVIEWS] = {{.type = XR_TYPE_VIEW_CONFIGURATION_VIEW},
	                                       {.type = XR_TYPE_VIEW_CONFIGURATION_VIEW}};
	uint32_t n = 0;
	xr_check(xrEnumerateViewConfigurationViews(g_instance, system, XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO, NVIEWS,
	                                           &n, vcv),
	         "xrEnumerateViewConfigurationViews");
	if (n != NVIEWS) {
		DIE("expected 2 views, got %u", n);
	}

	// --- Vulkan through the runtime (XR_KHR_vulkan_enable2) ---
	XrGraphicsRequirementsVulkan2KHR greq = {.type = XR_TYPE_GRAPHICS_REQUIREMENTS_VULKAN2_KHR};
	PFN_xrGetVulkanGraphicsRequirements2KHR get_req = NULL;
	PFN_xrCreateVulkanInstanceKHR create_vk_instance = NULL;
	PFN_xrGetVulkanGraphicsDevice2KHR get_vk_device = NULL;
	PFN_xrCreateVulkanDeviceKHR create_vk_device = NULL;
	xr_check(xrGetInstanceProcAddr(g_instance, "xrGetVulkanGraphicsRequirements2KHR", (PFN_xrVoidFunction *)&get_req),
	         "xrGetInstanceProcAddr");
	xr_check(xrGetInstanceProcAddr(g_instance, "xrCreateVulkanInstanceKHR", (PFN_xrVoidFunction *)&create_vk_instance),
	         "xrGetInstanceProcAddr");
	xr_check(xrGetInstanceProcAddr(g_instance, "xrGetVulkanGraphicsDevice2KHR", (PFN_xrVoidFunction *)&get_vk_device),
	         "xrGetInstanceProcAddr");
	xr_check(xrGetInstanceProcAddr(g_instance, "xrCreateVulkanDeviceKHR", (PFN_xrVoidFunction *)&create_vk_device),
	         "xrGetInstanceProcAddr");
	xr_check(get_req(g_instance, system, &greq), "xrGetVulkanGraphicsRequirements2KHR");

	struct vk vk = {0};
	VkResult vr = VK_SUCCESS;
	VkApplicationInfo app_info = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
	                              .pApplicationName = "psl-xr-bars",
	                              .apiVersion = VK_API_VERSION_1_1};
	VkInstanceCreateInfo vici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app_info};
	XrVulkanInstanceCreateInfoKHR xvici = {.type = XR_TYPE_VULKAN_INSTANCE_CREATE_INFO_KHR,
	                                       .systemId = system,
	                                       .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                       .vulkanCreateInfo = &vici};
	xr_check(create_vk_instance(g_instance, &xvici, &vk.instance, &vr), "xrCreateVulkanInstanceKHR");
	vk_check(vr, "vkCreateInstance (through the runtime)");

	XrVulkanGraphicsDeviceGetInfoKHR gdi = {.type = XR_TYPE_VULKAN_GRAPHICS_DEVICE_GET_INFO_KHR,
	                                        .systemId = system,
	                                        .vulkanInstance = vk.instance};
	xr_check(get_vk_device(g_instance, &gdi, &vk.phys), "xrGetVulkanGraphicsDevice2KHR");
	VkPhysicalDeviceProperties pdp;
	vkGetPhysicalDeviceProperties(vk.phys, &pdp);

	uint32_t qn = 0;
	vkGetPhysicalDeviceQueueFamilyProperties(vk.phys, &qn, NULL);
	VkQueueFamilyProperties qf[32];
	if (qn > 32) {
		qn = 32;
	}
	vkGetPhysicalDeviceQueueFamilyProperties(vk.phys, &qn, qf);
	vk.queue_family = UINT32_MAX;
	for (uint32_t i = 0; i < qn; i++) {
		if (qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
			vk.queue_family = i;
			break;
		}
	}
	if (vk.queue_family == UINT32_MAX) {
		DIE("no graphics queue family");
	}
	float prio = 1.0f;
	VkDeviceQueueCreateInfo qci = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
	                               .queueFamilyIndex = vk.queue_family,
	                               .queueCount = 1,
	                               .pQueuePriorities = &prio};
	VkDeviceCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
	                          .queueCreateInfoCount = 1,
	                          .pQueueCreateInfos = &qci};
	XrVulkanDeviceCreateInfoKHR xdci = {.type = XR_TYPE_VULKAN_DEVICE_CREATE_INFO_KHR,
	                                    .systemId = system,
	                                    .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                    .vulkanPhysicalDevice = vk.phys,
	                                    .vulkanCreateInfo = &dci};
	xr_check(create_vk_device(g_instance, &xdci, &vk.device, &vr), "xrCreateVulkanDeviceKHR");
	vk_check(vr, "vkCreateDevice (through the runtime)");
	vkGetDeviceQueue(vk.device, vk.queue_family, 0, &vk.queue);
	VkCommandPoolCreateInfo cpi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
	                               .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
	                               .queueFamilyIndex = vk.queue_family};
	vk_check(vkCreateCommandPool(vk.device, &cpi, NULL, &vk.pool), "vkCreateCommandPool");
	VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
	                                   .commandPool = vk.pool,
	                                   .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
	                                   .commandBufferCount = 1};
	vk_check(vkAllocateCommandBuffers(vk.device, &cai, &vk.cmd), "vkAllocateCommandBuffers");

	// --- session ---
	XrGraphicsBindingVulkan2KHR binding = {.type = XR_TYPE_GRAPHICS_BINDING_VULKAN2_KHR,
	                                       .instance = vk.instance,
	                                       .physicalDevice = vk.phys,
	                                       .device = vk.device,
	                                       .queueFamilyIndex = vk.queue_family,
	                                       .queueIndex = 0};
	XrSessionCreateInfo sci = {.type = XR_TYPE_SESSION_CREATE_INFO, .next = &binding, .systemId = system};
	XrSession session;
	xr_check(xrCreateSession(g_instance, &sci, &session), "xrCreateSession");

	int64_t formats[64];
	uint32_t fn = 0;
	xr_check(xrEnumerateSwapchainFormats(session, 64, &fn, formats), "xrEnumerateSwapchainFormats");
	// Prefer sRGB formats: the runtime linearises the pattern bytes when sampling and encodes
	// them again for an sRGB target, so they reach the display unchanged. (With a UNORM format
	// the bytes would be taken as linear light; 0 and 255 survive that, 128 does not.)
	static const int64_t wanted[] = {VK_FORMAT_R8G8B8A8_SRGB, VK_FORMAT_B8G8R8A8_SRGB, VK_FORMAT_R8G8B8A8_UNORM,
	                                 VK_FORMAT_B8G8R8A8_UNORM};
	int64_t format = 0;
	for (size_t w = 0; w < sizeof(wanted) / sizeof(wanted[0]) && format == 0; w++) {
		for (uint32_t i = 0; i < fn; i++) {
			if (formats[i] == wanted[w]) {
				format = wanted[w];
				break;
			}
		}
	}
	if (format == 0) {
		DIE("runtime offers no 8 bit RGBA/BGRA swapchain format");
	}
	bool bgra = format == VK_FORMAT_B8G8R8A8_SRGB || format == VK_FORMAT_B8G8R8A8_UNORM;

	struct eye eyes[NVIEWS] = {0};
	for (int i = 0; i < NVIEWS; i++) {
		struct eye *e = &eyes[i];
		e->w = vcv[i].recommendedImageRectWidth;
		e->h = vcv[i].recommendedImageRectHeight;
		XrSwapchainCreateInfo sw = {.type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
		                            .usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
		                                          XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT |
		                                          XR_SWAPCHAIN_USAGE_SAMPLED_BIT,
		                            .format = format,
		                            .sampleCount = 1,
		                            .width = e->w,
		                            .height = e->h,
		                            .faceCount = 1,
		                            .arraySize = 1,
		                            .mipCount = 1};
		xr_check(xrCreateSwapchain(session, &sw, &e->swapchain), "xrCreateSwapchain");
		XrSwapchainImageVulkan2KHR imgs[MAX_IMAGES];
		for (int k = 0; k < MAX_IMAGES; k++) {
			imgs[k] = (XrSwapchainImageVulkan2KHR){.type = XR_TYPE_SWAPCHAIN_IMAGE_VULKAN2_KHR};
		}
		xr_check(xrEnumerateSwapchainImages(e->swapchain, MAX_IMAGES, &e->image_count,
		                                    (XrSwapchainImageBaseHeader *)imgs),
		         "xrEnumerateSwapchainImages");
		for (uint32_t k = 0; k < e->image_count; k++) {
			e->images[k] = imgs[k].image;
		}
		make_staging(&vk, e, i, bgra, pattern);
	}
	printf("psl-xr-bars: system \"%s\", views %ux%u + %ux%u, format %lld, vulkan device \"%s\"\n", sp.systemName,
	       eyes[0].w, eyes[0].h, eyes[1].w, eyes[1].h, (long long)format, pdp.deviceName);

	// --pattern mrquads: the two quad layers' textures, written once (static swapchains).
	struct eye quads[2] = {0};
	if (pattern == PATTERN_MRQUADS) {
		for (int q = 0; q < 2; q++) {
			struct eye *e = &quads[q];
			e->w = e->h = 256;
			XrSwapchainCreateInfo sw = {.type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
			                            .createFlags = XR_SWAPCHAIN_CREATE_STATIC_IMAGE_BIT,
			                            .usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
			                                          XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT |
			                                          XR_SWAPCHAIN_USAGE_SAMPLED_BIT,
			                            .format = format,
			                            .sampleCount = 1,
			                            .width = e->w,
			                            .height = e->h,
			                            .faceCount = 1,
			                            .arraySize = 1,
			                            .mipCount = 1};
			xr_check(xrCreateSwapchain(session, &sw, &e->swapchain), "xrCreateSwapchain(quad)");
			XrSwapchainImageVulkanKHR imgs[MAX_IMAGES];
			for (int k = 0; k < MAX_IMAGES; k++) {
				imgs[k] = (XrSwapchainImageVulkanKHR){.type = XR_TYPE_SWAPCHAIN_IMAGE_VULKAN_KHR};
			}
			xr_check(xrEnumerateSwapchainImages(e->swapchain, MAX_IMAGES, &e->image_count,
			                                    (XrSwapchainImageBaseHeader *)imgs),
			         "xrEnumerateSwapchainImages(quad)");
			make_staging(&vk, e, q, bgra, PATTERN_QUAD_TEXTURE);
			uint32_t idx = 0;
			xr_check(xrAcquireSwapchainImage(e->swapchain, NULL, &idx), "xrAcquireSwapchainImage(quad)");
			XrSwapchainImageWaitInfo wi = {.type = XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO, .timeout = XR_INFINITE_DURATION};
			xr_check(xrWaitSwapchainImage(e->swapchain, &wi), "xrWaitSwapchainImage(quad)");
			fill_image(&vk, e, imgs[idx].image);
			xr_check(xrReleaseSwapchainImage(e->swapchain, NULL), "xrReleaseSwapchainImage(quad)");
		}
	}

	XrReferenceSpaceCreateInfo rsci = {.type = XR_TYPE_REFERENCE_SPACE_CREATE_INFO,
	                                   .referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW,
	                                   .poseInReferenceSpace = {.orientation = {0, 0, 0, 1}}};
	XrSpace view_space, local_space;
	xr_check(xrCreateReferenceSpace(session, &rsci, &view_space), "xrCreateReferenceSpace(VIEW)");
	rsci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_LOCAL;
	xr_check(xrCreateReferenceSpace(session, &rsci, &local_space), "xrCreateReferenceSpace(LOCAL)");

	printf("psl-xr-bars: pattern %s\n", pattern_names[pattern]);
	if (view_yaw_deg != 0.0) {
		printf("psl-xr-bars: NEGATIVE TEST: projection view poses turned by %.4f degrees\n", view_yaw_deg);
	}
	{
		XrEnvironmentBlendMode modes[8];
		uint32_t mn = 0;
		xr_check(xrEnumerateEnvironmentBlendModes(g_instance, system, XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO, 8,
		                                          &mn, modes),
		         "xrEnumerateEnvironmentBlendModes");
		bool alpha_blend = false;
		printf("psl-xr-bars: environment blend modes");
		for (uint32_t i = 0; i < mn; i++) {
			printf(" %d", (int)modes[i]);
			alpha_blend |= modes[i] == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND;
		}
		printf("\n");
		if ((pattern == PATTERN_MR || pattern == PATTERN_MRQUADS) && !alpha_blend) {
			DIE("--pattern mr needs the ALPHA_BLEND environment blend mode, the runtime does not offer it");
		}
	}

	// --- frame loop ---
	bool running = false, exit_loop = false;
	long frames = 0, distinct = 0;
	XrPosef last_pose = {0};
	// The view poses in VIEW space (see the top of the file).
	XrPosef view0[NVIEWS] = {0}, view_last[NVIEWS] = {0};
	bool have_view0 = false;
	long view_distinct = 0;
	double view_dev[NVIEWS] = {0}, view_dev_max = 0.0;
	while (!exit_loop) {
		XrEventDataBuffer ev = {.type = XR_TYPE_EVENT_DATA_BUFFER};
		while (xrPollEvent(g_instance, &ev) == XR_SUCCESS) {
			if (ev.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
				XrEventDataSessionStateChanged *sc = (XrEventDataSessionStateChanged *)&ev;
				printf("psl-xr-bars: session state %d\n", (int)sc->state);
				if (sc->state == XR_SESSION_STATE_READY) {
					XrSessionBeginInfo sbi = {.type = XR_TYPE_SESSION_BEGIN_INFO,
					                          .primaryViewConfigurationType =
					                              XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO};
					xr_check(xrBeginSession(session, &sbi), "xrBeginSession");
					running = true;
				} else if (sc->state == XR_SESSION_STATE_STOPPING) {
					xr_check(xrEndSession(session), "xrEndSession");
					running = false;
				} else if (sc->state == XR_SESSION_STATE_EXITING ||
				           sc->state == XR_SESSION_STATE_LOSS_PENDING) {
					exit_loop = true;
				}
			} else if (ev.type == XR_TYPE_EVENT_DATA_INSTANCE_LOSS_PENDING) {
				exit_loop = true;
			}
			ev = (XrEventDataBuffer){.type = XR_TYPE_EVENT_DATA_BUFFER};
		}
		if (exit_loop) {
			break;
		}
		if (!running) {
			struct timespec ts = {0, 20 * 1000 * 1000};
			nanosleep(&ts, NULL);
			if (g_stop) {
				break;
			}
			continue;
		}
		if (g_stop || (max_frames > 0 && frames >= max_frames)) {
			// Ask the runtime to wind the session down; the loop ends on EXITING.
			static bool requested;
			if (!requested) {
				requested = true;
				xr_check(xrRequestExitSession(session), "xrRequestExitSession");
			}
		}

		XrFrameState fs = {.type = XR_TYPE_FRAME_STATE};
		xr_check(xrWaitFrame(session, NULL, &fs), "xrWaitFrame");
		xr_check(xrBeginFrame(session, NULL), "xrBeginFrame");

		XrCompositionLayerProjectionView pv[NVIEWS];
		XrCompositionLayerProjection layer = {.type = XR_TYPE_COMPOSITION_LAYER_PROJECTION,
		                                      .layerFlags = pattern == PATTERN_MR || pattern == PATTERN_MRQUADS
		                                                        ? XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT |
		                                                              XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT
		                                                        : 0,
		                                      .space = view_space,
		                                      .viewCount = NVIEWS,
		                                      .views = pv};
		XrCompositionLayerQuad ql[2];
		for (int q = 0; q < 2; q++) {
			ql[q] = (XrCompositionLayerQuad){
			    .type = XR_TYPE_COMPOSITION_LAYER_QUAD,
			    .layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT |
			                  XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT,
			    .space = view_space,
			    .eyeVisibility = XR_EYE_VISIBILITY_BOTH,
			    .subImage = {.swapchain = quads[q].swapchain, .imageRect = {{0, 0}, {256, 256}}},
			    .pose = {.orientation = {0, 0, 0, 1},
			             .position = q == 0 ? (XrVector3f){-0.25f, 0.20f, -1.0f} : (XrVector3f){0.10f, 0.0f, -0.8f}},
			    .size = q == 0 ? (XrExtent2Df){0.6f, 0.5f} : (XrExtent2Df){0.6f, 0.6f}};
		}
		const XrCompositionLayerBaseHeader *layers[3] = {(const XrCompositionLayerBaseHeader *)&layer,
		                                                 (const XrCompositionLayerBaseHeader *)&ql[0],
		                                                 (const XrCompositionLayerBaseHeader *)&ql[1]};
		uint32_t layer_count = 0;

		if (fs.shouldRender) {
			XrView views[NVIEWS] = {{.type = XR_TYPE_VIEW}, {.type = XR_TYPE_VIEW}};
			XrViewState vs = {.type = XR_TYPE_VIEW_STATE};
			XrViewLocateInfo vli = {.type = XR_TYPE_VIEW_LOCATE_INFO,
			                        .viewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO,
			                        .displayTime = fs.predictedDisplayTime,
			                        .space = view_space};
			uint32_t vn = 0;
			xr_check(xrLocateViews(session, &vli, &vs, NVIEWS, &vn, views), "xrLocateViews");
			bool changed = !have_view0;
			for (int i = 0; i < NVIEWS; i++) {
				if (!have_view0) {
					view0[i] = views[i].pose;
				}
				const XrQuaternionf a = views[i].pose.orientation, b = view0[i].orientation;
				double d = fabs((double)a.x * b.x + (double)a.y * b.y + (double)a.z * b.z + (double)a.w * b.w);
				view_dev[i] = 2.0 * acos(d > 1.0 ? 1.0 : d) * 180.0 / PSL_PI;
				if (view_dev[i] > view_dev_max) {
					view_dev_max = view_dev[i];
				}
				if (have_view0 && memcmp(&views[i].pose, &view_last[i], sizeof(XrPosef)) != 0) {
					changed = true;
				}
				view_last[i] = views[i].pose;
			}
			have_view0 = true;
			if (changed) {
				view_distinct++;
			}
			for (int i = 0; i < NVIEWS; i++) {
				struct eye *e = &eyes[i];
				uint32_t idx = 0;
				xr_check(xrAcquireSwapchainImage(e->swapchain, NULL, &idx), "xrAcquireSwapchainImage");
				XrSwapchainImageWaitInfo wi = {.type = XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO,
				                               .timeout = XR_INFINITE_DURATION};
				xr_check(xrWaitSwapchainImage(e->swapchain, &wi), "xrWaitSwapchainImage");
				fill_image(&vk, e, e->images[idx]);
				xr_check(xrReleaseSwapchainImage(e->swapchain, NULL), "xrReleaseSwapchainImage");
				pv[i] = (XrCompositionLayerProjectionView){
				    .type = XR_TYPE_COMPOSITION_LAYER_PROJECTION_VIEW,
				    .pose = views[i].pose,
				    .fov = views[i].fov,
				    .subImage = {.swapchain = e->swapchain,
				                 .imageRect = {{0, 0}, {(int32_t)e->w, (int32_t)e->h}}}};
			}
			if (view_yaw_deg != 0.0) {
				const float h = (float)(view_yaw_deg * PSL_PI / 360.0);
				const XrQuaternionf y = {0.0f, sinf(h), 0.0f, cosf(h)};
				for (int i = 0; i < NVIEWS; i++) {
					const XrQuaternionf q = pv[i].pose.orientation;
					pv[i].pose.orientation = (XrQuaternionf){
					    q.w * y.x + q.x * y.w + q.y * y.z - q.z * y.y,
					    q.w * y.y - q.x * y.z + q.y * y.w + q.z * y.x,
					    q.w * y.z + q.x * y.y - q.y * y.x + q.z * y.w,
					    q.w * y.w - q.x * y.x - q.y * y.y - q.z * y.z,
					};
				}
			}
			layer_count = pattern == PATTERN_MRQUADS ? 3 : 1;
		}

		XrFrameEndInfo fei = {.type = XR_TYPE_FRAME_END_INFO,
		                      .displayTime = fs.predictedDisplayTime,
		                      .environmentBlendMode = pattern == PATTERN_MR || pattern == PATTERN_MRQUADS
		                                                  ? XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND
		                                                                    : XR_ENVIRONMENT_BLEND_MODE_OPAQUE,
		                      .layerCount = layer_count,
		                      .layers = layers};
		xr_check(xrEndFrame(session, &fei), "xrEndFrame");

		if (layer_count >= 1) {
			frames++;
			if (late_swapchain > 0 && frames == late_swapchain) {
				XrSwapchainCreateInfo sw = {.type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
				                            .usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
				                                          XR_SWAPCHAIN_USAGE_SAMPLED_BIT,
				                            .format = format,
				                            .sampleCount = 1,
				                            .width = 1024,
				                            .height = 768,
				                            .faceCount = 1,
				                            .arraySize = 1,
				                            .mipCount = 1};
				XrSwapchain extra = XR_NULL_HANDLE;
				printf("psl-xr-bars: late swapchain: creating\n");
				XrResult r = xrCreateSwapchain(session, &sw, &extra);
				char buf[XR_MAX_RESULT_STRING_SIZE] = "?";
				xrResultToString(g_instance, r, buf);
				printf("psl-xr-bars: late swapchain: %s\n", buf);
				if (XR_SUCCEEDED(r)) {
					xrDestroySwapchain(extra);
				}
			}
			XrSpaceLocation loc = {.type = XR_TYPE_SPACE_LOCATION};
			xr_check(xrLocateSpace(view_space, local_space, fs.predictedDisplayTime, &loc), "xrLocateSpace");
			if (frames == 1 || memcmp(&loc.pose, &last_pose, sizeof(last_pose)) != 0) {
				distinct++;
			}
			last_pose = loc.pose;
			printf("psl-xr-bars: frame %ld submitted, head pos (%.4f %.4f %.4f) ori (%.4f %.4f %.4f %.4f) "
			       "flags 0x%x, view dev (%.5f %.5f) deg\n",
			       frames, loc.pose.position.x, loc.pose.position.y, loc.pose.position.z,
			       loc.pose.orientation.x, loc.pose.orientation.y, loc.pose.orientation.z,
			       loc.pose.orientation.w, (unsigned)loc.locationFlags, view_dev[0], view_dev[1]);
		}
	}

	printf("psl-xr-bars: done, %ld frames submitted, %ld distinct head poses\n", frames, distinct);
	printf("psl-xr-bars: view poses in VIEW space: %ld distinct, max deviation %.5f deg\n", view_distinct,
	       view_dev_max);
	for (int i = 0; i < NVIEWS; i++) {
		xrDestroySwapchain(eyes[i].swapchain);
		vkDestroyBuffer(vk.device, eyes[i].staging, NULL);
		vkFreeMemory(vk.device, eyes[i].staging_mem, NULL);
	}
	xrDestroySpace(view_space);
	xrDestroySpace(local_space);
	xrDestroySession(session);
	vkDestroyCommandPool(vk.device, vk.pool, NULL);
	vkDestroyDevice(vk.device, NULL);
	vkDestroyInstance(vk.instance, NULL);
	xrDestroyInstance(g_instance);
	return 0;
}
