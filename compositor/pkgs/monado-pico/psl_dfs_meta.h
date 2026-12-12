// SPDX-License-Identifier: BSL-1.0
/*!
 * @file
 * @brief  DPU link mode: the in-frame metadata row on the compositor's final target (EXPERIMENTAL FORMAT).
 *
 * Structure, pixel encoding and CRC are in psl_dfs.h ("AP n" = section n of
 * research/reverse-engineering/b15-dfs-ap-side.md). This file only puts the 1376 pixels of
 * each eye into the frame, AP 6:
 *
 *   one row; the left eye's structure in columns 0..1375, the right eye's in columns
 *   w/2..w/2+1375; R and G carry the two bits of a pixel, B = R and G, alpha 0; the other
 *   columns of that row are not written and keep the picture.
 *
 * Which row: PICO_SWAN_DFS_META_ROW=top (default) or bottom. ASSUMPTION, AP 6 has no evidence.
 *
 * Drawn with vkCmdClearAttachments inside the render pass of the final target after the
 * distortion meshes (and after the frame-number band, so the row always survives), which is
 * where the vendor compositor draws it too (AP 6: a separate pass after the distortion pass).
 * Shared by the Wayland window target and the DRM lease targets.
 *
 * With PICO_SWAN_MR=1 the target is twice as wide (psl_mr.h): the row is written into the left
 * (RGB) half exactly as above, and the right (alpha) half gets 255 at the positions the row
 * occupies (those pixels of the left half are a carrier, not picture: they must not be blended
 * with the camera image).
 *
 * Off unless PICO_SWAN_DFS=1 and the target is the dpu link frame; when off no Vulkan command
 * is issued.
 */

#pragma once

#include "util/psl_dfs.h"
#include "util/u_logging.h"
#include "vk/vk_helpers.h"

static struct
{
	//! 0 = not looked at the environment yet, 1 = off, 2 = on.
	int state;
	struct psl_dfs_config cfg;
	uint16_t words[PSL_DFS_WORDS];
	bool warned_size;
	bool logged;
	bool mr;
	PFN_vkCmdClearAttachments clear_attachments;
} psl_dfs_meta_state;

static inline bool
psl_dfs_meta_enabled(struct vk_bundle *vk)
{
	if (psl_dfs_meta_state.state != 0) {
		return psl_dfs_meta_state.state == 2;
	}
	psl_dfs_meta_state.state = 1;

	char warn[256];
	psl_dfs_config_from_env(&psl_dfs_meta_state.cfg, warn, sizeof(warn));
	if (!psl_dfs_meta_state.cfg.on) {
		return false;
	}
	if (warn[0] != '\0') {
		U_LOG_IFL_W(U_LOGGING_INFO, "PSL DFS meta: %s", warn);
	}
	psl_dfs_meta_state.clear_attachments =
	    (PFN_vkCmdClearAttachments)vk->vkGetDeviceProcAddr(vk->device, "vkCmdClearAttachments");
	if (psl_dfs_meta_state.clear_attachments == NULL) {
		U_LOG_IFL_E(U_LOGGING_INFO, "PSL DFS meta: no vkCmdClearAttachments, metadata row stays off");
		return false;
	}
	psl_dfs_build_words(&psl_dfs_meta_state.cfg, psl_dfs_meta_state.words);
	psl_dfs_meta_state.mr = psl_mr_env_on();
	psl_dfs_meta_state.state = 2;
	return true;
}

//! True when the mesh shader has to box filter (the picture is DFS compressed).
static inline bool
psl_dfs_meta_active(struct vk_bundle *vk, VkExtent2D extent)
{
	if (!psl_dfs_meta_enabled(vk)) {
		return false;
	}
	const struct psl_dfs_config *cfg = &psl_dfs_meta_state.cfg;
	return extent.width == (uint32_t)((psl_dfs_meta_state.mr ? 4 : 2) * cfg->hor.v * cfg->hor.tile) &&
	       extent.height == (uint32_t)(cfg->ver.v * cfg->ver.tile);
}

/*!
 * Draw the metadata row. Must be called inside the render pass of the final target (colour
 * attachment 0, render area = the whole image), after everything else has been drawn.
 */
