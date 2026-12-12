// Copyright 2019, Collabora, Ltd.
// Copyright 2026, PICO Space Linux contributors.
// SPDX-License-Identifier: BSL-1.0
/*!
 * @file
 * @brief  Wayland DRM lease target that scans out through KMS dumb buffers.
 *
 * The regular Wayland direct-mode target (comp_window_direct_wayland.c) hands the leased DRM fd
 * to the Vulkan driver (VK_KHR_display + VK_EXT_acquire_drm_display). Drivers without a KMS
 * WSI cannot do that: Mesa's software rasterizer (lavapipe) has no VK_KHR_display at all.
 *
 * This target takes the same lease (wp_drm_lease_device_v1) but drives the leased connector
 * itself: it picks the mode, creates two dumb buffers, renders into an ordinary VkImage, reads
 * it back once per frame, copies it into the back buffer and page-flips. One CPU copy of the
 * whole frame per present, so it is for software rendering and bring-up, not for a product.
 *
 * Selected with XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB=1 (target identifier
 * "direct_wayland_dumb"); the connector is chosen with XRT_COMPOSITOR_WAYLAND_CONNECTOR like
 * the regular target.
 *
 * @ingroup comp_main
 */

#include <errno.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/mman.h>
#include <wayland-client.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

#include "drm-lease-v1-client-protocol.h"

#include "util/u_debug.h"
#include "util/u_misc.h"
#include "util/u_pacing.h"

#include "vk/vk_cmd_pool.h"

#include "main/comp_window.h"

DEBUG_GET_ONCE_OPTION(dumb_requested_connector, "XRT_COMPOSITOR_WAYLAND_CONNECTOR", NULL)

#define DUMB_MAX_CONNECTORS 16
#define DUMB_MAX_DEVICES 4
#define DUMB_FB_COUNT 2


/*
 *
 * Structs.
 *
 */

struct dumb_target;

struct dumb_lease_device
{
	struct dumb_target *dt;
	struct wp_drm_lease_device_v1 *device;
	int drm_fd;
	bool done;
};

struct dumb_lease_connector
{
	struct dumb_target *dt;
	struct dumb_lease_device *dev;
	struct wp_drm_lease_connector_v1 *connector;
	uint32_t id;
	char *name;
};

struct dumb_fb
{
	uint32_t handle;
	uint32_t fb_id;
	uint32_t pitch;
	uint64_t size;
	uint8_t *map;
};

struct dumb_target
{
	//! Base "class", so that we are a target the compositor can use.
	struct comp_target base;

	/*
	 * Wayland, the lease.
	 */
	struct wl_display *display;
	struct dumb_lease_device devices[DUMB_MAX_DEVICES];
	uint32_t device_count;
	struct dumb_lease_connector connectors[DUMB_MAX_CONNECTORS];
	uint32_t connector_count;
	struct dumb_lease_connector *selected;
	struct wp_drm_lease_v1 *lease;
	int leased_fd;
	bool lease_finished;

	/*
	 * KMS.
	 */
	uint32_t connector_id;
	uint32_t crtc_id;
	drmModeModeInfo mode;
	bool has_mode;
	struct dumb_fb fbs[DUMB_FB_COUNT];
	uint32_t back; //!< Index of the fb that is not on screen.
	bool crtc_set;
	bool flip_pending;

	/*
	 * Vulkan.
	 */
	bool has_init_vulkan;
	struct comp_target_image image;
	VkDeviceMemory image_memory;
	VkBuffer staging;
	VkDeviceMemory staging_memory;
	uint8_t *staging_map;
	struct vk_cmd_pool pool;
	bool has_pool;
	VkFence readback_fence;
	bool swap_rb; //!< Image is RGBA, the fb is XRGB8888 (bytes B, G, R, X).

	//! Compositor frame pacing helper.
	struct u_pacing_compositor *upc;

	uint64_t presented;
};


/*
 *
 * Wayland lease.
 *
 */

static void
lease_connector_name(void *data, struct wp_drm_lease_connector_v1 *conn, const char *name)
{
	struct dumb_lease_connector *c = data;
	free(c->name);
	c->name = strdup(name);
}

static void
lease_connector_description(void *data, struct wp_drm_lease_connector_v1 *conn, const char *description)
{}

static void
lease_connector_connector_id(void *data, struct wp_drm_lease_connector_v1 *conn, uint32_t connector_id)
{
	struct dumb_lease_connector *c = data;
	c->id = connector_id;
}

static void
lease_connector_done(void *data, struct wp_drm_lease_connector_v1 *conn)
{
	struct dumb_lease_connector *c = data;
	COMP_INFO(c->dt->base.c, "Leasable connector %s, id %u", c->name ? c->name : "?", c->id);
}

static void
lease_connector_withdrawn(void *data, struct wp_drm_lease_connector_v1 *conn)
{
	// Sent for the connector we lease as well (it is no longer available to others): nothing to do.
}

