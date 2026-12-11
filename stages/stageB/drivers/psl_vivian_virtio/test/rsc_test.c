// SPDX-License-Identifier: GPL-2.0
/*
 * rsc_test.c - userspace unit test of the resource-table parser of
 * psl_vivian_virtio (psl_vv_rsc.h), built with ASan/UBSan by run-unit.sh.
 *
 * Tables are crafted after docs/device-spec.md 8.2 (template) and the
 * validation list of docs/driver-plan.md 5 step 1 / p0-dep-copro_virtio.md
 * (C)2; every snapshot lives in a heap buffer of exactly the length given to
 * the parser, so any read past it is caught by ASan.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef int32_t s32;
typedef uint64_t u64;
#define RPMSG_NAME_SIZE 32
struct rpmsg_channel_info {
	char name[RPMSG_NAME_SIZE];
	u32 src;
	u32 dst;
};

#include "../psl_vv_rsc.h"

/* vring_size() of include/uapi/linux/virtio_ring.h (legacy layout) */
static unsigned long vring_size(unsigned int num, unsigned long align)
{
	return ((16UL * num + 2UL * (3 + num) + align - 1) & ~(align - 1)) + 2UL * 3 + 8UL * num;
}

static int fails, checks;

#define CHECK(cond, ...) do {						\
	checks++;							\
	if (!(cond)) {							\
		fails++;						\
		printf("FAIL %s:%d: ", __func__, __LINE__);		\
		printf(__VA_ARGS__);					\
		printf("\n");						\
	}								\
} while (0)

static void st32(u8 *t, unsigned int off, u32 v)
{
	t[off] = v; t[off + 1] = v >> 8; t[off + 2] = v >> 16; t[off + 3] = v >> 24;
}

static void st64(u8 *t, unsigned int off, u64 v)
{
	st32(t, off, (u32)v);
	st32(t, off + 4, (u32)(v >> 32));
}

static void chan(u8 *t, unsigned int i, const char *name, u32 src, u32 dst)
{
	unsigned int o = PSL_VV_RSC_CHANS + i * PSL_VV_RSC_CHAN_STRIDE;

	memset(t + o, 0, PSL_VV_RSC_CHAN_STRIDE);
	memcpy(t + o, name, strnlen(name, 32));
	st32(t, o + 32, src);
	st32(t, o + 36, dst);
}

/* device-spec 8.2: the Vivian template (4 channels, peer_domain 4, num 0x200, align 0x10) */
static u8 *template_table(void)
{
	u8 *t = calloc(1, 0x2000);

	st32(t, PSL_VV_RSC_CNT, 1);
	st32(t, PSL_VV_RSC_CHAN_NUM, 4);
	st64(t, PSL_VV_RSC_SHM_PHYS, 0x212502000ULL);
	st64(t, PSL_VV_RSC_SHM_SIZE, 0xffe000ULL);
	st32(t, PSL_VV_RSC_PEER_DOMAIN, 4);
	st32(t, PSL_VV_RSC_PEER_EP, 0);
	st32(t, PSL_VV_RSC_PEER_TX_CHAN, 0);
	st32(t, PSL_VV_RSC_PEER_RX_CHAN, 0);
	chan(t, 0, "rpmsg-tty-channel", 0x401, 0x402);
	chan(t, 1, "brpc_server", 0x403, 0x404);
	chan(t, 2, "brpc_client", 0x405, 0x406);
	chan(t, 3, "rpmsg_chrdev:A55", 0x407, 0x408);
	st32(t, PSL_VV_RSC_NUM, 0x200);
	st32(t, PSL_VV_RSC_ALIGN, 0x10);
	return t;
}

/* parse a heap copy of exactly len bytes (ASan catches reads past it) */
static int parse_len(const u8 *t, unsigned long len, struct psl_vv_rsc *r)
{
	u8 *copy = malloc(len ? len : 1);
	int e;

	memcpy(copy, t, len);
	memset(r, 0xa5, sizeof(*r));
	e = psl_vv_rsc_parse(copy, len, r);
	free(copy);
	return e;
}

static int parse(const u8 *t, struct psl_vv_rsc *r)
{
	return parse_len(t, PSL_VV_RSC_SNAP_LEN, r);
}

