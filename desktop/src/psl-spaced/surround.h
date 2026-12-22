// SPDX-License-Identifier: BSL-1.0
/*
 * surround - what is seen of the picture around the user: which one, where its front is, how far it is open
 * (docs/05-shell.md 6.6). It knows nothing of OpenXR: shell.h makes layers of it, flat.c draws it.
 */
#ifndef PSL_SURROUND_H
#define PSL_SURROUND_H

#include <math.h>
#include <stdint.h>

#define SU_PI 3.14159265358979323846

struct su_view // in this frame
{
	const uint32_t *px; // as env_rows() makes it with ENV_POLE_AHEAD; NULL: there is nothing around the user
	int w, h;
	double yaw;  // its front, radians to the left of -Z
	double half; // half angle of the opening, radians; SU_PI: it is all around
	double edge; // so far inside of the opening it begins to fade out, radians; 0: it does not
	double a;    // how much of it is seen: less than 1 while one picture takes the place of another one
};

// How much is seen at an angle from its front, 0 ... 1.
static inline double
su_opacity(const struct su_view *v, double angle)
{
	if (angle >= v->half) {
		return v->half >= SU_PI ? v->a : 0;
	}
	double s = v->edge > 0 ? fmin((v->half - angle) / v->edge, 1) : 1;
	return v->a * s * s * (3 - 2 * s);
}

#endif