static const struct wp_drm_lease_connector_v1_listener lease_connector_listener = {
    .name = lease_connector_name,
    .description = lease_connector_description,
    .connector_id = lease_connector_connector_id,
    .done = lease_connector_done,
    .withdrawn = lease_connector_withdrawn,
};

static void
lease_device_drm_fd(void *data, struct wp_drm_lease_device_v1 *device, int fd)
{
	// A non-master fd for enumeration, we enumerate on the leased fd instead.
	close(fd);
}

static void
lease_device_connector(void *data, struct wp_drm_lease_device_v1 *device, struct wp_drm_lease_connector_v1 *conn)
{
	struct dumb_lease_device *dev = data;
	struct dumb_target *dt = dev->dt;

	if (dt->connector_count >= DUMB_MAX_CONNECTORS) {
		wp_drm_lease_connector_v1_destroy(conn);
		return;
	}

	struct dumb_lease_connector *c = &dt->connectors[dt->connector_count++];
	c->dt = dt;
	c->dev = dev;
	c->connector = conn;
	wp_drm_lease_connector_v1_add_listener(conn, &lease_connector_listener, c);
}

static void
lease_device_done(void *data, struct wp_drm_lease_device_v1 *device)
{
	struct dumb_lease_device *dev = data;
	dev->done = true;
}

static void
lease_device_released(void *data, struct wp_drm_lease_device_v1 *device)
{}

static const struct wp_drm_lease_device_v1_listener lease_device_listener = {
    .drm_fd = lease_device_drm_fd,
    .connector = lease_device_connector,
    .done = lease_device_done,
    .released = lease_device_released,
};

static void
registry_global(void *data, struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version)
{
	struct dumb_target *dt = data;

	if (strcmp(interface, wp_drm_lease_device_v1_interface.name) != 0 || dt->device_count >= DUMB_MAX_DEVICES) {
		return;
	}

	struct dumb_lease_device *dev = &dt->devices[dt->device_count++];
	dev->dt = dt;
	dev->drm_fd = -1;
	dev->device = (struct wp_drm_lease_device_v1 *)wl_registry_bind(registry, name, &wp_drm_lease_device_v1_interface, 1);
	wp_drm_lease_device_v1_add_listener(dev->device, &lease_device_listener, dev);
}

static void
registry_global_remove(void *data, struct wl_registry *registry, uint32_t name)
{}

static const struct wl_registry_listener registry_listener = {
    .global = registry_global,
    .global_remove = registry_global_remove,
};

static void
lease_fd(void *data, struct wp_drm_lease_v1 *lease, int32_t leased_fd)
{
	struct dumb_target *dt = data;
	COMP_DEBUG(dt->base.c, "Lease granted");
	dt->leased_fd = leased_fd;
}

static void
lease_finished(void *data, struct wp_drm_lease_v1 *lease)
{
	struct dumb_target *dt = data;
	COMP_WARN(dt->base.c, "The compositor ended the DRM lease");
	dt->lease_finished = true;
}

static const struct wp_drm_lease_v1_listener lease_listener = {
    .lease_fd = lease_fd,
    .finished = lease_finished,
};

static bool
target_init_pre_vulkan(struct comp_target *ct)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	dt->display = wl_display_connect(NULL);
	if (dt->display == NULL) {
		COMP_ERROR(ct->c, "Failed to connect to Wayland display");
		return false;
	}

	struct wl_registry *registry = wl_display_get_registry(dt->display);
	wl_registry_add_listener(registry, &registry_listener, dt);
	wl_display_roundtrip(dt->display);
	wl_registry_destroy(registry);

	if (dt->device_count == 0) {
		COMP_ERROR(ct->c, "Compositor is missing drm-lease support");
		return false;
	}

	// Devices send their connectors and then done; the connectors' own events follow in the same burst.
	for (uint32_t i = 0; i < dt->device_count; i++) {
		while (!dt->devices[i].done) {
			if (wl_display_dispatch(dt->display) == -1) {
				COMP_ERROR(ct->c, "wl_display_dispatch failed");
				return false;
			}
		}
	}
	wl_display_roundtrip(dt->display);

	const char *requested = debug_get_option_dumb_requested_connector();
	for (uint32_t i = 0; i < dt->connector_count; i++) {
		struct dumb_lease_connector *c = &dt->connectors[i];
		if (dt->selected == NULL && requested == NULL) {
			dt->selected = c;
		}
		if (requested != NULL && c->name != NULL && strcmp(requested, c->name) == 0) {
			dt->selected = c;
		}
	}
	if (dt->selected == NULL) {
		COMP_ERROR(ct->c, "No leasable connector%s%s (the compositor only offers non-desktop connectors)",
		           requested ? " named " : "", requested ? requested : "");
		return false;
	}
	COMP_INFO(ct->c, "Requesting lease of connector %s, id %u", dt->selected->name, dt->selected->id);

	struct wp_drm_lease_request_v1 *request = wp_drm_lease_device_v1_create_lease_request(dt->selected->dev->device);
	wp_drm_lease_request_v1_request_connector(request, dt->selected->connector);
	dt->lease = wp_drm_lease_request_v1_submit(request);
	wp_drm_lease_v1_add_listener(dt->lease, &lease_listener, dt);

	while (dt->leased_fd < 0 && !dt->lease_finished) {
		if (wl_display_dispatch(dt->display) == -1) {
			COMP_ERROR(ct->c, "wl_display_dispatch failed");
			return false;
		}
	}
	if (dt->lease_finished || dt->leased_fd < 0) {
		COMP_ERROR(ct->c, "Failed to lease connector %s", dt->selected->name);
		return false;
	}

	dt->connector_id = dt->selected->id;

	return true;
}