static void test_template(void)
{
	u8 *t = template_table();
	struct psl_vv_rsc r;
	int e = parse(t, &r);

	CHECK(e == PSL_VV_RSC_OK, "template: %s", psl_vv_rsc_strerror(e));
	CHECK(r.cvdev_cnt == 1 && r.chan_num == 4, "cnt %d chan_num %u", r.cvdev_cnt, r.chan_num);
	CHECK(r.peer_domain == 4 && r.peer_tx_chan == 0 && r.peer_rx_chan == 0, "peer fields");
	CHECK(r.shm_phys == 0x212502000ULL && r.shm_size == 0xffe000ULL, "shm %llx %llx",
	      (unsigned long long)r.shm_phys, (unsigned long long)r.shm_size);
	CHECK(r.num == 0x200 && r.align == 0x10, "num %x align %x", r.num, r.align);
	CHECK(!strcmp(r.chans[0].name, "rpmsg-tty-channel") && r.chans[0].src == 0x401 &&
	      r.chans[0].dst == 0x402, "chan0");
	CHECK(!strcmp(r.chans[1].name, "brpc_server") && r.chans[1].src == 0x403 &&
	      r.chans[1].dst == 0x404, "chan1");
	CHECK(!strcmp(r.chans[2].name, "brpc_client") && r.chans[2].src == 0x405 &&
	      r.chans[2].dst == 0x406, "chan2");
	CHECK(!strcmp(r.chans[3].name, "rpmsg_chrdev:A55") && r.chans[3].src == 0x407 &&
	      r.chans[3].dst == 0x408, "chan3 '%s'", r.chans[3].name);
	/* geometry of the template: PAGE_ALIGN(vring_size) = 0x4000, used ring at 0x2410 */
	CHECK(vring_size(0x200, 0x10) == 0x3416, "vring_size %lx", vring_size(0x200, 0x10));
	free(t);
}

struct field_case {
	const char *what;
	unsigned int off;
	u32 val;
	int expect;
};

