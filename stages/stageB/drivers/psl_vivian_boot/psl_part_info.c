// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_part_info.c - parsers for the Vivian boot image containers.
 *
 * Specification (clean room): docs/b7-boot-spec.md 2.1-2.6, 4.3, 4.4.
 * Interface and the list of accepted / refused inputs: psl_part_info.h.
 *
 * Shared by the kernel driver and by host tools: no allocation, no I/O, no
 * unaligned or out-of-bounds access (every read goes through the byte-wise
 * little-endian helpers below after an explicit length check).
 */
#ifdef __KERNEL__
#include <linux/crc32.h>
#include <linux/kernel.h>
#include <linux/string.h>
#else
#include <stdio.h>
#include <string.h>
#endif

#include "psl_part_info.h"

static u32 psl_le32(const u8 *p)
{
	return (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) |
	       ((u32)p[3] << 24);
}

static u64 psl_le64(const u8 *p)
{
	return (u64)psl_le32(p) | ((u64)psl_le32(p + 4) << 32);
}

static void psl_put_le32(u8 *p, u32 v)
{
	p[0] = v;
	p[1] = v >> 8;
	p[2] = v >> 16;
	p[3] = v >> 24;
}

#ifdef __KERNEL__
u32 psl_pi_crc32(const u8 *p, size_t len)
{
	return crc32_le(~0u, p, len) ^ ~0u;
}
#else
u32 psl_pi_crc32(const u8 *p, size_t len)
{
	u32 crc = ~(u32)0;
	unsigned int k;

	while (len--) {
		crc ^= *p++;
		for (k = 0; k < 8; k++)
			crc = (crc & 1) ? (crc >> 1) ^ 0xedb88320u : crc >> 1;
	}
	return ~crc;
}
#endif

/* ------------------------------------------------------------ image table */

static const char * const psl_boot_img_names[PSL_BOOT_NR_IMAGES] = {
	[PSL_BOOT_IMG_SBL]	= "sbl",
	[PSL_BOOT_IMG_SPL]	= "spl",
	[PSL_BOOT_IMG_DDR]	= "c_ddr",
	[PSL_BOOT_IMG_UBOOT]	= "uboot",
	[PSL_BOOT_IMG_KERNEL]	= "kernel",
	[PSL_BOOT_IMG_SCP_FW]	= "scp_fw",
};

const char *psl_boot_img_name(unsigned int id)
{
	return id < PSL_BOOT_NR_IMAGES ? psl_boot_img_names[id] : NULL;
}

char psl_boot_slot_char(unsigned int slot)
{
	return slot == PSL_BOOT_SLOT_B ? 'b' : 'a';
}

int psl_boot_fw_name(char *buf, size_t len, unsigned int id,
		     unsigned int slot)
{
	const char *name = psl_boot_img_name(id);
	int n;

	if (!name || !len)
		return -1;
	n = snprintf(buf, len, "vivian/%s_%c.img", name,
		     psl_boot_slot_char(slot));
	if (n < 0 || (size_t)n >= len)
		return -1;
	return n;
}

/* -------------------------------------------------------------- PART_INFO */

const char *psl_pi_strerror(enum psl_pi_err err)
{
	switch (err) {
	case PSL_PI_OK:		return "ok";
	case PSL_PI_E_SHORT:	return "header truncated";
	case PSL_PI_E_HDR_SIZE:	return "unknown header size";
	case PSL_PI_E_VERSION:	return "unknown header version";
	case PSL_PI_E_CRC:	return "header CRC mismatch";
	case PSL_PI_E_OVERFLOW:	return "payload offset overflows";
	case PSL_PI_E_RANGE:	return "payload outside the container";
	}
	return "?";
}

enum psl_pi_err psl_part_info_parse(const u8 *buf, size_t len,
				    u64 container_size,
				    struct psl_part_info *pi)
{
	static const char magic[PSL_PI_MAGIC_FIELD] = PSL_PI_MAGIC;
	u64 hdr_size, stored;

