// SPDX-License-Identifier: BSL-1.0
/*!
 * @file
 * @brief  DPU link mode: DFS zones and the in-frame metadata structure (EXPERIMENTAL FORMAT).
 *
 * Written from research/reverse-engineering/b15-dfs-ap-side.md (the AP-side record, called
 * "AP" below) and from nothing else. The format has only been read out of AP-side binaries;
 * no frame of the vendor system and no device has confirmed it. It is NOT vendor compatible
 * until that has happened. Every number below names the section of the record it comes from;
 * what the record does not give is marked ASSUMPTION or PLACEHOLDER.
 *
 * This file is plain C without Monado or Vulkan dependencies, so the same code can be
 * compiled into a host test (compositor/tests/host/dfs-selftest.c).
 *
 * Link frame (AP 2): 4160x2176, both eyes side by side, 2080x2176 each. Each eye is the
 * 3552x3840 panel image compressed in 5x5 zones (AP 3): per axis a 1:1 centre zone, a 2:1
 * zone on either side and a 4:1 zone at either end, aligned to blocks of 32 pixels.
 *
 * Axis naming (AP 3.3): the pampas.yaml "x_*" block counts describe the VERTICAL axis of the
 * link frame (2176 compressed, 3840 expanded), "y_*" the HORIZONTAL axis (2080 / 3552). To
 * keep that from being misread this file calls the axes "hor" and "ver".
 *
 * Environment (read by the pico_swan driver for the mesh and by the main compositor for the
 * metadata row; all off / default unless set):
 *   PICO_SWAN_DFS=1                 encode. Only takes effect in the dpu link mode.
 *   PICO_SWAN_DFS_META_ROW=top|bottom
 *                                   row of the link frame that carries the metadata.
 *                                   ASSUMPTION, default top: AP 6 gives "GL window row h-1"
 *                                   and no evidence which buffer row that is.
 *   PICO_SWAN_DFS_MIRROR=none|x|y|xy
 *                                   mirror the eye image inside its half of the link frame.
 *                                   ASSUMPTION, default none: AP 4 has no evidence.
 *                                   (Rotation is the existing PICO_SWAN_VIEW_ROT; its
 *                                   direction is equally without evidence, AP 4.)
 *   PICO_SWAN_DFS_GAZE=<gx>,<gy>    fixed gaze point in screen NDC, -1..1 (default 0,0).
 *                                   ASSUMPTION: without eye tracking the zones are centred.
 *                                   AP 3.6: what the vendor sends without gaze data is not
 *                                   known; g = 0 is only what the algorithm gives for 0.
 *   PICO_SWAN_DFS_META_CONST=<12 numbers>
 *                                   the 12 u16 at 0x020..0x037 of the metadata. Their
 *                                   meaning is unknown (AP 5). PLACEHOLDER default: all 0.
 *                                   The values the vendor sends are deliberately not in
 *                                   this file.
 *
 * MR (see psl_mr.h; the carrier is this project's own experimental convention,
 * stages/stageB/docs/b18-mr-plan.md, not something read from the vendor):
 *   PICO_SWAN_MR=1                  the link frame is twice as wide: left half premultiplied RGB,
 *                                   right half the alpha image. The metadata row is only written
 *                                   into the left half; the right half is 255 where it is.
 */

#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PSL_DFS_STRUCT_BYTES 0x158                   //!< AP 5: structure size
#define PSL_DFS_WORDS (PSL_DFS_STRUCT_BYTES / 2)     //!< AP 5: 172 little endian u16
#define PSL_DFS_PIXELS (PSL_DFS_WORDS * 8)           //!< AP 5.2: 8 pixels per u16 = 1376
#define PSL_DFS_MAGIC 0x00F0                         //!< AP 5: start (0x000) and end (0x150) marker
#define PSL_DFS_CRC_START 0x008                      //!< AP 5.1: CRC32 covers 0x008..0x14f
#define PSL_DFS_CRC_END 0x150
#define PSL_DFS_CONST_COUNT 12                       //!< AP 5: 0x020..0x037, meaning unknown