static void test_fields(void)
{
	static const struct field_case cases[] = {
		{ "cvdev_cnt 0", PSL_VV_RSC_CNT, 0, PSL_VV_RSC_E_CNT },
		{ "cvdev_cnt -1", PSL_VV_RSC_CNT, 0xffffffff, PSL_VV_RSC_E_CNT },
		{ "cvdev_cnt 2 (entry 0 used)", PSL_VV_RSC_CNT, 2, PSL_VV_RSC_OK },
		{ "cvdev_cnt 0x7fffffff", PSL_VV_RSC_CNT, 0x7fffffff, PSL_VV_RSC_OK },
		{ "chan_num -1", PSL_VV_RSC_CHAN_NUM, 0xffffffff, PSL_VV_RSC_E_CHAN_NUM },
		{ "chan_num 9 (stock: overlaps status)", PSL_VV_RSC_CHAN_NUM, 9, PSL_VV_RSC_E_CHAN_NUM },
		{ "chan_num 10 (stock: UBSAN panic)", PSL_VV_RSC_CHAN_NUM, 10, PSL_VV_RSC_E_CHAN_NUM },
		{ "chan_num 0x80000000", PSL_VV_RSC_CHAN_NUM, 0x80000000, PSL_VV_RSC_E_CHAN_NUM },
		{ "chan_num 0", PSL_VV_RSC_CHAN_NUM, 0, PSL_VV_RSC_OK },
		{ "chan_num 8", PSL_VV_RSC_CHAN_NUM, 8, PSL_VV_RSC_OK },
		{ "peer_domain 1 (SH)", PSL_VV_RSC_PEER_DOMAIN, 1, PSL_VV_RSC_E_DOMAIN_SH },
		{ "peer_domain 0 (local path)", PSL_VV_RSC_PEER_DOMAIN, 0, PSL_VV_RSC_E_DOMAIN },
		{ "peer_domain 2", PSL_VV_RSC_PEER_DOMAIN, 2, PSL_VV_RSC_E_DOMAIN },
		{ "peer_domain 3", PSL_VV_RSC_PEER_DOMAIN, 3, PSL_VV_RSC_E_DOMAIN },
		{ "peer_domain 5", PSL_VV_RSC_PEER_DOMAIN, 5, PSL_VV_RSC_E_DOMAIN },
		{ "peer_domain 7 (stock: -19, wedged)", PSL_VV_RSC_PEER_DOMAIN, 7, PSL_VV_RSC_E_DOMAIN },
		{ "peer_domain ~0", PSL_VV_RSC_PEER_DOMAIN, 0xffffffff, PSL_VV_RSC_E_DOMAIN },
		{ "peer_ep 5 (unused)", PSL_VV_RSC_PEER_EP, 5, PSL_VV_RSC_OK },
		{ "tx_chan 1", PSL_VV_RSC_PEER_TX_CHAN, 1, PSL_VV_RSC_E_TX_CHAN },
		{ "tx_chan ~0", PSL_VV_RSC_PEER_TX_CHAN, 0xffffffff, PSL_VV_RSC_E_TX_CHAN },
		{ "rx_chan 1", PSL_VV_RSC_PEER_RX_CHAN, 1, PSL_VV_RSC_OK },
		{ "rx_chan 2", PSL_VV_RSC_PEER_RX_CHAN, 2, PSL_VV_RSC_OK },
		{ "rx_chan 3", PSL_VV_RSC_PEER_RX_CHAN, 3, PSL_VV_RSC_E_RX_CHAN },
		{ "rx_chan ~0", PSL_VV_RSC_PEER_RX_CHAN, 0xffffffff, PSL_VV_RSC_E_RX_CHAN },
		{ "num 0", PSL_VV_RSC_NUM, 0, PSL_VV_RSC_E_NUM },
		{ "num 3", PSL_VV_RSC_NUM, 3, PSL_VV_RSC_E_NUM },
		{ "num 0x201", PSL_VV_RSC_NUM, 0x201, PSL_VV_RSC_E_NUM },
		{ "num 0x400", PSL_VV_RSC_NUM, 0x400, PSL_VV_RSC_E_NUM },
		{ "num 0x80000000", PSL_VV_RSC_NUM, 0x80000000, PSL_VV_RSC_E_NUM },
		{ "num 1", PSL_VV_RSC_NUM, 1, PSL_VV_RSC_OK },
		{ "num 0x100", PSL_VV_RSC_NUM, 0x100, PSL_VV_RSC_OK },
		{ "align 0", PSL_VV_RSC_ALIGN, 0, PSL_VV_RSC_E_ALIGN },
		{ "align 2", PSL_VV_RSC_ALIGN, 2, PSL_VV_RSC_E_ALIGN },
		{ "align 3", PSL_VV_RSC_ALIGN, 3, PSL_VV_RSC_E_ALIGN },
		{ "align 0x18", PSL_VV_RSC_ALIGN, 0x18, PSL_VV_RSC_E_ALIGN },
		{ "align 0x2000 (extra bound)", PSL_VV_RSC_ALIGN, 0x2000, PSL_VV_RSC_E_ALIGN },
		{ "align 0x80000000", PSL_VV_RSC_ALIGN, 0x80000000, PSL_VV_RSC_E_ALIGN },
		{ "align 4", PSL_VV_RSC_ALIGN, 4, PSL_VV_RSC_OK },
		{ "align 0x1000", PSL_VV_RSC_ALIGN, 0x1000, PSL_VV_RSC_OK },
		{ "status 7 (ignored by the parser)", PSL_VV_RSC_STATUS, 7, PSL_VV_RSC_OK },
	};
	unsigned int i;

	for (i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
		const struct field_case *c = &cases[i];
		u8 *t = template_table();
		struct psl_vv_rsc r;
		int e;

		st32(t, c->off, c->val);
		e = parse(t, &r);
		CHECK(e == c->expect, "%s: got %d (%s), want %d (%s)", c->what, e,
		      psl_vv_rsc_strerror(e), c->expect, psl_vv_rsc_strerror(c->expect));
		if (e != PSL_VV_RSC_OK)
			CHECK(r.chan_num == 0, "%s: chan_num %u left on error", c->what, r.chan_num);
		printf("  case %-40s -> %s\n", c->what, psl_vv_rsc_strerror(e));
		free(t);
	}
}

