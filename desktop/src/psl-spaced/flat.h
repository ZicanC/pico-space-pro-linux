// SPDX-License-Identifier: BSL-1.0
/*
 * flat - draws what one eye would see of a list of rectangles and of the picture around the user, without a GPU and
 * without a runtime. It is used by the flat view (view.h), which shows the desktop on an ordinary screen, and for the
 * picture of the view (photo.h). Each of them has a struct fl of its own and may draw while the other one does.
 *
 * Coordinates as in shell_core.h: right handed, metres, +X right, +Y up, -Z forward, quaternions x y z w. A rectangle
 * has its middle at p, faces +Z and is seen from its front only.
 *
 * Pictures are 32 bit pixels, B G R A in memory, premultiplied in linear light and encoded as sRGB afterwards: what an
 * OpenXR runtime expects from an sRGB swapchain. Everything is filtered and blended in linear light, as there.
 */
#ifndef PSL_FLAT_H
#define PSL_FLAT_H

#include "surround.h"

#include <stdbool.h>
#include <stdint.h>

#define FL_MAX_QUADS 80
#define FL_EYES 1.6 // m: so high above the origin an eye stands well in the plain room behind everything

struct fl_rect
{
	int x0, y0, x1, y1; // empty when x0 >= x1
};

struct fl_image
{
	uint32_t *px;
	int w, h;
	unsigned long serial;  // the caller adds 1 with every change
	struct fl_rect change; // and puts here what has changed; fl_frame() empties it when it has drawn the picture
};

struct fl_quad
{
	struct fl_image *img;
	int tw, th; // the part of the picture that is shown, from its upper left corner
	double p[3], q[4];
	double w, h; // metres
	double fade, shade; // 0: it is as in the picture; 1: nothing of it is seen, it is black
};

struct fl_eye
{
	double p[3], q[4];
	double up, down; // tangents of the angles from the middle to the upper and to the lower edge; both positive
};

struct fl
{
	int w, h;
	struct fl_eye eye;
	struct su_view around;
	double dark;    // the plain room, 0: as it is, 1: black; to be set before the first picture
	uint32_t *room; // what is behind everything: a plain room, and in front of it what is around the user
	uint32_t *px;   // the picture, opaque
	bool old;       // nothing of room is right
	bool all;       // nothing of px is right
	double f;       // pixels per unit of tangent
	double right[3], up[3], back[3];
	struct fl_shape
	{
		struct fl_quad quad;
		unsigned long serial;
		double m[3][3]; // of a pixel (x, y): u * z = m[0] . (1, x, y), v * z = m[1] . (1, x, y), z = m[2] . (1, x, y)
		double side[4][3];   // side[i] . (1, x, y): how far the pixel is inside of an edge, in pixels
		struct fl_rect box;
		int fine; // so many samples along each side of a pixel
		uint32_t alpha, light; // what alpha and the colours are multiplied with, 65536: they stay as they are
	} shapes[FL_MAX_QUADS];
	int nshapes;
};

bool fl_size(struct fl *f, int w, int h); // false: no memory
void fl_look(struct fl *f, const struct fl_eye *eye);
// The picture around the user; its pixels are read while fl_frame() draws. Other pixels at the same address are not noticed:
// between two pictures there has to be a frame without one, or the second one lies somewhere else.
void fl_surround(struct fl *f, const struct su_view *v);
// Draws what has changed since the last time. The result is empty when nothing has.
struct fl_rect fl_frame(struct fl *f, const struct fl_quad *quads, int n);
void fl_ray(const struct fl *f, double x, double y, double d[3]);              // the direction of a pixel, a unit vector
bool fl_point(const struct fl *f, const double p[3], double *x, double *y); // where a point is seen; false: behind the eye
void fl_free(struct fl *f);

struct fl_rect fl_union(struct fl_rect a, struct fl_rect b);

#endif