/*!
 * One axis. Unit of v, u and c[]: blocks of `tile` pixels of the compressed image.
 */
struct psl_dfs_axis
{
	int t1;     //!< *_time1_tiles: blocks of the 1:1 zone
	int h2;     //!< *_half_time2_tiles: blocks of each 2:1 zone when centred
	int h4;     //!< *_half_time4_tiles: blocks of each 4:1 zone when centred
	int tile;   //!< *_tile_size, pixels
	int border; //!< *_border: least blocks the 2:1 zone keeps when the gaze is at the edge
	int v;      //!< compressed size in blocks (AP 3.2: t1 + 2 (h2 + h4))
	int u;      //!< expanded size in blocks (AP 3.2: t1 + 4 h2 + 8 h4)
	int c[4];   //!< right ends of zones 0..3 in the compressed image, blocks (AP 3.5)
};

struct psl_dfs_config
{
	bool on;
	bool meta_bottom;
	bool mirror_x, mirror_y;
	double gaze_x, gaze_y;
	uint16_t consts[PSL_DFS_CONST_COUNT];
	bool consts_set;
	struct psl_dfs_axis hor; //!< horizontal axis of the link frame = yaml y_* (AP 3.3)
	struct psl_dfs_axis ver; //!< vertical axis of the link frame = yaml x_* (AP 3.3)
};

//! Zoom factor (expanded / compressed) of the five zones, AP 3.2.
static const int psl_dfs_zone_factor[5] = {4, 2, 1, 2, 4};

static inline void
psl_dfs_axis_init(struct psl_dfs_axis *a, int t1, int h2, int h4, int tile, int border)
{
	a->t1 = t1;
	a->h2 = h2;
	a->h4 = h4;
	a->tile = tile;
	a->border = border;
	a->v = t1 + 2 * (h2 + h4);
	a->u = t1 + 4 * h2 + 8 * h4;
	// Centred zones (the result of psl_dfs_axis_update(a, 0)).
	a->c[0] = h4;
	a->c[1] = h4 + h2;
	a->c[2] = h4 + h2 + t1;
	a->c[3] = h4 + 2 * h2 + t1;
}

//! Round to nearest, halves away from zero (AP 3.5).
static inline int
psl_dfs_round(double v)
{
	return v >= 0 ? (int)(v + 0.5) : -(int)(-v + 0.5);
}

/*!
 * Move the zones to the gaze coordinate g (-1..1) of this axis: AP 3.5, UpdateCompressedBoundaries.
 * The 1:1 zone keeps its size, the two 2:1 zones together stay 2 h2 blocks and the two 4:1
 * zones together 2 h4 blocks, so the compressed size does not change.
 */
static inline void
psl_dfs_axis_update(struct psl_dfs_axis *a, double g)
{
	const int t1 = a->t1, h2 = a->h2, v = a->v, u = a->u, b = a->border;
	const double center = (g + 1.0) * 0.5 * u;
	const double half = t1 / 2.0;
	int c0, c1, c2, c3;
	if (g > 0) {
		const double e = center + half;
		if (e >= u - 2 * b) {
			c3 = v;
			c2 = v - b;
		} else if (e + 2 * h2 > u) {
			c3 = v;
			c2 = v - psl_dfs_round((u - e) * 0.5);
		} else {
			c3 = v - psl_dfs_round((u - (e + 2 * h2)) * 0.25);
			c2 = c3 - h2;
		}
		c1 = c2 - t1;
		c0 = c1 + (c3 - c2) - 2 * h2;
	} else {
		const double s = center - half;
		if (s <= 2 * b) {
			c0 = 0;
			c1 = b;
		} else if (s < 2 * h2) {
			c0 = 0;
			c1 = psl_dfs_round(s * 0.5);
		} else {
			c0 = psl_dfs_round((s - 2 * h2) * 0.25);
			c1 = c0 + h2;
		}
		c2 = c1 + t1;
		c3 = c0 + 2 * h2 + t1;
	}
	a->c[0] = c0;
	a->c[1] = c1;
	a->c[2] = c2;
	a->c[3] = c3;
}