static void test_names_and_bounds(void)
{
	u8 *t = template_table();
	struct psl_vv_rsc r;
	unsigned int i;
	int e;

	/* 32 bytes without NUL: like the stock snprintf("%s") into 32 -> 31 bytes */
	memset(t + PSL_VV_RSC_CHANS, 'A', 32);
	e = parse(t, &r);
	CHECK(e == PSL_VV_RSC_OK, "unterminated name rejected");
	CHECK(strlen(r.chans[0].name) == 31 && r.chans[0].name[30] == 'A' &&
	      r.chans[0].name[31] == 0, "unterminated name -> '%.40s'", r.chans[0].name);
	CHECK(r.chans[0].src == 0x401, "src after unterminated name %x", r.chans[0].src);

	/* empty name accepted (only the rpmsg device name is affected) */
	memset(t + PSL_VV_RSC_CHANS, 0, 32);
	e = parse(t, &r);
	CHECK(e == PSL_VV_RSC_OK && r.chans[0].name[0] == 0, "empty name");

	/* chan_num 8: the 8th entry ends at 0x16f, right before the status byte */
	st32(t, PSL_VV_RSC_CHAN_NUM, 8);
	for (i = 4; i < 8; i++)
		chan(t, i, "extra", 0x500 + i, 0x600 + i);
	t[PSL_VV_RSC_STATUS] = 0x55;
	e = parse(t, &r);
	CHECK(e == PSL_VV_RSC_OK && r.chan_num == 8, "chan_num 8: %s", psl_vv_rsc_strerror(e));
	CHECK(r.chans[7].src == 0x507 && r.chans[7].dst == 0x607, "entry 7 %x %x",
	      r.chans[7].src, r.chans[7].dst);
	CHECK(PSL_VV_RSC_CHANS + 8 * PSL_VV_RSC_CHAN_STRIDE == PSL_VV_RSC_STATUS,
	      "8 entries end at the status byte");

	/* snapshot shorter than required */
	e = parse_len(t, PSL_VV_RSC_SNAP_LEN - 1, &r);
	CHECK(e == PSL_VV_RSC_E_SHORT, "short snapshot: %d", e);
	e = parse_len(t, 0, &r);
	CHECK(e == PSL_VV_RSC_E_SHORT, "empty snapshot: %d", e);

	/* geometry bounds: the largest accepted ring stays far from overflow */
	CHECK(psl_vv_vring_geom_check(0x200, 0x1000) == PSL_VV_RSC_OK, "max geometry");
	CHECK(vring_size(0x200, 0x1000) == 0x4006, "max vring_size %lx",
	      vring_size(0x200, 0x1000));
	CHECK(psl_vv_vring_geom_check(0x200, 0x10) == PSL_VV_RSC_OK, "template geometry");
	CHECK(psl_vv_vring_geom_check(0x300, 0x10) == PSL_VV_RSC_E_NUM, "num 0x300");
	free(t);
}

/* xorshift fuzz: random tables never crash or read out of bounds; OK implies the invariants */
static void test_fuzz(void)
{
	u64 x = 0x9e3779b97f4a7c15ULL;
	unsigned int n, i, ok = 0, err_hist[PSL_VV_RSC_E_MAX] = { 0 };

	for (n = 0; n < 200000; n++) {
		u8 t[PSL_VV_RSC_SNAP_LEN];
		struct psl_vv_rsc r;
		int e;

		for (i = 0; i < sizeof(t); i++) {
			x ^= x << 13; x ^= x >> 7; x ^= x << 17;
			t[i] = (u8)x;
		}
		/* bias towards valid headers so the channel loop is exercised */
		if (n & 1) {
			st32(t, PSL_VV_RSC_CNT, 1);
			st32(t, PSL_VV_RSC_CHAN_NUM, (u32)(x % 10));
			st32(t, PSL_VV_RSC_PEER_DOMAIN, 4);
			st32(t, PSL_VV_RSC_PEER_TX_CHAN, 0);
			st32(t, PSL_VV_RSC_PEER_RX_CHAN, (u32)((x >> 8) % 4));
			st32(t, PSL_VV_RSC_NUM, 1u << ((x >> 16) % 11));
			st32(t, PSL_VV_RSC_ALIGN, 1u << ((x >> 24) % 14));
		}
		e = parse(t, &r);
		CHECK(e >= 0 && e < PSL_VV_RSC_E_MAX, "fuzz %u: bad code %d", n, e);
		if (e < 0 || e >= PSL_VV_RSC_E_MAX)
			continue;
		err_hist[e]++;
		if (e != PSL_VV_RSC_OK)
			continue;
		ok++;
		CHECK(r.chan_num <= PSL_VV_MAX_CHANS && r.peer_domain == 4 && r.peer_tx_chan == 0 &&
		      r.peer_rx_chan <= 2 && r.cvdev_cnt >= 1, "fuzz %u: invariants", n);
		CHECK(psl_vv_vring_geom_check(r.num, r.align) == PSL_VV_RSC_OK, "fuzz %u: geometry", n);
		for (i = 0; i < r.chan_num; i++)
			CHECK(memchr(r.chans[i].name, 0, sizeof(r.chans[i].name)) != NULL,
			      "fuzz %u: name %u not terminated", n, i);
	}
	printf("  fuzz: 200000 tables, %u accepted;", ok);
	for (i = 0; i < PSL_VV_RSC_E_MAX; i++)
		printf(" e%u=%u", i, err_hist[i]);
	printf("\n");
	CHECK(ok > 1000, "fuzz accepted only %u tables", ok);
}

int main(void)
{
	printf("rsc_test: psl_vv_rsc.h parser (snapshot %#x bytes)\n", PSL_VV_RSC_SNAP_LEN);
	test_template();
	test_fields();
	test_names_and_bounds();
	test_fuzz();
	printf("RSC-TEST: %s (%d checks, %d failures)\n", fails ? "FAIL" : "PASS", checks, fails);
	return fails ? 1 : 0;
}