/*
 *
 * KMS.
 *
 */

static double
mode_refresh_hz(const drmModeModeInfo *m)
{
	if (m->htotal == 0 || m->vtotal == 0) {
		return (double)m->vrefresh;
	}
	return (double)m->clock * 1000.0 / ((double)m->htotal * (double)m->vtotal);
}

/*
 * Same rule as the Vulkan direct-mode targets (comp_window_direct.c): the mode with the size of
 * the device's screen whose refresh rate is closest to the nominal one; without such a mode the
 * connector's preferred mode.
 */
static bool
kms_choose_mode(struct dumb_target *dt, drmModeConnector *conn, uint32_t want_w, uint32_t want_h)
{
	struct comp_compositor *c = dt->base.c;
	const double nominal_hz =
	    c->settings.nominal_frame_interval_ns > 0 ? 1e9 / (double)c->settings.nominal_frame_interval_ns : 0.0;

	int exact = -1, preferred = -1;
	double exact_diff = 0.0;
	for (int i = 0; i < conn->count_modes; i++) {
		const drmModeModeInfo *m = &conn->modes[i];
		if (preferred < 0 && (m->type & DRM_MODE_TYPE_PREFERRED) != 0) {
			preferred = i;
		}
		if (m->hdisplay != want_w || m->vdisplay != want_h) {
			continue;
		}
		double diff = mode_refresh_hz(m) - nominal_hz;
		diff = diff < 0 ? -diff : diff;
		if (exact < 0 || diff < exact_diff) {
			exact = i;
			exact_diff = diff;
		}
	}

	if (conn->count_modes == 0) {
		COMP_ERROR(c, "Leased connector %u has no modes", conn->connector_id);
		return false;
	}

	int index;
	if (exact >= 0) {
		index = exact;
		COMP_INFO(c, "Choosing KMS direct mode %d: %dx%d@%.2f (matches the device's screen)", index,
		          conn->modes[index].hdisplay, conn->modes[index].vdisplay, mode_refresh_hz(&conn->modes[index]));
	} else {
		index = preferred >= 0 ? preferred : 0;
		COMP_WARN(c, "Choosing KMS direct mode %d: %dx%d@%.2f (no mode of the device's screen size %ux%u)", index,
		          conn->modes[index].hdisplay, conn->modes[index].vdisplay, mode_refresh_hz(&conn->modes[index]),
		          want_w, want_h);
	}

	dt->mode = conn->modes[index];
	dt->has_mode = true;

	return true;
}

static bool
kms_find_crtc(struct dumb_target *dt, drmModeRes *res, drmModeConnector *conn)
{
	// A lease normally holds exactly one CRTC.
	if (res->count_crtcs == 1) {
		dt->crtc_id = res->crtcs[0];
		return true;
	}

	for (int e = 0; e < conn->count_encoders && dt->crtc_id == 0; e++) {
		drmModeEncoder *enc = drmModeGetEncoder(dt->leased_fd, conn->encoders[e]);
		if (enc == NULL) {
			continue;
		}
		for (int i = 0; i < res->count_crtcs; i++) {
			if ((enc->possible_crtcs & (1u << i)) != 0) {
				dt->crtc_id = res->crtcs[i];
				break;
			}
		}
		drmModeFreeEncoder(enc);
	}

	return dt->crtc_id != 0;
}

static void
kms_destroy_fb(struct dumb_target *dt, struct dumb_fb *fb)
{
	if (fb->map != NULL) {
		munmap(fb->map, fb->size);
	}
	if (dt->leased_fd >= 0) {
		if (fb->fb_id != 0) {
			drmModeRmFB(dt->leased_fd, fb->fb_id);
		}
		if (fb->handle != 0) {
			struct drm_mode_destroy_dumb destroy = {.handle = fb->handle};
			drmIoctl(dt->leased_fd, DRM_IOCTL_MODE_DESTROY_DUMB, &destroy);
		}
	}
	U_ZERO(fb);
}

