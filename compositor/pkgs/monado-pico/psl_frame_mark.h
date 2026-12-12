// SPDX-License-Identifier: BSL-1.0
/*!
 * @file
 * @brief  Frame-number marker band on the compositor's final target (test mode only).
 *
 * Implements the pixel encoding of stages/stageB/docs/b11-frame-interface.md section 3,
 * written from that specification (not from the reference decoder):
 *
 *   64 cells of cell x cell pixels in one row at the top-left (or bottom-left) corner of the
 *   image that is handed to the display; white = 1, black = 0; cell i carries bit i, most
 *   significant bit of each byte first. The 8 bytes are
 *     0     magic 0x5A
 *     1     version (1) << 4 | kind (0 = "in": a frame the compositor hands to the display)
 *     2..5  frame number, unsigned 32 bit, big endian
 *     6     flags (0)
 *     7     CRC-8 over bytes 0..6 (polynomial 0x07, init 0, no reflection, no final xor)
 *
 * The band is drawn with vkCmdClearAttachments inside the render pass of the final target,
 * after the distortion meshes: it is not scaled, rotated or cropped, and both the Wayland
 * window target and the DRM lease targets get it because they share this render pass.
 *
 * Off by default. With PSL_FRAME_MARK unset (or 0) psl_frame_mark_draw() returns before it
 * touches the command buffer, so the output is the same as without this file.
 *
 *   PSL_FRAME_MARK=1           draw the band
 *   PSL_FRAME_MARK_CELL=<n>    cell size in pixels, 2..64 (default 8)
 *   PSL_FRAME_MARK_ORIGIN=tl|bl  top-left (default) or bottom-left
 *
 * The frame number starts at 1 and goes up by one for every frame this process draws to the
 * target; it is never reused within one run of the service. Every number is also logged
 * ("PSL frame mark: frame <n> ..."), as the independent channel of section 3.4.
 */

#pragma once

#include "util/u_debug.h"
#include "util/u_logging.h"
#include "vk/vk_helpers.h"

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define PSL_FRAME_MARK_BYTES 8
#define PSL_FRAME_MARK_CELLS (PSL_FRAME_MARK_BYTES * 8)
#define PSL_FRAME_MARK_MAGIC 0x5A
#define PSL_FRAME_MARK_VERSION 1
#define PSL_FRAME_MARK_KIND_IN 0

DEBUG_GET_ONCE_BOOL_OPTION(psl_frame_mark, "PSL_FRAME_MARK", false)
DEBUG_GET_ONCE_NUM_OPTION(psl_frame_mark_cell, "PSL_FRAME_MARK_CELL", 8)
DEBUG_GET_ONCE_OPTION(psl_frame_mark_origin, "PSL_FRAME_MARK_ORIGIN", "tl")

static struct
{
	//! 0 = not looked at the environment yet, 1 = off, 2 = on.
	int state;
	uint32_t cell;
	bool bottom;
	//! Number of the last frame that was marked.
	uint32_t frame_no;
	bool warned_size;
	PFN_vkCmdClearAttachments clear_attachments;
} psl_frame_mark_state;

static inline uint8_t
psl_frame_mark_crc8(const uint8_t *data, size_t len)
{
	uint8_t crc = 0;
	for (size_t i = 0; i < len; i++) {
		crc ^= data[i];
		for (int b = 0; b < 8; b++) {
			crc = (crc & 0x80) ? (uint8_t)((crc << 1) ^ 0x07) : (uint8_t)(crc << 1);
		}
	}
	return crc;
}

static inline void
psl_frame_mark_encode(uint32_t frame_no, uint8_t kind, uint8_t out[PSL_FRAME_MARK_BYTES])
{
	out[0] = PSL_FRAME_MARK_MAGIC;
	out[1] = (uint8_t)((PSL_FRAME_MARK_VERSION << 4) | (kind & 0x0F));
	out[2] = (uint8_t)(frame_no >> 24);
	out[3] = (uint8_t)(frame_no >> 16);
	out[4] = (uint8_t)(frame_no >> 8);
	out[5] = (uint8_t)frame_no;
	out[6] = 0;
	out[7] = psl_frame_mark_crc8(out, 7);
}

