// SPDX-License-Identifier: GPL-2.0-only
/*
 * fuzz-part-info - deterministic mutation test of the shared container
 * parser (psl_part_info.c), meant to run under ASan + UBSan.
 *
 *   fuzz-part-info [iterations] [seed]
 *
 * Each iteration builds a valid container header (current or old layout) or
 * trailer / c_misc record, mutates it (bit flips, random field values with
 * and without a recomputed CRC, truncation to a random length) and hands it
 * to the parser in a heap buffer of exactly that length. Checked
 * invariants: no sanitizer report; an accepted header has a known size and
 * version, a matching non-zero CRC, data_off = blk_size * data_start_blk
 * without overflow and a payload inside the container; the unmutated
 * sample is always accepted; the version string is terminated and at most
 * 63 bytes; the command line block refuses over-long input.
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "psl_part_info.h"

static u64 rng_state = 0x9e3779b97f4a7c15ull;

static u64 rnd(void)
{
	/* xorshift64* */
	rng_state ^= rng_state >> 12;
	rng_state ^= rng_state << 25;
	rng_state ^= rng_state >> 27;
	return rng_state * 0x2545f4914f6cdd1dull;
}

static void put32(u8 *p, u32 v)
{
	p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
}

static void put64(u8 *p, u64 v)
{
	put32(p, v);
	put32(p + 4, v >> 32);
}

static u64 get64(const u8 *p)
{
	u64 v = 0;
	int i;

	for (i = 7; i >= 0; i--)
		v = (v << 8) | p[i];
	return v;
}

static unsigned long nfail, naccept, nrefuse[8];

#define CHECK(cond, ...) do {					\
	if (!(cond)) {						\
		nfail++;					\
		fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);	\
		fprintf(stderr, __VA_ARGS__);			\
		fputc('\n', stderr);				\
	}							\
} while (0)

static u64 interesting(void)
{
	static const u64 v[] = {
		0, 1, 2, 3, 0x30, 0x40, 0xd0, 0xd8, 0xfff, 0x1000, 0x1001,
		0x7fffffff, 0x80000000ull, 0xffffffffull, 0x100000000ull,
		0x100000001ull, 0x7fffffffffffffffull, 0x8000000000000000ull,
		0xffffffffffffffffull, 1ull << 40,
	};

	if (rnd() % 4 == 0)
		return rnd();
	return v[rnd() % (sizeof(v) / sizeof(v[0]))];
}

static void make_header(u8 *h, bool v1, u64 n)
{
	u32 hs = v1 ? PSL_PI_HDR_V1 : PSL_PI_HDR_V2;

	memset(h, 0, PSL_PI_BLOCK);
	memcpy(h, "PART_INFO", 9);
	put64(h + 0x10, hs);
	put64(h + 0x18, 0x1000);
	put64(h + 0x20, 1);
	put64(h + 0x28, n);
	if (!v1) {
		put64(h + 0x30, 2);
		put32(h + 0xc8, (u32)rnd());
	}
	put64(h + hs, psl_pi_crc32(h, hs));
}