	/* the common fields end at 0x30 in both layouts */
	if (len < PSL_PI_HDR_V1)
		return PSL_PI_E_SHORT;
	memset(pi, 0, sizeof(*pi));

	hdr_size = psl_le64(buf + PSL_PI_OFF_HDR_SIZE);
	if (hdr_size != PSL_PI_HDR_V2 && hdr_size != PSL_PI_HDR_V1)
		return PSL_PI_E_HDR_SIZE;
	/* the 64-bit CRC field follows the header */
	if (len < hdr_size + 8)
		return PSL_PI_E_SHORT;
	pi->hdr_size = hdr_size;

	if (hdr_size == PSL_PI_HDR_V2) {
		if (psl_le64(buf + PSL_PI_OFF_VERSION) != PSL_PI_VERSION_V2)
			return PSL_PI_E_VERSION;
		pi->hdr_version = PSL_PI_VERSION_V2;
		pi->payload_crc = psl_le32(buf + PSL_PI_OFF_PAYLOAD_CRC);
	} else {
		pi->hdr_version = 1;
	}

	pi->hdr_crc = psl_pi_crc32(buf, hdr_size);
	stored = psl_le64(buf + hdr_size);
	if (!stored || stored != pi->hdr_crc)
		return PSL_PI_E_CRC;

	pi->blk_size = psl_le64(buf + PSL_PI_OFF_BLK_SIZE);
	pi->data_start_blk = psl_le64(buf + PSL_PI_OFF_START_BLK);
	pi->data_size_raw = psl_le64(buf + PSL_PI_OFF_DATA_SIZE);
	pi->data_size = (u32)pi->data_size_raw;

	if (pi->data_start_blk &&
	    pi->blk_size > PSL_PI_SIZE_UNKNOWN / pi->data_start_blk)
		return PSL_PI_E_OVERFLOW;
	pi->data_off = pi->blk_size * pi->data_start_blk;

	if (container_size != PSL_PI_SIZE_UNKNOWN &&
	    (pi->data_off > container_size ||
	     pi->data_size > container_size - pi->data_off))
		return PSL_PI_E_RANGE;

	if (memcmp(buf, magic, sizeof(magic)))
		pi->flags |= PSL_PI_F_MAGIC;
	if (pi->data_size_raw >> 32)
		pi->flags |= PSL_PI_F_SIZE_HIGH;
	if (pi->data_size && pi->data_off < PSL_PI_BLOCK)
		pi->flags |= PSL_PI_F_DATA_IN_HDR;
	return PSL_PI_OK;
}

/* ----------------------------------------------------------- VERSION_INFO */

bool psl_version_info_parse(const u8 *buf, size_t len,
			    struct psl_version_info *vi)
{
	static const char magic[16] = PSL_VI_MAGIC;
	u64 n;

	if (len < PSL_VI_HDR)
		return false;
	if (memcmp(buf, magic, sizeof(magic)))
		return false;
	if (psl_le32(buf + 0x28) != psl_pi_crc32(buf, 0x28))
		return false;
	memset(vi, 0, sizeof(*vi));
	memcpy(vi->md5, buf + 0x10, sizeof(vi->md5));
	vi->str_len_raw = psl_le64(buf + 0x20);
	n = vi->str_len_raw;
	if (n > PSL_VI_STR_MAX)
		n = PSL_VI_STR_MAX;
	if (n > len - PSL_VI_HDR)
		n = len - PSL_VI_HDR;
	memcpy(vi->str, buf + PSL_VI_HDR, n);
	vi->str[n] = '\0';
	/* a string with an embedded NUL ends there */
	vi->str_len = strlen(vi->str);
	return true;
}

/* ----------------------------------------------------------------- c_misc */

static bool psl_c_misc_copy_ok(const u8 *c, bool check_magic)
{
	u64 stored = psl_le64(c + 0x120);

	if (check_magic && psl_le32(c) != PSL_CMISC_MAGIC)
		return false;
	return stored == psl_pi_crc32(c, 0x120);
}