static bool
kms_create_fb(struct dumb_target *dt, struct dumb_fb *fb)
{
	struct comp_compositor *c = dt->base.c;
	int fd = dt->leased_fd;

	struct drm_mode_create_dumb create = {
	    .width = dt->mode.hdisplay,
	    .height = dt->mode.vdisplay,
	    .bpp = 32,
	};
	if (drmIoctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &create) != 0) {
		COMP_ERROR(c, "DRM_IOCTL_MODE_CREATE_DUMB failed: %s", strerror(errno));
		return false;
	}
	fb->handle = create.handle;
	fb->pitch = create.pitch;
	fb->size = create.size;

	// depth 24, bpp 32 = XRGB8888
	if (drmModeAddFB(fd, create.width, create.height, 24, 32, fb->pitch, fb->handle, &fb->fb_id) != 0) {
		COMP_ERROR(c, "drmModeAddFB failed: %s", strerror(errno));
		return false;
	}

	struct drm_mode_map_dumb map = {.handle = fb->handle};
	if (drmIoctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &map) != 0) {
		COMP_ERROR(c, "DRM_IOCTL_MODE_MAP_DUMB failed: %s", strerror(errno));
		return false;
	}
	void *ptr = mmap(NULL, fb->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)map.offset);
	if (ptr == MAP_FAILED) {
		COMP_ERROR(c, "mmap of the dumb buffer failed: %s", strerror(errno));
		return false;
	}
	fb->map = ptr;
	memset(fb->map, 0, fb->size);

	return true;
}

static bool
kms_init(struct dumb_target *dt, uint32_t want_w, uint32_t want_h)
{
	struct comp_compositor *c = dt->base.c;
	int fd = dt->leased_fd;

	drmModeRes *res = drmModeGetResources(fd);
	if (res == NULL) {
		COMP_ERROR(c, "drmModeGetResources on the leased fd failed: %s", strerror(errno));
		return false;
	}

	drmModeConnector *conn = drmModeGetConnector(fd, dt->connector_id);
	if (conn == NULL && res->count_connectors > 0) {
		conn = drmModeGetConnector(fd, res->connectors[0]);
	}
	if (conn == NULL) {
		COMP_ERROR(c, "The lease has no connector");
		drmModeFreeResources(res);
		return false;
	}
	dt->connector_id = conn->connector_id;

	bool ok = kms_choose_mode(dt, conn, want_w, want_h) && kms_find_crtc(dt, res, conn);
	if (ok) {
		COMP_INFO(c, "KMS scanout on the leased fd: connector %u, CRTC %u, %d CRTC(s) in the lease", dt->connector_id,
		          dt->crtc_id, res->count_crtcs);
	} else if (dt->has_mode) {
		COMP_ERROR(c, "The lease has no usable CRTC for connector %u", dt->connector_id);
	}
	drmModeFreeConnector(conn);
	drmModeFreeResources(res);
	if (!ok) {
		return false;
	}

	for (uint32_t i = 0; i < DUMB_FB_COUNT; i++) {
		if (!kms_create_fb(dt, &dt->fbs[i])) {
			return false;
		}
	}

	if (drmModeSetCrtc(fd, dt->crtc_id, dt->fbs[0].fb_id, 0, 0, &dt->connector_id, 1, &dt->mode) != 0) {
		COMP_ERROR(c, "drmModeSetCrtc failed: %s", strerror(errno));
		return false;
	}
	dt->crtc_set = true;
	dt->back = 1;

	return true;
}

static void
kms_page_flip_handler(int fd, unsigned int sequence, unsigned int tv_sec, unsigned int tv_usec, void *user_data)
{
	struct dumb_target *dt = user_data;
	dt->flip_pending = false;
}

//! Waits for the pending flip, at most @p timeout_ms.
static void
kms_wait_flip(struct dumb_target *dt, int timeout_ms)
{
	drmEventContext ev = {
	    .version = 2,
	    .page_flip_handler = kms_page_flip_handler,
	};

	while (dt->flip_pending) {
		struct pollfd pfd = {.fd = dt->leased_fd, .events = POLLIN};
		int n = poll(&pfd, 1, timeout_ms);
		if (n <= 0) {
			if (n < 0 && errno == EINTR) {
				continue;
			}
			COMP_WARN(dt->base.c, "No page flip event within %d ms", timeout_ms);
			dt->flip_pending = false;
			return;
		}
		drmHandleEvent(dt->leased_fd, &ev);
	}
}

