// SPDX-License-Identifier: BSL-1.0
/*
 * photo - the picture of the whole view (docs/05-shell.md 8.8): what is seen at one moment, drawn by flat.c and written to a
 * file by a thread of its own while the caller goes on. One at a time. All functions belong to the thread of the caller.
 *
 * The pictures of the rectangles are copies, they are freed here. The one around the user is too large for that: it is kept
 * (su_keep()) until it is drawn.
 */
#ifndef PSL_PHOTO_H
#define PSL_PHOTO_H

#include "flat.h"

#define PHOTO_W 2048 // 90 degrees
#define PHOTO_H 1536

struct photo // what is seen
{
	double p[3], q[4]; // the head: between the eyes
	struct su_view around;
	double dark; // the room, 0 ... 1: black
	struct fl_image images[FL_MAX_QUADS]; // their pixels are from malloc()
	struct fl_quad quads[FL_MAX_QUADS];   // in drawing order; each of them shows the image of the same number
	int n;
};

bool photo_busy(void); // there is one, and photo_done() has not told its end yet
// false: there is one already, or there is no memory; errno says which. In any case the pixels of the images are not the
// caller's any more.
bool photo_start(const char *file, const struct photo *of);
// true once for each one that has been started, when it is finished; wait: not before that. why NULL: the file is there.
// Otherwise "memory" or "write", and errno says more. file and why are valid until the next start.
bool photo_done(bool wait, const char **file, const char **why);
void photo_stop(void); // waits for the one that is being made

#endif