static inline void
psl_dfs_meta_draw(struct vk_bundle *vk, VkCommandBuffer cmd, VkExtent2D extent)
{
	if (!psl_dfs_meta_enabled(vk)) {
		return;
	}
	const struct psl_dfs_config *cfg = &psl_dfs_meta_state.cfg;
	if (!psl_dfs_meta_active(vk, extent)) {
		if (!psl_dfs_meta_state.warned_size) {
			psl_dfs_meta_state.warned_size = true;
			U_LOG_IFL_W(U_LOGGING_INFO,
			            "PSL DFS meta: target %ux%u is not the dpu link frame %dx%d, no metadata row "
			            "(PICO_SWAN_DFS only works with PICO_SWAN_DISPLAY_MODE=dpu)",
			            extent.width, extent.height, (psl_dfs_meta_state.mr ? 4 : 2) * cfg->hor.v * cfg->hor.tile,
			            cfg->ver.v * cfg->ver.tile);
		}
		return;
	}

	const uint16_t *w = psl_dfs_meta_state.words;
	// Width of the link frame proper (the left half of the target with MR).
	const uint32_t link_w = psl_dfs_meta_state.mr ? extent.width / 2 : extent.width;
	const int32_t y = cfg->meta_bottom ? (int32_t)extent.height - 1 : 0;

	// One clear call per pixel value (AP 5.2), one rectangle per run of equal pixels, both eyes.
	static const float colors[4][4] = {
	    {0.0f, 0.0f, 0.0f, 0.0f}, // 00
	    {1.0f, 0.0f, 0.0f, 0.0f}, // bit 0 -> R
	    {0.0f, 1.0f, 0.0f, 0.0f}, // bit 1 -> G
	    {1.0f, 1.0f, 1.0f, 0.0f}, // both -> R, G and the redundant B
	};
	static VkClearRect rects[2 * PSL_DFS_PIXELS];
	for (int val = 0; val < 4; val++) {
		uint32_t count = 0;
		for (int eye = 0; eye < 2; eye++) {
			const int32_t x0 = eye == 0 ? 0 : (int32_t)(link_w / 2); // AP 6
			for (int n = 0; n < PSL_DFS_PIXELS;) {
				if (psl_dfs_pixel_bits(w, n) != val) {
					n++;
					continue;
				}
				const int start = n;
				while (n < PSL_DFS_PIXELS && psl_dfs_pixel_bits(w, n) == val) {
					n++;
				}
				rects[count++] = (VkClearRect){
				    .rect = {.offset = {x0 + start, y}, .extent = {(uint32_t)(n - start), 1}},
				    .baseArrayLayer = 0,
				    .layerCount = 1,
				};
			}
		}
		if (count == 0) {
			continue;
		}
		const VkClearAttachment att = {
		    .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
		    .colorAttachment = 0,
		    .clearValue = {.color = {.float32 = {colors[val][0], colors[val][1], colors[val][2],
		                                         colors[val][3]}}},
		};
		psl_dfs_meta_state.clear_attachments(cmd, 1, &att, count, rects);
	}

	if (psl_dfs_meta_state.mr) {
		// MR: the alpha half is 255 where the row is (b18-mr-plan.md).
		const VkClearAttachment opaque = {
		    .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
		    .colorAttachment = 0,
		    .clearValue = {.color = {.float32 = {1.0f, 1.0f, 1.0f, 1.0f}}},
		};
		const VkClearRect spans[2] = {
		    {.rect = {.offset = {(int32_t)link_w, y}, .extent = {PSL_DFS_PIXELS, 1}}, .baseArrayLayer = 0, .layerCount = 1},
		    {.rect = {.offset = {(int32_t)(link_w + link_w / 2), y}, .extent = {PSL_DFS_PIXELS, 1}},
		     .baseArrayLayer = 0,
		     .layerCount = 1},
		};
		psl_dfs_meta_state.clear_attachments(cmd, 1, &opaque, 2, spans);
	}

	if (!psl_dfs_meta_state.logged) {
		psl_dfs_meta_state.logged = true;
		char hex[PSL_DFS_WORDS * 4 + 1];
		for (int i = 0; i < PSL_DFS_WORDS; i++) {
			// Byte order of the structure: little endian.
			snprintf(hex + 4 * i, 5, "%02x%02x", w[i] & 0xFF, w[i] >> 8);
		}
		const char *mark = getenv("PSL_FRAME_MARK");
		const char *origin = getenv("PSL_FRAME_MARK_ORIGIN");
		const bool mark_bottom = origin != NULL && strcmp(origin, "bl") == 0;
		if (psl_dfs_env_true(mark) && mark_bottom == cfg->meta_bottom) {
			U_LOG_IFL_W(U_LOGGING_INFO,
			            "PSL DFS meta: the frame-number band is on the same edge as the metadata row; "
			            "the row is drawn on top of it. Use PSL_FRAME_MARK_ORIGIN=%s",
			            cfg->meta_bottom ? "tl" : "bl");
		}
		U_LOG_IFL_I(U_LOGGING_INFO,
		            "PSL DFS meta: on (experimental format), row %s (y=%d), %d pixels per eye at x=0 and x=%u, "
		            "constants 0x020-0x037 %s, crc %04x%04x",
		            cfg->meta_bottom ? "bottom" : "top", y, PSL_DFS_PIXELS, link_w / 2,
		            cfg->consts_set ? "from PICO_SWAN_DFS_META_CONST" : "placeholder zeros", w[3], w[2]);
		U_LOG_IFL_I(U_LOGGING_INFO, "PSL DFS meta: words %s", hex);
	}
}
