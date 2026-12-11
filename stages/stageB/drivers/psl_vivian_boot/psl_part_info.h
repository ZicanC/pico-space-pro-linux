/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * psl_part_info.h - Vivian boot image containers and the boot protocol words.
 *
 * Specification (clean room): docs/b7-boot-spec.md sections 2.1-2.6 (image
 * table, slots, PART_INFO header, VERSION_INFO trailer, c_misc record, boot
 * information) and 4.3/4.4 (lite_ipc message words, command line block).
 *
 * One implementation for the kernel driver (psl_vivian_boot) and for the
 * host tools and unit tests: psl_part_info.c builds with and without
 * __KERNEL__ and uses nothing but fixed-width integers. Every function
 * takes a buffer and its length and never reads outside it.
 *
 * What the parser accepts is the contract of the reference loader (spec
 * 2.3): header size 0xd0 (current) or 0x30 (old), header version 2 for the
 * current layout, CRC-32 of the header in a 64-bit field that must not be
 * zero. The magic string and the payload CRC are not checked. Deliberate
 * hardening on top of that contract (docs/b7-impl.md lists these):
 *   - a buffer shorter than the header and its CRC field is refused;
 *   - blk_size * data_start_blk must not overflow 64 bits;
 *   - with a known container size, payload offset + payload size must lie
 *     inside the container (the reference loader does not check this);
 * and three conditions are reported as flags without failing: an unexpected
 * magic, a data_size with bits above bit 31 (only the low 32 bits are used,
 * like the reference loader) and a payload that starts inside the header
 * block.
 */
#ifndef _PSL_PART_INFO_H
#define _PSL_PART_INFO_H

#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdbool.h>
#include <stddef.h>
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef char psl_host_widths_ok[(sizeof(u16) == 2 && sizeof(u32) == 4 &&
				 sizeof(u64) == 8) ? 1 : -1];
#endif

/* ------------------------------------------------------------ image table */
#define PSL_BOOT_NR_IMAGES	6
#define PSL_BOOT_IMG_SBL	0
#define PSL_BOOT_IMG_SPL	1
#define PSL_BOOT_IMG_DDR	2
#define PSL_BOOT_IMG_UBOOT	3
#define PSL_BOOT_IMG_KERNEL	4
#define PSL_BOOT_IMG_SCP_FW	5

#define PSL_BOOT_SLOT_A		0
#define PSL_BOOT_SLOT_B		1
#define PSL_BOOT_NR_SLOTS	2

/* Partition base name of image id ("uboot", "kernel", ...), NULL if id >= 6. */
const char *psl_boot_img_name(unsigned int id);
/* 'a' or 'b'; any slot value other than 1 is slot A (spec 2.2). */
char psl_boot_slot_char(unsigned int slot);
/*
 * Firmware file name of an image: "vivian/<name>_<slot>.img" (spec 3.4).
 * Returns the string length, or -1 for a bad id or a buffer that is too
 * small (nothing useful is written then).
 */
#define PSL_BOOT_FW_NAME_MAX	32
int psl_boot_fw_name(char *buf, size_t len, unsigned int id,
		     unsigned int slot);

/* -------------------------------------------------- PART_INFO (spec 2.3) */
#define PSL_PI_BLOCK		0x1000	/* the header block read by the loader */
#define PSL_PI_HDR_V2		0xd0
#define PSL_PI_HDR_V1		0x30
#define PSL_PI_VERSION_V2	2
#define PSL_PI_MAGIC		"PART_INFO"
#define PSL_PI_MAGIC_FIELD	16

/* header field offsets */
#define PSL_PI_OFF_HDR_SIZE	0x10
#define PSL_PI_OFF_BLK_SIZE	0x18
#define PSL_PI_OFF_START_BLK	0x20
#define PSL_PI_OFF_DATA_SIZE	0x28
#define PSL_PI_OFF_VERSION	0x30	/* current layout only */
#define PSL_PI_OFF_PAYLOAD_CRC	0xc8	/* current layout only, never checked */