//! Right ends of the five zones in the compressed image, pixels (AP 3.5).
static inline void
psl_dfs_axis_compressed_px(const struct psl_dfs_axis *a, int out[5])
{
	for (int i = 0; i < 4; i++) {
		out[i] = a->c[i] * a->tile;
	}
	out[4] = a->v * a->tile;
}

//! Right ends of the five zones in the expanded image, pixels (AP 3.5, GetUncompressedBoundaries).
static inline void
psl_dfs_axis_expanded_px(const struct psl_dfs_axis *a, int out[5])
{
	const int c0 = a->c[0], c1 = a->c[1], c2 = a->c[2], c3 = a->c[3], t = a->tile;
	out[0] = 4 * c0 * t;
	out[1] = 2 * (c0 + c1) * t;
	out[2] = (2 * c0 + c1 + c2) * t;
	out[3] = (2 * c0 + c1 - c2 + 2 * c3) * t;
	out[4] = a->u * t;
}

/*!
 * Position in the expanded image (pixels) of position @p x of the compressed image (pixels):
 * piecewise linear, slope 4, 2, 1, 2, 4.
 */
static inline double
psl_dfs_axis_expand(const struct psl_dfs_axis *a, double x)
{
	int c[5], e[5];
	psl_dfs_axis_compressed_px(a, c);
	psl_dfs_axis_expanded_px(a, e);
	int lo_c = 0, lo_e = 0;
	for (int i = 0; i < 5; i++) {
		if (x <= c[i] || i == 4) {
			return lo_e + (x - lo_c) * psl_dfs_zone_factor[i];
		}
		lo_c = c[i];
		lo_e = e[i];
	}
	return e[4];
}

//! CRC32 as in zlib (AP 5.1: reflected polynomial 0xEDB88320, init and final xor 0xFFFFFFFF).
static inline uint32_t
psl_dfs_crc32(const uint8_t *data, size_t len)
{
	uint32_t crc = 0xFFFFFFFFu;
	for (size_t i = 0; i < len; i++) {
		crc ^= data[i];
		for (int b = 0; b < 8; b++) {
			crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
		}
	}
	return ~crc;
}

/*!
 * Fill the metadata structure, AP 5 field table, CRC included. Returns the CRC.
 * The same structure goes to both eyes: AP has no per-eye field, and with one fixed gaze
 * point there is nothing that could differ.
 */
