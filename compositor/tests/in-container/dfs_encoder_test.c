// SPDX-License-Identifier: BSL-1.0
/*
 * Prints what pkgs/monado-pico/psl_dfs.h computes for the configuration in the environment
 * (PICO_SWAN_DFS_*), for dfs_encoder_test.py to compare with the AP-side sample generator:
 *
 *   warn <text>                      a problem with the environment (may be absent)
 *   words <688 hex digits>           the 344 byte structure, in byte order
 *   pixels <1376 digits 0..3>        the two bits of every pixel of the encoded row
 *   hor <66 numbers>                 expanded position of every block corner, horizontal axis
 *   ver <69 numbers>                 the same for the vertical axis
 */
#include "psl_dfs.h"

int
main(void)
{
	struct psl_dfs_config cfg;
	char warn[256];
	uint16_t words[PSL_DFS_WORDS];
	psl_dfs_config_from_env(&cfg, warn, sizeof(warn));
	if (warn[0] != '\0') {
		printf("warn %s\n", warn);
	}
	psl_dfs_build_words(&cfg, words);
	printf("words ");
	for (int i = 0; i < PSL_DFS_WORDS; i++) {
		printf("%02x%02x", words[i] & 0xFF, words[i] >> 8);
	}
	printf("\npixels ");
	for (int n = 0; n < PSL_DFS_PIXELS; n++) {
		printf("%d", psl_dfs_pixel_bits(words, n));
	}
	printf("\nhor");
	for (int c = 0; c <= cfg.hor.v; c++) {
		printf(" %g", psl_dfs_axis_expand(&cfg.hor, c * cfg.hor.tile));
	}
	printf("\nver");
	for (int r = 0; r <= cfg.ver.v; r++) {
		printf(" %g", psl_dfs_axis_expand(&cfg.ver, r * cfg.ver.tile));
	}
	printf("\n");
	return 0;
}
