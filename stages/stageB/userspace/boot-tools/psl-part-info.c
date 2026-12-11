// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl-part-info - host tool around the shared container parser
 * (drivers/psl_vivian_boot/psl_part_info.c; docs/b7-boot-spec.md 2.3-2.5).
 *
 *   psl-part-info FILE            parse a PART_INFO container, print key=value
 *   psl-part-info --c-misc FILE   parse a c_misc image
 *   psl-part-info --extract OUT FILE   also write the payload to OUT
 *   psl-part-info --head N FILE   hand only the first N bytes to the parser
 *                                 (the container size stays the file size)
 * Exit status: 0 parsed, 1 refused by the parser, 2 usage or I/O error.
 * The file is read into a heap buffer of exactly its size, so that the
 * sanitizers see any access outside it.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "psl_part_info.h"

static const char *err_name(enum psl_pi_err e)
{
	switch (e) {
	case PSL_PI_OK:		return "OK";
	case PSL_PI_E_SHORT:	return "E_SHORT";
	case PSL_PI_E_HDR_SIZE:	return "E_HDR_SIZE";
	case PSL_PI_E_VERSION:	return "E_VERSION";
	case PSL_PI_E_CRC:	return "E_CRC";
	case PSL_PI_E_OVERFLOW:	return "E_OVERFLOW";
	case PSL_PI_E_RANGE:	return "E_RANGE";
	}
	return "?";
}

static u8 *slurp(const char *path, size_t *len)
{
	FILE *f = fopen(path, "rb");
	long n;
	u8 *buf;

	if (!f)
		return NULL;
	n = fseek(f, 0, SEEK_END) ? -1 : ftell(f);
	if (n < 0 || fseek(f, 0, SEEK_SET)) {
		fclose(f);
		return NULL;
	}
	buf = malloc(n ? n : 1);
	if (buf && fread(buf, 1, n, f) != (size_t)n) {
		free(buf);
		buf = NULL;
	}
	fclose(f);
	*len = n;
	return buf;
}

static int do_c_misc(const u8 *buf, size_t len)
{
	struct psl_c_misc cm;

	if (!psl_c_misc_parse(buf, len, &cm)) {
		printf("result=E_CMISC\n");
		return 1;
	}
	printf("result=OK\ncopy=%u\nlast_slot=%u\ncmdline_off=0x%x\ncmdline_len=%u\n",
	       cm.copy, cm.last_slot, cm.cmdline_off, cm.cmdline_len);
	if (cm.cmdline_len <= PSL_CMISC_CMDLINE_MAX &&
	    (u64)cm.cmdline_off + cm.cmdline_len <= len)
		printf("cmdline=%.*s\n", (int)cm.cmdline_len,
		       (const char *)buf + cm.cmdline_off);
	else
		printf("cmdline_error=range\n");
	return 0;
}

int main(int argc, char **argv)
{
	const char *extract = NULL, *path = NULL;
	struct psl_version_info vi;
	struct psl_part_info pi;
	bool c_misc = false;
	enum psl_pi_err e;
	size_t len, head;
	long head_arg = -1;
	u8 *buf, *hbuf;
	int i, rc = 0;

	for (i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--c-misc")) {
			c_misc = true;
		} else if (!strcmp(argv[i], "--extract") && i + 1 < argc) {
			extract = argv[++i];
		} else if (!strcmp(argv[i], "--head") && i + 1 < argc) {
			head_arg = strtol(argv[++i], NULL, 0);
		} else if (argv[i][0] == '-' || path) {
			fprintf(stderr, "usage: psl-part-info [--c-misc] [--extract OUT] [--head N] FILE\n");
			return 2;
		} else {
			path = argv[i];
		}
	}
	if (!path) {
		fprintf(stderr, "usage: psl-part-info [--c-misc] [--extract OUT] [--head N] FILE\n");
		return 2;
	}
	buf = slurp(path, &len);
	if (!buf) {
		fprintf(stderr, "psl-part-info: %s: %s\n", path, strerror(errno));
		return 2;
	}
	if (c_misc) {
		rc = do_c_misc(buf, len);
		free(buf);
		return rc;
	}

	/* the header as the loader sees it: at most the first block, exact size */
	head = len < PSL_PI_BLOCK ? len : PSL_PI_BLOCK;
	if (head_arg >= 0 && (size_t)head_arg < head)
		head = head_arg;
	hbuf = malloc(head ? head : 1);
	if (!hbuf) {
		free(buf);
		return 2;
	}
	memcpy(hbuf, buf, head);
	e = psl_part_info_parse(hbuf, head, len, &pi);
	free(hbuf);
	printf("result=%s\n", err_name(e));
	if (e != PSL_PI_OK) {
		printf("error=%s\n", psl_pi_strerror(e));
		free(buf);
		return 1;
	}
	printf("hdr_size=0x%x\nhdr_version=%u\nblk_size=0x%llx\n"
	       "data_start_blk=0x%llx\ndata_off=0x%llx\n"
	       "data_size=%u\ndata_size_raw=0x%llx\nhdr_crc=0x%08x\n"
	       "payload_crc_stored=0x%08x\nflags=%s%s%s%s\n",
	       pi.hdr_size, pi.hdr_version, pi.blk_size, pi.data_start_blk,
	       pi.data_off, pi.data_size, pi.data_size_raw, pi.hdr_crc,
	       pi.payload_crc,
	       pi.flags & PSL_PI_F_MAGIC ? "MAGIC," : "",
	       pi.flags & PSL_PI_F_SIZE_HIGH ? "SIZE_HIGH," : "",
	       pi.flags & PSL_PI_F_DATA_IN_HDR ? "DATA_IN_HDR," : "",
	       pi.flags ? "" : "-");
	printf("payload_crc=0x%08x\n",
	       psl_pi_crc32(buf + pi.data_off, pi.data_size));
	if (psl_version_info_parse(buf + pi.data_off + pi.data_size,
				   len - pi.data_off - pi.data_size, &vi)) {
		printf("version=%s\nversion_len_raw=%llu\nmd5=", vi.str,
		       vi.str_len_raw);
		for (i = 0; i < 16; i++)
			printf("%02x", vi.md5[i]);
		printf("\n");
	} else {
		printf("version=\n");
	}
	if (extract) {
		FILE *f = fopen(extract, "wb");

		if (!f || fwrite(buf + pi.data_off, 1, pi.data_size, f) != pi.data_size) {
			fprintf(stderr, "psl-part-info: %s: write failed\n", extract);
			rc = 2;
		}
		if (f)
			fclose(f);
	}
	free(buf);
	return rc;
}