static inline uint32_t
psl_dfs_build_words(const struct psl_dfs_config *cfg, uint16_t w[PSL_DFS_WORDS])
{
	const struct psl_dfs_axis *hor = &cfg->hor, *ver = &cfg->ver;
	int hc[5], he[5], vc[5], ve[5];
	psl_dfs_axis_compressed_px(hor, hc);
	psl_dfs_axis_expanded_px(hor, he);
	psl_dfs_axis_compressed_px(ver, vc);
	psl_dfs_axis_expanded_px(ver, ve);

	memset(w, 0, sizeof(uint16_t) * PSL_DFS_WORDS);
#define PSL_DFS_PUT(off, val) w[(off) / 2] = (uint16_t)(val)
	PSL_DFS_PUT(0x000, PSL_DFS_MAGIC);         // AP 5: start marker
	PSL_DFS_PUT(0x008, 1);                     // AP 5: value confirmed, meaning (version?) inferred
	PSL_DFS_PUT(0x00A, 1);                     // AP 5: same
	PSL_DFS_PUT(0x00C, 2);                     // AP 5: value confirmed; "mode 2 = zoned DFS" inferred
	PSL_DFS_PUT(0x018, hor->v * hor->tile);    // AP 5: compressed width (2080)
	PSL_DFS_PUT(0x01A, ver->v * ver->tile);    // AP 5: compressed height (2176)
	PSL_DFS_PUT(0x01C, hor->u * hor->tile);    // AP 5: expanded width (3552)
	PSL_DFS_PUT(0x01E, ver->u * ver->tile);    // AP 5: expanded height (3840)
	for (int i = 0; i < PSL_DFS_CONST_COUNT; i++) {
		PSL_DFS_PUT(0x020 + 2 * i, cfg->consts[i]); // AP 5: meaning unknown. PLACEHOLDER (0) unless configured
	}
	// AP 5: 111 and 120, written as immediates by the vendor; they equal the expanded block
	// counts, which is how they are derived here (meaning inferred).
	PSL_DFS_PUT(0x038, hor->u);
	PSL_DFS_PUT(0x03A, ver->u);
	for (int i = 0; i < 5; i++) {
		PSL_DFS_PUT(0x03C + 2 * i, he[i]); // AP 5: horizontal expanded boundaries
		PSL_DFS_PUT(0x046 + 2 * i, ve[i]); // AP 5: vertical expanded boundaries
		PSL_DFS_PUT(0x050 + 2 * i, hc[i]); // AP 5: horizontal compressed boundaries
		PSL_DFS_PUT(0x090 + 2 * i, vc[i]); // AP 5: vertical compressed boundaries
		// AP 5: 1024, 2048, 4096, 2048, 1024 at 0x0d0 and 0x110 (values confirmed; "Q12
		// compressed / expanded ratio of each zone" inferred, which is how they are derived).
		PSL_DFS_PUT(0x0D0 + 2 * i, 4096 / psl_dfs_zone_factor[i]);
		PSL_DFS_PUT(0x110 + 2 * i, 4096 / psl_dfs_zone_factor[i]);
	}
	PSL_DFS_PUT(0x150, PSL_DFS_MAGIC);         // AP 5: end marker
#undef PSL_DFS_PUT

	// AP 5.1: CRC over the little endian bytes of 0x008..0x14f, stored as a little endian u32 at 0x004.
	uint8_t raw[PSL_DFS_CRC_END - PSL_DFS_CRC_START];
	for (int i = 0; i < (int)sizeof(raw) / 2; i++) {
		const uint16_t v = w[PSL_DFS_CRC_START / 2 + i];
		raw[2 * i] = (uint8_t)(v & 0xFF);
		raw[2 * i + 1] = (uint8_t)(v >> 8);
	}
	const uint32_t crc = psl_dfs_crc32(raw, sizeof(raw));
	w[0x004 / 2] = (uint16_t)(crc & 0xFFFF);
	w[0x006 / 2] = (uint16_t)(crc >> 16);
	return crc;
}

/*!
 * Pixel @p n (0..1375) of the encoded structure, AP 5.2: each u16 gives 8 pixels, low bit
 * pair first; bit 0 of the pair goes to R, bit 1 to G. Returns the pair (0..3); B is 1 only
 * for 3 and alpha is always 0.
 */
static inline int
psl_dfs_pixel_bits(const uint16_t w[PSL_DFS_WORDS], int n)
{
	return (w[n / 8] >> (2 * (n % 8))) & 3;
}

static inline bool
psl_dfs_env_true(const char *s)
{
	return s != NULL && (strcmp(s, "1") == 0 || strcmp(s, "true") == 0 || strcmp(s, "yes") == 0 ||
	                     strcmp(s, "on") == 0);
}

//! PICO_SWAN_MR=1: double-wide link frame with an alpha half (psl_mr.h).
static inline bool
psl_mr_env_on(void)
{
	return psl_dfs_env_true(getenv("PICO_SWAN_MR"));
}