static void fuzz_header(void)
{
	static const unsigned int fields[] = { 0x10, 0x18, 0x20, 0x28, 0x30, 0xd0 };
	u8 h[PSL_PI_BLOCK], *buf;
	struct psl_part_info pi;
	bool v1 = rnd() % 4 == 0;
	u64 n = rnd() % 0x20000, csize = 0x1000 + n + rnd() % 0x2000;
	size_t len = PSL_PI_BLOCK;
	enum psl_pi_err e;
	unsigned int k, muts;

	make_header(h, v1, n);
	e = psl_part_info_parse(h, PSL_PI_BLOCK, csize, &pi);
	CHECK(e == PSL_PI_OK && pi.data_size == n && pi.data_off == 0x1000 &&
	      pi.hdr_version == (v1 ? 1u : 2u) && !pi.flags,
	      "valid sample refused: %d", e);

	muts = rnd() % 4;
	for (k = 0; k < muts; k++) {
		switch (rnd() % 4) {
		case 0:		/* bit flip anywhere in the first 0x100 bytes */
			h[rnd() % 0x100] ^= 1u << (rnd() % 8);
			break;
		case 1: {	/* field value, CRC kept stale */
			put64(h + fields[rnd() % 6], interesting());
			break;
		}
		case 2: {	/* field value, CRC recomputed for the claimed size */
			u64 hs;

			put64(h + fields[rnd() % 5], interesting());
			hs = get64(h + 0x10);
			if (hs == PSL_PI_HDR_V1 || hs == PSL_PI_HDR_V2)
				put64(h + hs, psl_pi_crc32(h, hs));
			break;
		}
		case 3:		/* truncation */
			len = rnd() % (rnd() % 2 ? 0x100 : PSL_PI_BLOCK + 1);
			break;
		}
	}
	if (rnd() % 8 == 0)
		csize = interesting();
	if (rnd() % 16 == 0)
		csize = PSL_PI_SIZE_UNKNOWN;

	buf = malloc(len ? len : 1);
	if (!buf)
		abort();
	memcpy(buf, h, len);
	memset(&pi, 0xa5, sizeof(pi));
	e = psl_part_info_parse(buf, len, csize, &pi);
	if (e == PSL_PI_OK) {
		u64 hs = pi.hdr_size;

		naccept++;
		CHECK(hs == PSL_PI_HDR_V1 || hs == PSL_PI_HDR_V2, "hdr_size %llu", hs);
		CHECK(len >= hs + 8, "accepted with len %zu", len);
		CHECK(get64(buf + 0x10) == hs, "hdr_size field");
		CHECK(hs == PSL_PI_HDR_V1 || get64(buf + 0x30) == 2, "version");
		CHECK(get64(buf + hs) == pi.hdr_crc && pi.hdr_crc &&
		      pi.hdr_crc == psl_pi_crc32(buf, hs), "crc");
		CHECK(pi.blk_size == get64(buf + 0x18) &&
		      pi.data_start_blk == get64(buf + 0x20), "fields");
		CHECK(!pi.data_start_blk ||
		      pi.data_off / pi.data_start_blk == pi.blk_size, "overflow");
		CHECK(pi.data_size == (u32)get64(buf + 0x28), "data_size");
		CHECK(!!(pi.flags & PSL_PI_F_SIZE_HIGH) == !!(get64(buf + 0x28) >> 32),
		      "size-high flag");
		if (csize != PSL_PI_SIZE_UNKNOWN)
			CHECK(pi.data_off <= csize &&
			      pi.data_size <= csize - pi.data_off,
			      "payload outside: off 0x%llx size %u csize 0x%llx",
			      pi.data_off, pi.data_size, csize);
	} else {
		CHECK(e > PSL_PI_OK && e <= PSL_PI_E_RANGE, "error code %d", e);
		nrefuse[e]++;
		CHECK(psl_pi_strerror(e)[0] != '?', "strerror");
	}
	free(buf);
}

