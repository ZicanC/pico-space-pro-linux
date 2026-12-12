/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: live preview console (M5.6, interactive simulator full mode).
 * Owner: DISPLAY. Status: IMPLEMENTED. Off by default.
 *
 * Property frame-preview=on gives the device its own graphic console (frame-preview-size,
 * default 1280x720) that shows, downscaled, one of
 *   ap     the input frame the frame tap took from the AP's console
 *   left   the left eye output of the eye backend
 *   right  the right eye output
 *   sbs    both eyes side by side (the default)
 * Hook "preview ap|left|right|sbs" switches; "preview status" reports the view, the frame
 * numbers last shown and how long ago the panel last produced a frame. When the selected
 * source has produced nothing for a second the console turns into a red-striped "no panel
 * output" screen and the model logs "X preview stale" once per episode.
 *
 * The console only shows what the frame module already has; it adds nothing to frames.csv
 * or the transcript besides the stale/recover lines, and it reads a host-clock timer for the
 * stale check, so it is for interactive runs, not for the deterministic qtests.
 */
#ifndef HW_MISC_VIVIAN_PREVIEW_H
#define HW_MISC_VIVIAN_PREVIEW_H

#include "vivian-types.h"

VivianPreview *vivian_preview_new(VivianEPState *s);
bool vivian_preview_realize(VivianPreview *p, Error **errp);
void vivian_preview_free(VivianPreview *p);

/* A frame the frame module accepted: kind 0 input, 1 left eye, 2 right eye; RGB24 rows. */
void vivian_preview_offer(VivianPreview *p, unsigned kind, int64_t frame_no, unsigned w,
                          unsigned h, const uint8_t *rgb);

/* The preview's own console, so the frame tap never attaches to it (NULL when off). */
bool vivian_preview_owns(VivianPreview *p, QemuConsole *con);

#endif /* HW_MISC_VIVIAN_PREVIEW_H */