/*!
 * Read the configuration from the environment. Problems are written to @p warn (empty string
 * when there are none); a value that is not understood leaves its default in place.
 * Block counts: pampas.yaml defaults, AP 3.1 (yaml x_* = 36, 11, 5, 32, border 1; y_* = 35, 11, 4, 32, border 1).
 * Only scale level 1 (32 pixel blocks) is implemented; which level the vendor compositor
 * uses is not known (AP 3.4).
 */
static inline void
psl_dfs_config_from_env(struct psl_dfs_config *cfg, char *warn, size_t warn_len)
{
	memset(cfg, 0, sizeof(*cfg));
	if (warn_len > 0) {
		warn[0] = '\0';
	}
	psl_dfs_axis_init(&cfg->ver, 36, 11, 5, 32, 1);
	psl_dfs_axis_init(&cfg->hor, 35, 11, 4, 32, 1);
	cfg->on = psl_dfs_env_true(getenv("PICO_SWAN_DFS"));

	const char *s = getenv("PICO_SWAN_DFS_META_ROW");
	if (s != NULL && s[0] != '\0') {
		if (strcmp(s, "bottom") == 0) {
			cfg->meta_bottom = true;
		} else if (strcmp(s, "top") != 0) {
			snprintf(warn, warn_len, "PICO_SWAN_DFS_META_ROW=%s is not top or bottom, using top", s);
		}
	}
	s = getenv("PICO_SWAN_DFS_MIRROR");
	if (s != NULL && s[0] != '\0') {
		if (strcmp(s, "x") == 0 || strcmp(s, "xy") == 0) {
			cfg->mirror_x = true;
		}
		if (strcmp(s, "y") == 0 || strcmp(s, "xy") == 0) {
			cfg->mirror_y = true;
		}
		if (!cfg->mirror_x && !cfg->mirror_y && strcmp(s, "none") != 0) {
			snprintf(warn, warn_len, "PICO_SWAN_DFS_MIRROR=%s is not none, x, y or xy, using none", s);
		}
	}
	s = getenv("PICO_SWAN_DFS_GAZE");
	if (s != NULL && s[0] != '\0') {
		double gx, gy;
		if (sscanf(s, "%lf,%lf", &gx, &gy) == 2 && gx >= -1.0 && gx <= 1.0 && gy >= -1.0 && gy <= 1.0) {
			cfg->gaze_x = gx;
			cfg->gaze_y = gy;
		} else {
			snprintf(warn, warn_len, "PICO_SWAN_DFS_GAZE=%s is not two numbers in -1..1, using 0,0", s);
		}
	}
	// AP 3.5, ComputeBoundaries: gx goes to the yaml x axis (vertical in the link frame),
	// -gy to the yaml y axis (horizontal). Which physical direction that is: no evidence (AP 4).
	psl_dfs_axis_update(&cfg->ver, cfg->gaze_x);
	psl_dfs_axis_update(&cfg->hor, -cfg->gaze_y);

	s = getenv("PICO_SWAN_DFS_META_CONST");
	if (s != NULL && s[0] != '\0') {
		uint16_t vals[PSL_DFS_CONST_COUNT];
		int n = 0;
		const char *p = s;
		while (n < PSL_DFS_CONST_COUNT) {
			char *end;
			const long val = strtol(p, &end, 0);
			if (end == p || val < 0 || val > 0xFFFF) {
				break;
			}
			vals[n++] = (uint16_t)val;
			if (*end != ',') {
				p = end;
				break;
			}
			p = end + 1;
		}
		if (n == PSL_DFS_CONST_COUNT && *p == '\0') {
			memcpy(cfg->consts, vals, sizeof(vals));
			cfg->consts_set = true;
		} else {
			snprintf(warn, warn_len,
			         "PICO_SWAN_DFS_META_CONST needs %d comma separated numbers 0..65535, keeping the "
			         "placeholder zeros",
			         PSL_DFS_CONST_COUNT);
		}
	}
}

#ifdef __cplusplus
}
#endif