static void
kms_show(struct dumb_target *dt)
{
	struct comp_compositor *c = dt->base.c;
	struct dumb_fb *fb = &dt->fbs[dt->back];
	const uint32_t w = dt->base.width, h = dt->base.height;

	for (uint32_t y = 0; y < h; y++) {
		const uint8_t *src = dt->staging_map + (size_t)y * w * 4;
		uint8_t *dst = fb->map + (size_t)y * fb->pitch;
		if (!dt->swap_rb) {
			memcpy(dst, src, (size_t)w * 4);
			continue;
		}
		for (uint32_t x = 0; x < w; x++) {
			dst[x * 4 + 0] = src[x * 4 + 2];
			dst[x * 4 + 1] = src[x * 4 + 1];
			dst[x * 4 + 2] = src[x * 4 + 0];
			dst[x * 4 + 3] = 0xff;
		}
	}

	kms_wait_flip(dt, 1000);

	if (drmModePageFlip(dt->leased_fd, dt->crtc_id, fb->fb_id, DRM_MODE_PAGE_FLIP_EVENT, dt) == 0) {
		dt->flip_pending = true;
		// Present is synchronous: the frame is on screen (and the other buffer free) when we return.
		kms_wait_flip(dt, 1000);
	} else {
		COMP_WARN(c, "drmModePageFlip failed (%s), falling back to drmModeSetCrtc", strerror(errno));
		if (drmModeSetCrtc(dt->leased_fd, dt->crtc_id, fb->fb_id, 0, 0, &dt->connector_id, 1, &dt->mode) != 0) {
			COMP_ERROR(c, "drmModeSetCrtc failed: %s", strerror(errno));
			return;
		}
	}

	dt->back = (dt->back + 1) % DUMB_FB_COUNT;
	if (dt->presented++ == 0) {
		COMP_INFO(c, "First frame on the leased connector: %ux%u, dumb buffer scanout", w, h);
	}
}


/*
 *
 * Target members.
 *
 */

static bool
target_init_post_vulkan(struct comp_target *ct, uint32_t preferred_width, uint32_t preferred_height)
{
	struct dumb_target *dt = (struct dumb_target *)ct;
	struct vk_bundle *vk = &ct->c->base.vk;

	dt->has_init_vulkan = true;

	VkResult ret = vk_cmd_pool_init(vk, &dt->pool, VK_COMMAND_POOL_CREATE_TRANSIENT_BIT);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "vk_cmd_pool_init: %s", vk_result_string(ret));
		return false;
	}
	dt->has_pool = true;

	VkFenceCreateInfo fence_info = {
	    .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO,
	    .flags = VK_FENCE_CREATE_SIGNALED_BIT,
	};
	ret = vk->vkCreateFence(vk->device, &fence_info, NULL, &dt->readback_fence);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "vkCreateFence: %s", vk_result_string(ret));
		return false;
	}

	return kms_init(dt, preferred_width, preferred_height);
}

static bool
target_check_ready(struct comp_target *ct)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	return dt->crtc_set && !dt->lease_finished;
}

static void
free_vulkan_images(struct dumb_target *dt)
{
	struct vk_bundle *vk = &dt->base.c->base.vk;

	if (dt->staging_map != NULL) {
		vk->vkUnmapMemory(vk->device, dt->staging_memory);
		dt->staging_map = NULL;
	}
	if (dt->staging != VK_NULL_HANDLE) {
		vk->vkDestroyBuffer(vk->device, dt->staging, NULL);
		dt->staging = VK_NULL_HANDLE;
	}
	if (dt->staging_memory != VK_NULL_HANDLE) {
		vk->vkFreeMemory(vk->device, dt->staging_memory, NULL);
		dt->staging_memory = VK_NULL_HANDLE;
	}
	if (dt->image.view != VK_NULL_HANDLE) {
		vk->vkDestroyImageView(vk->device, dt->image.view, NULL);
		dt->image.view = VK_NULL_HANDLE;
	}
	if (dt->image.handle != VK_NULL_HANDLE) {
		vk->vkDestroyImage(vk->device, dt->image.handle, NULL);
		dt->image.handle = VK_NULL_HANDLE;
	}
	if (dt->image_memory != VK_NULL_HANDLE) {
		vk->vkFreeMemory(vk->device, dt->image_memory, NULL);
		dt->image_memory = VK_NULL_HANDLE;
	}

	dt->base.image_count = 0;
	dt->base.images = NULL;
}