bool psl_c_misc_parse(const u8 *buf, size_t len, struct psl_c_misc *cm)
{
	const u8 *c;

	if (len < PSL_CMISC_SIZE)
		return false;
	memset(cm, 0, sizeof(*cm));
	if (psl_c_misc_copy_ok(buf, true)) {
		c = buf;
	} else if (psl_c_misc_copy_ok(buf + PSL_CMISC_COPY, false)) {
		c = buf + PSL_CMISC_COPY;
		cm->copy = 1;
	} else {
		return false;
	}
	cm->last_slot = c[0x14];
	cm->cmdline_off = psl_le32(c + 0x118);
	cm->cmdline_len = psl_le32(c + 0x11c);
	return true;
}

/* ------------------------------------------------------- boot information */

void psl_boot_info_init(struct psl_boot_info *bi, unsigned int slot)
{
	memset(bi, 0, sizeof(*bi));
	bi->magic = PSL_BOOT_INFO_MAGIC;
	bi->slot = slot == PSL_BOOT_SLOT_B ? PSL_BOOT_SLOT_B : PSL_BOOT_SLOT_A;
	bi->old_slot = bi->slot;
	bi->nr_stages = 2;
	bi->stage = 0;
	bi->threshold[0] = 3;
	bi->threshold[1] = 3;
	bi->unknown = 0xffffffffu;
}

void psl_boot_info_pack(const struct psl_boot_info *bi,
			u8 out[PSL_BOOT_INFO_SIZE])
{
	psl_put_le32(out, bi->magic);
	out[4] = bi->slot;
	out[5] = bi->old_slot;
	out[6] = bi->nr_stages;
	out[7] = bi->stage;
	out[8] = bi->threshold[0];
	out[9] = bi->threshold[1];
	out[10] = bi->cur_image;
	out[11] = bi->rsv;
	psl_put_le32(out + 12, bi->unknown);
}

void psl_boot_info_unpack(struct psl_boot_info *bi,
			  const u8 in[PSL_BOOT_INFO_SIZE])
{
	bi->magic = psl_le32(in);
	bi->slot = in[4];
	bi->old_slot = in[5];
	bi->nr_stages = in[6];
	bi->stage = in[7];
	bi->threshold[0] = in[8];
	bi->threshold[1] = in[9];
	bi->cur_image = in[10];
	bi->rsv = in[11];
	bi->unknown = psl_le32(in + 12);
}

/* ------------------------------------------------------ lite_ipc protocol */

bool psl_boot_req_decode(const u32 w[PSL_BOOT_MSG_WORDS],
			 struct psl_boot_req *req)
{
	if (w[0] != PSL_BOOT_MSG_ID)
		return false;
	req->cmd = w[1] & PSL_BOOT_CMD_MASK;
	req->image = w[3];
	req->addr = (u64)w[4] | ((u64)w[5] << 32);
	req->status = w[4];
	req->tag = w[6] & 0xffff;
	req->cmdline = ((w[6] >> 8) & 0xff) == PSL_BOOT_FLAG_CMDLINE;
	return true;
}

void psl_boot_reply_encode(const struct psl_boot_req *req, u32 sent,
			   u32 w[PSL_BOOT_MSG_WORDS])
{
	w[0] = PSL_BOOT_MSG_ID;
	w[1] = PSL_BOOT_REPLY_W1;
	w[2] = PSL_BOOT_REPLY_W2;
	w[3] = req->image;
	w[4] = sent;
	w[5] = 0;
	w[6] = req->tag;
}

/* ----------------------------------------------------- command line block */

bool psl_boot_cmdline_block(u8 *blk, const char *text, size_t len)
{
	if (len > PSL_BOOT_CMDLINE_MAX)
		return false;
	memset(blk, 0, PSL_BOOT_CMDLINE_BLOCK);
	psl_put_le32(blk, PSL_BOOT_CMDLINE_MAGIC);
	psl_put_le32(blk + 4, len);
	if (len)
		memcpy(blk + 8, text, len);
	return true;
}