static inline bool
psl_frame_mark_enabled(struct vk_bundle *vk)
{
	if (psl_frame_mark_state.state != 0) {
		return psl_frame_mark_state.state == 2;
	}
	psl_frame_mark_state.state = 1;
	if (!debug_get_bool_option_psl_frame_mark()) {
		return false;
	}

	long cell = debug_get_num_option_psl_frame_mark_cell();
	const char *origin = debug_get_option_psl_frame_mark_origin();
	if (cell < 2 || cell > 64) {
		U_LOG_IFL_E(U_LOGGING_INFO, "PSL frame mark: PSL_FRAME_MARK_CELL=%ld is not in 2..64, band stays off", cell);
		return false;
	}
	if (strcmp(origin, "tl") != 0 && strcmp(origin, "bl") != 0) {
		U_LOG_IFL_E(U_LOGGING_INFO, "PSL frame mark: PSL_FRAME_MARK_ORIGIN=%s is not tl or bl, band stays off",
		            origin);
		return false;
	}
	psl_frame_mark_state.clear_attachments =
	    (PFN_vkCmdClearAttachments)vk->vkGetDeviceProcAddr(vk->device, "vkCmdClearAttachments");
	if (psl_frame_mark_state.clear_attachments == NULL) {
		U_LOG_IFL_E(U_LOGGING_INFO, "PSL frame mark: no vkCmdClearAttachments, band stays off");
		return false;
	}
	psl_frame_mark_state.cell = (uint32_t)cell;
	psl_frame_mark_state.bottom = strcmp(origin, "bl") == 0;
	psl_frame_mark_state.state = 2;
	U_LOG_IFL_I(U_LOGGING_INFO, "PSL frame mark: on, cell %u, origin %s, kind in, first frame number 1",
	            psl_frame_mark_state.cell, origin);
	return true;
}

/*!
 * Draw the band for the next frame number. Must be called inside the render pass of the
 * final target (colour attachment 0, render area = the whole image), after everything else
 * has been drawn. @p extent is the size of that image.
 */
static inline void
psl_frame_mark_draw(struct vk_bundle *vk, VkCommandBuffer cmd, VkExtent2D extent)
{
	if (!psl_frame_mark_enabled(vk)) {
		return;
	}

	const uint32_t cell = psl_frame_mark_state.cell;
	if (extent.width < cell * PSL_FRAME_MARK_CELLS || extent.height < cell) {
		if (!psl_frame_mark_state.warned_size) {
			psl_frame_mark_state.warned_size = true;
			U_LOG_IFL_W(U_LOGGING_INFO,
			            "PSL frame mark: target %ux%u is smaller than the band (%ux%u), not drawing; use "
			            "PSL_FRAME_MARK_CELL",
			            extent.width, extent.height, cell * PSL_FRAME_MARK_CELLS, cell);
		}
		return;
	}

	// Numbers are never reused: after 2^32 - 1 frames (1.5 years at 90 Hz) the band stops.
	if (psl_frame_mark_state.frame_no == UINT32_MAX) {
		return;
	}
	const uint32_t frame_no = ++psl_frame_mark_state.frame_no;

	uint8_t bytes[PSL_FRAME_MARK_BYTES];
	psl_frame_mark_encode(frame_no, PSL_FRAME_MARK_KIND_IN, bytes);

	const int32_t y0 = psl_frame_mark_state.bottom ? (int32_t)(extent.height - cell) : 0;

	// The whole band black first, then one white rectangle per run of 1 bits.
	const VkClearAttachment black = {
	    .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
	    .colorAttachment = 0,
	    .clearValue = {.color = {.float32 = {0.0f, 0.0f, 0.0f, 1.0f}}},
	};
	const VkClearAttachment white = {
	    .aspectMask = VK_IMAGE_ASPECT_COLOR_BIT,
	    .colorAttachment = 0,
	    .clearValue = {.color = {.float32 = {1.0f, 1.0f, 1.0f, 1.0f}}},
	};
	const VkClearRect band = {
	    .rect = {.offset = {0, y0}, .extent = {cell * PSL_FRAME_MARK_CELLS, cell}},
	    .baseArrayLayer = 0,
	    .layerCount = 1,
	};
	psl_frame_mark_state.clear_attachments(cmd, 1, &black, 1, &band);

	VkClearRect runs[PSL_FRAME_MARK_CELLS / 2 + 1];
	uint32_t run_count = 0;
	for (uint32_t i = 0; i < PSL_FRAME_MARK_CELLS;) {
		if (((bytes[i / 8] >> (7 - (i % 8))) & 1) == 0) {
			i++;
			continue;
		}
		uint32_t start = i;
		while (i < PSL_FRAME_MARK_CELLS && ((bytes[i / 8] >> (7 - (i % 8))) & 1) != 0) {
			i++;
		}
		runs[run_count++] = (VkClearRect){
		    .rect = {.offset = {(int32_t)(start * cell), y0}, .extent = {(i - start) * cell, cell}},
		    .baseArrayLayer = 0,
		    .layerCount = 1,
		};
	}
	if (run_count > 0) {
		psl_frame_mark_state.clear_attachments(cmd, 1, &white, run_count, runs);
	}

	U_LOG_IFL_I(U_LOGGING_INFO, "PSL frame mark: frame %u bytes %02x%02x%02x%02x%02x%02x%02x%02x target %ux%u",
	            frame_no, bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
	            extent.width, extent.height);
}