static void
target_create_images(struct comp_target *ct, const struct comp_target_create_images_info *create_info)
{
	struct dumb_target *dt = (struct dumb_target *)ct;
	struct vk_bundle *vk = &ct->c->base.vk;
	VkResult ret;

	assert(dt->has_init_vulkan);

	free_vulkan_images(dt);

	// The four 8-bit formats we can copy into an XRGB8888 buffer, in the compositor's order of preference.
	VkFormat format = VK_FORMAT_UNDEFINED;
	for (uint32_t i = 0; i < create_info->format_count && format == VK_FORMAT_UNDEFINED; i++) {
		switch (create_info->formats[i]) {
		case VK_FORMAT_B8G8R8A8_SRGB:
		case VK_FORMAT_B8G8R8A8_UNORM:
		case VK_FORMAT_R8G8B8A8_SRGB:
		case VK_FORMAT_R8G8B8A8_UNORM: format = create_info->formats[i]; break;
		default: break;
		}
	}
	if (format == VK_FORMAT_UNDEFINED) {
		COMP_ERROR(ct->c, "None of the compositor's formats is an 8-bit RGBA/BGRA format");
		return;
	}
	dt->swap_rb = format == VK_FORMAT_R8G8B8A8_SRGB || format == VK_FORMAT_R8G8B8A8_UNORM;

	// The image has the size of the mode: the fb is scanned out 1:1.
	VkExtent2D extent = {.width = dt->mode.hdisplay, .height = dt->mode.vdisplay};
	VkImageUsageFlags usage = create_info->image_usage | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;

	ret = vk_create_image_simple(vk, extent, format, usage, &dt->image_memory, &dt->image.handle);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "vk_create_image_simple: %s", vk_result_string(ret));
		free_vulkan_images(dt);
		return;
	}

	VkImageSubresourceRange range = {
	    .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
	    .baseMipLevel = 0,
	    .levelCount = 1,
	    .baseArrayLayer = 0,
	    .layerCount = 1,
	};
	ret = vk_create_view(vk, dt->image.handle, VK_IMAGE_VIEW_TYPE_2D, format, range, &dt->image.view);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "vk_create_view: %s", vk_result_string(ret));
		free_vulkan_images(dt);
		return;
	}

	VkDeviceSize size = (VkDeviceSize)extent.width * extent.height * 4;
	if (!vk_buffer_init(vk, size, VK_BUFFER_USAGE_TRANSFER_DST_BIT,
	                    VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, &dt->staging,
	                    &dt->staging_memory)) {
		COMP_ERROR(ct->c, "Failed to create the readback buffer");
		free_vulkan_images(dt);
		return;
	}
	void *ptr = NULL;
	ret = vk->vkMapMemory(vk->device, dt->staging_memory, 0, VK_WHOLE_SIZE, 0, &ptr);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "vkMapMemory: %s", vk_result_string(ret));
		free_vulkan_images(dt);
		return;
	}
	dt->staging_map = ptr;

	dt->base.image_count = 1;
	dt->base.images = &dt->image;
	dt->base.width = extent.width;
	dt->base.height = extent.height;
	dt->base.format = format;
	dt->base.final_layout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
	dt->base.surface_transform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;

	COMP_INFO(ct->c, "Dumb buffer target images: %ux%u, %s", extent.width, extent.height, vk_format_string(format));
}

static bool
target_has_images(struct comp_target *ct)
{
	return ct->images != NULL;
}

static VkResult
target_acquire(struct comp_target *ct, uint32_t *out_index)
{
	// One image, present is synchronous.
	*out_index = 0;

	return VK_SUCCESS;
}

static void
cmd_barrier(struct vk_bundle *vk,
            VkCommandBuffer cmd,
            VkImage image,
            VkImageLayout old_layout,
            VkImageLayout new_layout,
            VkAccessFlags src_access,
            VkAccessFlags dst_access,
            VkPipelineStageFlags src_stage,
            VkPipelineStageFlags dst_stage)
{
	VkImageMemoryBarrier barrier = {
	    .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
	    .srcAccessMask = src_access,
	    .dstAccessMask = dst_access,
	    .oldLayout = old_layout,
	    .newLayout = new_layout,
	    .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .image = image,
	    .subresourceRange =
	        {
	            .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
	            .levelCount = 1,
	            .layerCount = 1,
	        },
	};

	vk->vkCmdPipelineBarrier(cmd, src_stage, dst_stage, 0, 0, NULL, 0, NULL, 1, &barrier);
}

