// SPDX-License-Identifier: BSL-1.0
// Writes the picture of a scenery as psl-spaced makes it for a device without a GPU: B G R A, 1024 x 512, the first row is
// straight ahead (environment.h, ENV_POLE_AHEAD). shell_checks.py works out from it what has to be seen around the user.
//     scenery NAME OUT
#include "environment.h"

#include <stdio.h>
#include <stdlib.h>

int
main(int argc, char **argv)
{
	enum { W = 1024, H = 512 };
	int i = argc == 3 ? env_find(argv[1]) : -1;
	uint32_t *px = calloc(W * H, sizeof(*px));
	FILE *f = i < 0 || !px ? NULL : fopen(argv[2], "wb");
	if (!f) {
		fprintf(stderr, "scenery: no such name, or the file cannot be written\n");
		return 1;
	}
	env_rows(i, ENV_POLE_AHEAD, px, W, H, 0, H);
	return fwrite(px, sizeof(*px), W * H, f) == W * H && fclose(f) == 0 ? 0 : 1;
}
