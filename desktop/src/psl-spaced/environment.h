// SPDX-License-Identifier: BSL-1.0
// Pictures of the surroundings (6.6 of docs/05-shell.md), drawn by formula: there are no picture files.
#ifndef PSL_ENVIRONMENT_H
#define PSL_ENVIRONMENT_H

#include <stdint.h>

struct env_info
{
	const char *id, *en, *zh;
	float light; // how bright it is on average, 0 ... 1: the panels in front of it can be lit to fit
};

int env_count(void);
const struct env_info *env_info(int i);
int env_find(const char *id); // -1: none

enum env_form
{
	ENV_UPRIGHT,    // longitude from -180 to 180 degrees with straight ahead in the middle, latitude from 90 at the top to -90
	ENV_POLE_AHEAD, // the first row is straight ahead, the last one behind: a row is an angle away from there, and the columns
	                // go round it clockwise, from below to the left, up in the middle, to the right and below again
};

// Rows y0 ... y1 - 1 of a picture of everything around the user, w x h, equirectangular. Pixels are B G R A in memory, sRGB,
// opaque. May run in several threads at once. surround.h says how one with ENV_POLE_AHEAD becomes a layer.
void env_rows(int i, enum env_form form, uint32_t *px, int w, int h, int y0, int y1);

// What one sees of it in one direction, for small pictures of it: yaw to the left, pitch upwards, fov from the left edge to
// the right one, all in radians.
void env_look(int i, float yaw, float pitch, float fov, uint32_t *px, int w, int h);

#endif