static VkResult
target_present(struct comp_target *ct,
               VkQueue queue,
               uint32_t index,
               uint64_t timeline_semaphore_value,
               int64_t desired_present_time_ns,
               int64_t present_slop_ns)
{
	struct dumb_target *dt = (struct dumb_target *)ct;
	struct vk_bundle *vk = &ct->c->base.vk;
	VkCommandBuffer cmd = VK_NULL_HANDLE;
	VkResult ret;

	if (dt->lease_finished) {
		return VK_ERROR_SURFACE_LOST_KHR;
	}

	/*
	 * Read the image back. Submitted to the same queue as the compositor's rendering, so it runs
	 * after it (submission order); the helper waits for it to finish.
	 */
	vk_cmd_pool_lock(&dt->pool);
	ret = vk_cmd_pool_create_and_begin_cmd_buffer_locked(vk, &dt->pool, VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
	                                                     &cmd);
	if (ret != VK_SUCCESS) {
		vk_cmd_pool_unlock(&dt->pool);
		COMP_ERROR(ct->c, "vk_cmd_pool_create_and_begin_cmd_buffer_locked: %s", vk_result_string(ret));
		return ret;
	}

	cmd_barrier(vk, cmd, dt->image.handle, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
	            VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT,
	            VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);

	VkBufferImageCopy region = {
	    .imageSubresource =
	        {
	            .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
	            .layerCount = 1,
	        },
	    .imageExtent = {.width = ct->width, .height = ct->height, .depth = 1},
	};
	vk->vkCmdCopyImageToBuffer(cmd, dt->image.handle, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, dt->staging, 1, &region);

	cmd_barrier(vk, cmd, dt->image.handle, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR,
	            VK_ACCESS_TRANSFER_READ_BIT, 0, VK_PIPELINE_STAGE_TRANSFER_BIT,
	            VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);

	ret = vk->vkEndCommandBuffer(cmd);
	if (ret == VK_SUCCESS) {
		ret = vk->vkResetFences(vk->device, 1, &dt->readback_fence);
	}
	if (ret == VK_SUCCESS) {
		VkSubmitInfo submit_info = {
		    .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
		    .commandBufferCount = 1,
		    .pCommandBuffers = &cmd,
		};
		ret = vk_cmd_submit_locked(vk, dt->pool.queue, 1, &submit_info, dt->readback_fence);
	}
	if (ret != VK_SUCCESS) {
		vk->vkFreeCommandBuffers(vk->device, dt->pool.pool, 1, &cmd);
		vk_cmd_pool_unlock(&dt->pool);
		COMP_ERROR(ct->c, "Submitting the readback failed: %s", vk_result_string(ret));
		return ret;
	}

	/*
	 * The copy sits behind the frame's rendering in the queue, and a software rasterizer can take
	 * many seconds for one frame of an HMD-sized target (more so when emulated): wait as long as
	 * it takes. (The helper that submits and waits gives up after ten seconds.)
	 */
	uint32_t waited_s = 0;
	do {
		ret = vk->vkWaitForFences(vk->device, 1, &dt->readback_fence, VK_TRUE, 1000ull * 1000ull * 1000ull);
		if (ret == VK_TIMEOUT && ++waited_s % 30 == 0) {
			COMP_WARN(ct->c, "Still waiting for the frame to render (%u s)", waited_s);
		}
	} while (ret == VK_TIMEOUT);
	vk->vkFreeCommandBuffers(vk->device, dt->pool.pool, 1, &cmd);
	vk_cmd_pool_unlock(&dt->pool);
	if (ret != VK_SUCCESS) {
		COMP_ERROR(ct->c, "Reading back the frame failed: %s", vk_result_string(ret));
		return ret;
	}

	kms_show(dt);

	return VK_SUCCESS;
}

static VkResult
target_wait_for_present(struct comp_target *ct, time_duration_ns timeout_ns)
{
	return VK_ERROR_EXTENSION_NOT_PRESENT;
}

static void
target_flush(struct comp_target *ct)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	// Keep the Wayland connection serviced: this is where the compositor tells us the lease ended.
	while (wl_display_prepare_read(dt->display) != 0) {
		wl_display_dispatch_pending(dt->display);
	}

	if (wl_display_flush(dt->display) < 0 && errno != EAGAIN) {
		wl_display_cancel_read(dt->display);
		return;
	}

	struct pollfd fds[] = {{.fd = wl_display_get_fd(dt->display), .events = POLLIN}};
	if (poll(fds, 1, 0) > 0) {
		wl_display_read_events(dt->display);
		wl_display_dispatch_pending(dt->display);
	} else {
		wl_display_cancel_read(dt->display);
	}
}

static void
target_calc_frame_pacing(struct comp_target *ct,
                         int64_t *out_frame_id,
                         int64_t *out_wake_up_time_ns,
                         int64_t *out_desired_present_time_ns,
                         int64_t *out_present_slop_ns,
                         int64_t *out_predicted_display_time_ns)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	int64_t frame_id = -1;
	int64_t wake_up_time_ns = 0;
	int64_t desired_present_time_ns = 0;
	int64_t present_slop_ns = 0;
	int64_t predicted_display_time_ns = 0;
	int64_t predicted_display_period_ns = 0;
	int64_t min_display_period_ns = 0;
	int64_t now_ns = os_monotonic_get_ns();

	u_pc_predict(dt->upc,                      //
	             now_ns,                       //
	             &frame_id,                    //
	             &wake_up_time_ns,             //
	             &desired_present_time_ns,     //
	             &present_slop_ns,             //
	             &predicted_display_time_ns,   //
	             &predicted_display_period_ns, //
	             &min_display_period_ns);      //

	*out_frame_id = frame_id;
	*out_wake_up_time_ns = wake_up_time_ns;
	*out_desired_present_time_ns = desired_present_time_ns;
	*out_predicted_display_time_ns = predicted_display_time_ns;
	*out_present_slop_ns = present_slop_ns;
}

static void
target_mark_timing_point(struct comp_target *ct, enum comp_target_timing_point point, int64_t frame_id, int64_t when_ns)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	switch (point) {
	case COMP_TARGET_TIMING_POINT_WAKE_UP: u_pc_mark_point(dt->upc, U_TIMING_POINT_WAKE_UP, frame_id, when_ns); break;
	case COMP_TARGET_TIMING_POINT_BEGIN: u_pc_mark_point(dt->upc, U_TIMING_POINT_BEGIN, frame_id, when_ns); break;
	case COMP_TARGET_TIMING_POINT_SUBMIT_BEGIN:
		u_pc_mark_point(dt->upc, U_TIMING_POINT_SUBMIT_BEGIN, frame_id, when_ns);
		break;
	case COMP_TARGET_TIMING_POINT_SUBMIT_END:
		u_pc_mark_point(dt->upc, U_TIMING_POINT_SUBMIT_END, frame_id, when_ns);
		break;
	default: assert(false);
	}
}