/* error codes (positive; the kernel driver maps them to errnos) */
enum psl_pi_err {
	PSL_PI_OK = 0,
	PSL_PI_E_SHORT,		/* buffer shorter than header + CRC field */
	PSL_PI_E_HDR_SIZE,	/* hdr_size is neither 0xd0 nor 0x30 */
	PSL_PI_E_VERSION,	/* current layout with hdr_version != 2 */
	PSL_PI_E_CRC,		/* stored header CRC differs or is zero */
	PSL_PI_E_OVERFLOW,	/* blk_size * data_start_blk overflows */
	PSL_PI_E_RANGE,		/* payload does not fit in the container */
};

#define PSL_PI_F_MAGIC		0x1	/* magic is not "PART_INFO" (accepted) */
#define PSL_PI_F_SIZE_HIGH	0x2	/* data_size has bits above bit 31 */
#define PSL_PI_F_DATA_IN_HDR	0x4	/* payload starts inside the header block */

struct psl_part_info {
	u32 hdr_size;		/* 0xd0 or 0x30 */
	u32 hdr_version;	/* 2, or 1 for the old layout (no field) */
	u64 blk_size;
	u64 data_start_blk;
	u64 data_off;		/* blk_size * data_start_blk */
	u64 data_size_raw;	/* the 64-bit field as stored */
	u32 data_size;		/* what is transferred: the low 32 bits */
	u32 hdr_crc;		/* computed == stored */
	u32 payload_crc;	/* stored value (current layout), else 0 */
	u32 flags;		/* PSL_PI_F_* */
};

/*
 * Parses the header in buf[0..len). container_size is the size of the whole
 * container (partition or file) for the range check, or PSL_PI_SIZE_UNKNOWN
 * to skip that check. Returns PSL_PI_OK and fills *pi, or an error (pi is
 * then undefined).
 */
#define PSL_PI_SIZE_UNKNOWN	(~(u64)0)
enum psl_pi_err psl_part_info_parse(const u8 *buf, size_t len,
				    u64 container_size,
				    struct psl_part_info *pi);
const char *psl_pi_strerror(enum psl_pi_err err);

/* ----------------------------------------------- VERSION_INFO (spec 2.4) */
#define PSL_VI_MAGIC		"VERSION_INFO"
#define PSL_VI_HDR		0x30
#define PSL_VI_STR_MAX		63	/* longer strings are truncated */

struct psl_version_info {
	u8 md5[16];		/* MD5 of the payload as stored (not checked) */
	u32 str_len;		/* length of str */
	u64 str_len_raw;	/* the stored length */
	char str[PSL_VI_STR_MAX + 1];
};

/*
 * Parses the trailer block in buf[0..len) (buf = container + data_off +
 * data_size). The transfer path never needs it: a missing or damaged block
 * only means "no version". Returns true and fills *vi when the name and the
 * CRC of the first 0x28 bytes are right; the string is cut to what the
 * buffer holds and to 63 bytes.
 */
bool psl_version_info_parse(const u8 *buf, size_t len,
			    struct psl_version_info *vi);

/* --------------------------------------------------- c_misc (spec 2.5) */
#define PSL_CMISC_MAGIC		0x5aa5a55au
#define PSL_CMISC_COPY		0x128	/* size of one copy */
#define PSL_CMISC_SIZE		0x250	/* both copies */
#define PSL_CMISC_CMDLINE_MAX	0x80000

struct psl_c_misc {
	u8 copy;		/* 0 = primary, 1 = backup copy was used */
	u8 last_slot;		/* slot of the last successful boot */
	u32 cmdline_off;	/* dynamic command line, offset in c_misc */
	u32 cmdline_len;
};

/*
 * Parses the record at the start of c_misc: primary copy when its magic and
 * CRC are right, else the backup copy at 0x128 (CRC only). Returns false
 * when both are bad or the buffer is shorter than 0x250 bytes. Parsing
 * c_misc is the job of user space in the replacement design (spec 3.4): the
 * kernel driver does not call this, the host tools do.
 */
