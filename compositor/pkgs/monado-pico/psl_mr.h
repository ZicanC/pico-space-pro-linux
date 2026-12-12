// SPDX-License-Identifier: BSL-1.0
/*!
 * @file
 * @brief  MR passthrough: alpha carried in a double-wide link frame (EXPERIMENTAL FORMAT).
 *
 * This carrier is this project's own convention (stages/stageB/docs/b18-mr-plan.md). How the
 * vendor gets alpha from the AP to Vivian is not known; the only thing borrowed from the
 * vendor is the number "twice the link width" of one AP-side property. It is not vendor
 * compatible.
 *
 *   PICO_SWAN_MR=1   (pico_swan driver and main compositor)
 *
 *   - the device's screen, and with it the image handed to the display, is twice as wide:
 *     bypass 7104x3840, dpu 8320x2176;
 *   - left half: the normal link frame, colour multiplied by alpha;
 *   - right half: the alpha image at the same positions, alpha in R, G and B.
 *     With DFS it goes through the same mesh, i.e. the same zones;
 *   - the DFS metadata row and the frame-number band are carriers, not picture: they are only
 *     drawn into the left half, and the right half is 255 at the positions they occupy, so
 *     that the model does not blend them with the camera image;
 *   - the driver offers XRT_BLEND_MODE_ALPHA_BLEND (first) and OPAQUE to applications.
 *
 * Values. "Multiplied" means the 8 bit value that reaches the display is the colour value
 * times alpha (on an sRGB target the shader converts so that this holds for the encoded
 * value): a half transparent white pixel is RGB 128 / alpha 128. The model's blend
 * "out = graphics + (1 - alpha) x camera" can then be done directly on the bytes. In the DFS
 * zones that are compressed the box filter averages these values in linear light, like it
 * does for an opaque picture.
 *
 * Where alpha comes from:
 *   - one projection layer (Monado's fast path): the layer's alpha channel when the layer has
 *     BLEND_TEXTURE_SOURCE_ALPHA, straight or premultiplied according to UNPREMULTIPLIED_ALPHA;
 *   - several layers, or a single layer that is not a projection layer: the layers are composed
 *     in order in linear light (upstream), and with MR the composed image keeps the composed
 *     alpha (mr-layer-alpha.patch): 0 where no layer draws;
 *   - 1 everywhere when the application selected the OPAQUE environment blend mode.
 *
 * Off by default; when off the mesh pass, the shader branch taken and the target size are the
 * same as without this file.
 */

#pragma once

#include "util/psl_dfs.h"

//! Set by the main compositor every frame: the application chose XRT_BLEND_MODE_OPAQUE. Defined in comp_render_gfx.c.
extern int psl_mr_env_blend_opaque;

static inline bool
psl_mr_on(void)
{
	static int state; // 0 = not looked yet, 1 = off, 2 = on
	if (state == 0) {
		state = psl_mr_env_on() ? 2 : 1;
	}
	return state == 2;
}