static VkResult
target_update_timings(struct comp_target *ct)
{
	return VK_SUCCESS; // No-op
}

static void
target_info_gpu(struct comp_target *ct, int64_t frame_id, int64_t gpu_start_ns, int64_t gpu_end_ns, int64_t when_ns)
{
	struct dumb_target *dt = (struct dumb_target *)ct;

	u_pc_info_gpu(dt->upc, frame_id, gpu_start_ns, gpu_end_ns, when_ns);
}

static void
target_set_title(struct comp_target *ct, const char *title)
{
	// No-op
}

static void
target_destroy(struct comp_target *ct)
{
	struct dumb_target *dt = (struct dumb_target *)ct;
	struct vk_bundle *vk = &ct->c->base.vk;

	if (dt->has_init_vulkan) {
		free_vulkan_images(dt);
		if (dt->readback_fence != VK_NULL_HANDLE) {
			vk->vkDestroyFence(vk->device, dt->readback_fence, NULL);
			dt->readback_fence = VK_NULL_HANDLE;
		}
		if (dt->has_pool) {
			vk_cmd_pool_destroy(vk, &dt->pool);
			dt->has_pool = false;
		}
		dt->has_init_vulkan = false;
	}

	if (dt->leased_fd >= 0 && dt->flip_pending) {
		kms_wait_flip(dt, 200);
	}
	for (uint32_t i = 0; i < DUMB_FB_COUNT; i++) {
		kms_destroy_fb(dt, &dt->fbs[i]);
	}
	if (dt->leased_fd >= 0) {
		close(dt->leased_fd);
		dt->leased_fd = -1;
	}

	if (dt->lease != NULL) {
		wp_drm_lease_v1_destroy(dt->lease);
	}
	for (uint32_t i = 0; i < dt->connector_count; i++) {
		wp_drm_lease_connector_v1_destroy(dt->connectors[i].connector);
		free(dt->connectors[i].name);
	}
	for (uint32_t i = 0; i < dt->device_count; i++) {
		wp_drm_lease_device_v1_destroy(dt->devices[i].device);
	}
	if (dt->display != NULL) {
		wl_display_flush(dt->display);
		wl_display_disconnect(dt->display);
	}

	u_pc_destroy(&dt->upc);

	free(dt);
}

static struct comp_target *
target_create(struct comp_compositor *c)
{
	struct dumb_target *dt = U_TYPED_CALLOC(struct dumb_target);

	dt->base.name = "wayland-direct-dumb";
	dt->base.init_pre_vulkan = target_init_pre_vulkan;
	dt->base.init_post_vulkan = target_init_post_vulkan;
	dt->base.check_ready = target_check_ready;
	dt->base.create_images = target_create_images;
	dt->base.has_images = target_has_images;
	dt->base.acquire = target_acquire;
	dt->base.present = target_present;
	dt->base.wait_for_present = target_wait_for_present;
	dt->base.flush = target_flush;
	dt->base.calc_frame_pacing = target_calc_frame_pacing;
	dt->base.mark_timing_point = target_mark_timing_point;
	dt->base.update_timings = target_update_timings;
	dt->base.info_gpu = target_info_gpu;
	dt->base.set_title = target_set_title;
	dt->base.destroy = target_destroy;
	dt->base.c = c;
	dt->base.wait_for_present_supported = false;
	dt->base.surface_transform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR;

	dt->leased_fd = -1;

	uint64_t now_ns = os_monotonic_get_ns();
	u_pc_fake_create(c->settings.nominal_frame_interval_ns, now_ns, &dt->upc);

	return &dt->base;
}


/*
 *
 * Factory
 *
 */

static bool
factory_detect(const struct comp_target_factory *ctf, struct comp_compositor *c)
{
	return false;
}

static bool
factory_create_target(const struct comp_target_factory *ctf, struct comp_compositor *c, struct comp_target **out_ct)
{
	struct comp_target *ct = target_create(c);
	if (ct == NULL) {
		return false;
	}

	*out_ct = ct;

	return true;
}

const struct comp_target_factory comp_target_factory_direct_wayland_dumb = {
    .name = "Wayland Direct-Mode (KMS dumb buffers)",
    .identifier = "direct_wayland_dumb",
    .requires_vulkan_for_create = false,
    .is_deferred = false,
    .required_instance_version = 0,
    .required_instance_extensions = NULL,
    .required_instance_extension_count = 0,
    .optional_device_extensions = NULL,
    .optional_device_extension_count = 0,
    .detect = factory_detect,
    .create_target = factory_create_target,
};