static void fuzz_trailer(void)
{
	size_t slen = rnd() % 100, len = PSL_VI_HDR + slen, cut;
	struct psl_version_info vi;
	u8 t[PSL_VI_HDR + 100], *buf;
	bool ok, mutated = false;
	size_t i;

	memset(t, 0, sizeof(t));
	memcpy(t, "VERSION_INFO", 12);
	for (i = 0; i < 16; i++)
		t[0x10 + i] = rnd();
	put64(t + 0x20, rnd() % 8 ? slen : interesting());
	put32(t + 0x28, psl_pi_crc32(t, 0x28));
	for (i = 0; i < slen; i++)
		t[PSL_VI_HDR + i] = 'a' + rnd() % 26;
	if (rnd() % 3 == 0) {
		t[rnd() % 0x30] ^= 1u << (rnd() % 8);
		mutated = true;
	}
	cut = rnd() % 4 ? len : rnd() % (len + 1);
	buf = malloc(cut ? cut : 1);
	if (!buf)
		abort();
	memcpy(buf, t, cut);
	memset(&vi, 0xa5, sizeof(vi));
	ok = psl_version_info_parse(buf, cut, &vi);
	if (ok) {
		CHECK(cut >= PSL_VI_HDR, "accepted short trailer");
		CHECK(vi.str_len <= PSL_VI_STR_MAX && vi.str[vi.str_len] == 0 &&
		      strlen(vi.str) == vi.str_len, "string");
		CHECK(vi.str_len <= cut - PSL_VI_HDR, "string beyond buffer");
		CHECK(!memcmp(vi.md5, buf + 0x10, 16), "md5");
	} else {
		CHECK(mutated || cut < PSL_VI_HDR, "valid trailer refused");
	}
	free(buf);
}

static void fuzz_c_misc(void)
{
	struct psl_c_misc cm;
	u8 img[PSL_CMISC_SIZE + 64], *buf;
	size_t len = rnd() % 8 ? sizeof(img) : rnd() % (sizeof(img) + 1);
	bool bad0 = false, bad1 = false, ok;
	int c;

	memset(img, 0, sizeof(img));
	for (c = 0; c < 2; c++) {
		u8 *r = img + c * PSL_CMISC_COPY;

		put32(r, PSL_CMISC_MAGIC);
		r[0x14] = c ? 1 : 0;
		put32(r + 0x118, 0x1000 + c);
		put32(r + 0x11c, 17);
		put64(r + 0x120, psl_pi_crc32(r, 0x120));
	}
	if (rnd() % 3 == 0) {
		img[rnd() % 0x128] ^= 1u << (rnd() % 8);
		bad0 = true;
	}
	if (rnd() % 3 == 0) {
		/* the backup copy's magic is not checked: flip elsewhere */
		img[PSL_CMISC_COPY + 4 + rnd() % 0x124] ^= 1u << (rnd() % 8);
		bad1 = true;
	}
	buf = malloc(len ? len : 1);
	if (!buf)
		abort();
	memcpy(buf, img, len);
	ok = psl_c_misc_parse(buf, len, &cm);
	if (len < PSL_CMISC_SIZE) {
		CHECK(!ok, "short c_misc accepted");
	} else if (!bad0) {
		CHECK(ok && cm.copy == 0 && cm.last_slot == 0 &&
		      cm.cmdline_off == 0x1000 && cm.cmdline_len == 17, "primary");
	} else if (!bad1) {
		CHECK(ok && cm.copy == 1 && cm.last_slot == 1 &&
		      cm.cmdline_off == 0x1001, "backup");
	} else {
		CHECK(!ok, "two bad copies accepted");
	}
	free(buf);
}