bool psl_c_misc_parse(const u8 *buf, size_t len, struct psl_c_misc *cm);

/* ---------------------------------------- boot information (spec 2.6) */
#define PSL_BOOT_INFO_SIZE	16
#define PSL_BOOT_INFO_MAGIC	0x12345678u

struct psl_boot_info {
	u32 magic;		/* PSL_BOOT_INFO_MAGIC while a boot is running */
	u8 slot;		/* 0 = A, 1 = B */
	u8 old_slot;
	u8 nr_stages;		/* 2 */
	u8 stage;		/* 0 = SPI, 1 = PCIe */
	u8 threshold[2];	/* 3, 3 */
	u8 cur_image;
	u8 rsv;
	u32 unknown;		/* 0xffffffff */
};

void psl_boot_info_init(struct psl_boot_info *bi, unsigned int slot);
void psl_boot_info_pack(const struct psl_boot_info *bi,
			u8 out[PSL_BOOT_INFO_SIZE]);
void psl_boot_info_unpack(struct psl_boot_info *bi,
			  const u8 in[PSL_BOOT_INFO_SIZE]);

/* ------------------------------------- lite_ipc protocol (spec 4.2/4.3) */
#define PSL_BOOT_MSG_ID		0x10630f01u	/* tx (1,0), rx (4,6) */
#define PSL_BOOT_MSG_WORDS	7
#define PSL_BOOT_CMD_MASK	0xfcffffffu	/* bits 25:24 are ignored */
#define PSL_BOOT_CMD_DOWNLOAD	1
#define PSL_BOOT_CMD_REPLY	2
#define PSL_BOOT_CMD_STATUS	3
#define PSL_BOOT_CMD_REPEAT	4	/* accepted by the reference, ignored here */
#define PSL_BOOT_REPLY_W1	0x01000002u
#define PSL_BOOT_REPLY_W2	0x0000001cu
#define PSL_BOOT_STATUS_OK	1
#define PSL_BOOT_FLAG_CMDLINE	1	/* DR6 bits 15:8 */
#define PSL_BOOT_SEG_MAX	0x19000000u	/* bytes per DMA segment */

struct psl_boot_req {
	u32 cmd;		/* DR1 with bits 25:24 cleared */
	u32 image;		/* DR3 */
	u64 addr;		/* DR5:DR4 (download) */
	u32 status;		/* DR4 (status) */
	u32 tag;		/* DR6 bits 15:0, echoed in the reply */
	bool cmdline;		/* DR6 bits 15:8 == 1 */
};

/* Decodes the 7 request words; false when w[0] is not PSL_BOOT_MSG_ID. */
bool psl_boot_req_decode(const u32 w[PSL_BOOT_MSG_WORDS],
			 struct psl_boot_req *req);
/* Builds the reply to a download request: sent = payload bytes sent. */
void psl_boot_reply_encode(const struct psl_boot_req *req, u32 sent,
			   u32 w[PSL_BOOT_MSG_WORDS]);

/* ------------------------------------ command line block (spec 4.4) */
#define PSL_BOOT_CMDLINE_BLOCK	0x80000		/* bytes, sent before image 4 */
#define PSL_BOOT_CMDLINE_MAGIC	0x12345678u
#define PSL_BOOT_CMDLINE_MAX	0x7fff7		/* longest text (without NUL) */

/*
 * Fills blk[0..PSL_BOOT_CMDLINE_BLOCK) for a command line of len bytes
 * (no NUL needed in text): magic, length, text, zeros. Returns false when
 * the text is too long (the download fails then).
 */
bool psl_boot_cmdline_block(u8 *blk, const char *text, size_t len);

/* CRC-32 (zlib, reflected 0xedb88320, init and final xor all ones). */
u32 psl_pi_crc32(const u8 *p, size_t len);

#endif /* _PSL_PART_INFO_H */