static void fixed_checks(void)
{
	u32 w[PSL_BOOT_MSG_WORDS] = { PSL_BOOT_MSG_ID, 0x03000001, 0x1c, 4,
				      0x40000000, 0x2, 0xabcd0107 };
	u8 raw[PSL_BOOT_INFO_SIZE], *blk;
	struct psl_boot_info bi, bj;
	struct psl_boot_req req;
	char name[PSL_BOOT_FW_NAME_MAX], small[8];
	char *text;

	CHECK(psl_pi_crc32((const u8 *)"123456789", 9) == 0xcbf43926u, "crc32 vector");
	CHECK(psl_boot_req_decode(w, &req) && req.cmd == PSL_BOOT_CMD_DOWNLOAD &&
	      req.image == 4 && req.addr == 0x240000000ull && req.cmdline &&
	      req.tag == 0x0107, "request decode");
	psl_boot_reply_encode(&req, 300001, w);
	CHECK(w[0] == PSL_BOOT_MSG_ID && w[1] == 0x01000002 && w[2] == 0x1c &&
	      w[3] == 4 && w[4] == 300001 && w[5] == 0 && w[6] == 0x0107, "reply");
	w[0] ^= 1;
	CHECK(!psl_boot_req_decode(w, &req), "foreign msg_id decoded");

	CHECK(psl_boot_fw_name(name, sizeof(name), 4, 1) == 19 &&
	      !strcmp(name, "vivian/kernel_b.img"), "fw name %s", name);
	CHECK(psl_boot_fw_name(name, sizeof(name), 5, 7) > 0 &&
	      !strcmp(name, "vivian/scp_fw_a.img"), "slot other than 1 is a");
	CHECK(psl_boot_fw_name(name, sizeof(name), 6, 0) < 0, "image 6");
	CHECK(psl_boot_fw_name(small, sizeof(small), 0, 0) < 0, "small buffer");
	CHECK(!psl_boot_img_name(6) && !strcmp(psl_boot_img_name(2), "c_ddr"), "names");

	psl_boot_info_init(&bi, 1);
	psl_boot_info_pack(&bi, raw);
	psl_boot_info_unpack(&bj, raw);
	CHECK(raw[0] == 0x78 && raw[3] == 0x12 && raw[4] == 1 && raw[6] == 2 &&
	      raw[7] == 0 && raw[8] == 3 && raw[9] == 3 && raw[12] == 0xff &&
	      bj.magic == PSL_BOOT_INFO_MAGIC && bj.slot == 1 && bj.unknown == 0xffffffffu,
	      "boot info round trip");

	blk = malloc(PSL_BOOT_CMDLINE_BLOCK);
	text = malloc(PSL_BOOT_CMDLINE_MAX + 1);
	if (!blk || !text)
		abort();
	memset(text, 'x', PSL_BOOT_CMDLINE_MAX + 1);
	CHECK(psl_boot_cmdline_block(blk, "a=1 b", 5) && blk[0] == 0x78 &&
	      blk[3] == 0x12 && blk[4] == 5 && !memcmp(blk + 8, "a=1 b", 5) &&
	      blk[13] == 0 && blk[PSL_BOOT_CMDLINE_BLOCK - 1] == 0, "cmdline block");
	CHECK(psl_boot_cmdline_block(blk, NULL, 0) && blk[4] == 0 && blk[8] == 0,
	      "empty cmdline");
	CHECK(psl_boot_cmdline_block(blk, text, PSL_BOOT_CMDLINE_MAX) &&
	      blk[8 + PSL_BOOT_CMDLINE_MAX - 1] == 'x' &&
	      blk[8 + PSL_BOOT_CMDLINE_MAX] == 0, "longest cmdline");
	CHECK(!psl_boot_cmdline_block(blk, text, PSL_BOOT_CMDLINE_MAX + 1),
	      "over-long cmdline accepted");
	free(text);
	free(blk);
}

int main(int argc, char **argv)
{
	unsigned long i, iters = argc > 1 ? strtoul(argv[1], NULL, 0) : 200000;
	int e;

	if (argc > 2)
		rng_state ^= strtoull(argv[2], NULL, 0);
	fixed_checks();
	for (i = 0; i < iters; i++) {
		fuzz_header();
		if (i % 4 == 0)
			fuzz_trailer();
		if (i % 4 == 1)
			fuzz_c_misc();
	}
	printf("fuzz-part-info: %lu iterations, %lu mutated headers accepted, refused:",
	       iters, naccept);
	for (e = 1; e <= PSL_PI_E_RANGE; e++)
		printf(" %s=%lu", psl_pi_strerror(e), nrefuse[e]);
	printf("\nfuzz-part-info: %lu failed checks: %s\n", nfail, nfail ? "FAIL" : "PASS");
	return nfail ? 1 : 0;
}
