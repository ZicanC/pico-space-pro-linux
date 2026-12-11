// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl-tool —— PICO Space Pro Linux initramfs 的小工具（静态链接）。
 *
 *   psl-tool lplist  <super-blockdev> [slot]           列出 super 里的逻辑分区
 *   psl-tool lpmap   <super-blockdev> <slot> <name>... 用 device-mapper（dm-linear）映射逻辑分区，
 *                                                       输出 "<name> <major>:<minor>"，节点建在 /dev/mapper/<name>
 *                                                       （Android 的分区：先找 <name>_<slot>，再找 <name>）
 *   psl-tool lpmapx  <super-blockdev> <slot> <name>...  同上，但只按精确名字找（PSL 自己的 psl_* 分区：
 *                                                       名字绝不能以 _a/_b 结尾，否则 Virtual A/B OTA 会改名/删除它）；
 *                                                       和 lpmap、fs_mgr 一样读当前槽的元数据
 *   psl-tool vabstatus <misc-blockdev>                  读 misc 里 AOSP 的 Virtual A/B 消息（偏移 32 KiB），
 *                                                       输出 none/unknown/snapshotted/merging/cancelled/absent
 *   psl-tool verityinfo <blockdev>                      读 PSL 槽镜像的 verity 头（erofs 之后的那一块），检查后输出 KEY=VALUE
 *   psl-tool veritymap <blockdev> <name> [eio|restart|panic]
 *                                                       按 verity 头建只读的 dm-verity 设备 /dev/mapper/<name>
 *   psl-tool dmremove <name>...                         删除映射
 *   psl-tool reboot  [arg]                              reboot(2) RESTART2，arg 如 bootloader / recovery
 *   psl-tool keyheld <keycode>                          任一 /dev/input/event* 上该键正按下则返回 0
 *   psl-tool selftest                                   SHA-256 自检（构建时运行）
 *
 * super 元数据格式参照 AOSP liblp（metadata_format.h，Apache-2.0），这里是独立实现。
 * 与 liblp 一样校验几何区、元数据头和表的 SHA-256，主副本校验失败时改用备份。
 * slot：'a'/'b' 或 "_a"/"_b" 或元数据槽号 0/1。逻辑分区名先找 <name><suffix>，再找 <name>。
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stddef.h>
#include <dirent.h>
#include <linux/dm-ioctl.h>
#include <linux/fs.h>
#include <linux/input.h>
#include <linux/reboot.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <unistd.h>

#define LP_RESERVED      4096
#define LP_GEOMETRY_SIZE 4096
#define LP_GEOMETRY_MAGIC 0x616c4467u
#define LP_HEADER_MAGIC   0x414C5030u
#define LP_SECTOR 512
#define LP_HEADER_V1_SIZE 128   /* v10.0 / v10.1 */
#define LP_HEADER_V2_SIZE 256   /* v10.2 扩展头 */
#define LP_TARGET_LINEAR 0
#define LP_TARGET_ZERO   1
#define LP_ATTR_READONLY      (1u << 0)
#define LP_ATTR_SLOT_SUFFIXED (1u << 1)
#define LP_ATTR_UPDATED       (1u << 2)
#define LP_ATTR_DISABLED      (1u << 3)

#pragma pack(push, 1)
struct lp_geometry { uint32_t magic, struct_size; uint8_t checksum[32]; uint32_t metadata_max_size, metadata_slot_count, logical_block_size; };
struct lp_tdesc { uint32_t offset, num_entries, entry_size; };
struct lp_header {
	uint32_t magic; uint16_t major, minor; uint32_t header_size; uint8_t header_checksum[32];
	uint32_t tables_size; uint8_t tables_checksum[32];
	struct lp_tdesc partitions, extents, groups, block_devices;
};
struct lp_partition { char name[36]; uint32_t attributes, first_extent_index, num_extents, group_index; };
struct lp_extent { uint64_t num_sectors; uint32_t target_type; uint64_t target_data; uint32_t target_source; };
struct lp_blockdev { uint64_t first_logical_sector; uint32_t alignment, alignment_offset; uint64_t size; char partition_name[36]; uint32_t flags; };
#pragma pack(pop)

struct lp {
	struct lp_geometry geo; struct lp_header hdr; uint8_t *tables;
	struct lp_partition *parts; struct lp_extent *exts; struct lp_blockdev *bdevs;
};

/* ---------- SHA-256（FIPS 180-4），只用来校验 liblp 元数据 ---------- */
static const uint32_t K256[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};
#define ROR32(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha256_block(uint32_t h[8], const uint8_t *p)
{
	uint32_t w[64], a, b, c, d, e, f, g, k, t1, t2;
	for (int i = 0; i < 16; i++)
		w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
	for (int i = 16; i < 64; i++) {
		uint32_t s0 = ROR32(w[i - 15], 7) ^ ROR32(w[i - 15], 18) ^ (w[i - 15] >> 3);
		uint32_t s1 = ROR32(w[i - 2], 17) ^ ROR32(w[i - 2], 19) ^ (w[i - 2] >> 10);
		w[i] = w[i - 16] + s0 + w[i - 7] + s1;
	}
	a = h[0]; b = h[1]; c = h[2]; d = h[3]; e = h[4]; f = h[5]; g = h[6]; k = h[7];
	for (int i = 0; i < 64; i++) {
		t1 = k + (ROR32(e, 6) ^ ROR32(e, 11) ^ ROR32(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
		t2 = (ROR32(a, 2) ^ ROR32(a, 13) ^ ROR32(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
		k = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
	}
	h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += k;
}

static void sha256(const void *data, size_t len, uint8_t out[32])
{
	uint32_t h[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
	const uint8_t *p = data;
	uint8_t blk[64];
	size_t i;
	for (i = 0; i + 64 <= len; i += 64) sha256_block(h, p + i);
	size_t rem = len - i;
	memset(blk, 0, sizeof(blk));
	if (rem) memcpy(blk, p + i, rem);
	blk[rem] = 0x80;
	if (rem >= 56) { sha256_block(h, blk); memset(blk, 0, sizeof(blk)); }
	uint64_t bits = (uint64_t)len * 8;
	for (int j = 0; j < 8; j++) blk[63 - j] = (uint8_t)(bits >> (8 * j));
	sha256_block(h, blk);
	for (int j = 0; j < 8; j++) {
		out[4 * j] = (uint8_t)(h[j] >> 24); out[4 * j + 1] = (uint8_t)(h[j] >> 16);
		out[4 * j + 2] = (uint8_t)(h[j] >> 8); out[4 * j + 3] = (uint8_t)h[j];
	}
}

static int die(const char *m) { fprintf(stderr, "psl-tool: %s: %s\n", m, errno ? strerror(errno) : "invalid"); return 1; }

static int pread_all(int fd, void *buf, size_t len, off_t off)
{
	size_t done = 0;
	while (done < len) {
		ssize_t r = pread(fd, (char *)buf + done, len - done, off + done);
		if (r <= 0) { if (r == 0) errno = EIO; return -1; }
		done += r;
	}
	return 0;
}

static int slot_number(const char *s)
{
	if (!s || !*s) return 0;
	if (s[0] == '_') s++;
	if (s[0] == 'a' || s[0] == 'A') return 0;
	if (s[0] == 'b' || s[0] == 'B') return 1;
	return atoi(s);
}

/* 几何区：与 liblp ParseGeometry 相同——魔数、结构大小、SHA-256（校验和字段置零后计算）、各字段合理 */
static int lp_geometry_ok(const struct lp_geometry *g)
{
	struct lp_geometry t = *g;
	uint8_t sum[32];
	if (g->magic != LP_GEOMETRY_MAGIC || g->struct_size != sizeof(*g)) return 0;
	memset(t.checksum, 0, sizeof(t.checksum));
	sha256(&t, sizeof(t), sum);
	if (memcmp(sum, g->checksum, sizeof(sum))) return 0;
	if (!g->metadata_slot_count || !g->metadata_max_size || g->metadata_max_size % LP_SECTOR ||
	    g->metadata_max_size > (1u << 24) || !g->logical_block_size || g->logical_block_size % LP_SECTOR) return 0;
	return 1;
}

/* 一份元数据（头 + 表）：与 liblp ReadMetadataHeader/ParseMetadata 相同的检查，任何一项不过都返回 -1 */
static int lp_read_at(int fd, struct lp *lp, off_t off)
{
	uint8_t raw[LP_HEADER_V2_SIZE], sum[32];
	struct lp_header *h = &lp->hdr;
	free(lp->tables); lp->tables = NULL;
	memset(raw, 0, sizeof(raw));
	if (pread_all(fd, raw, LP_HEADER_V1_SIZE, off)) return -1;
	memcpy(h, raw, sizeof(*h));
	errno = 0;
	if (h->magic != LP_HEADER_MAGIC || h->major != 10 || h->minor > 2) return -1;
	if (h->header_size != (h->minor < 2 ? LP_HEADER_V1_SIZE : LP_HEADER_V2_SIZE)) return -1;
	if (h->header_size > LP_HEADER_V1_SIZE &&
	    pread_all(fd, raw + LP_HEADER_V1_SIZE, h->header_size - LP_HEADER_V1_SIZE, off + LP_HEADER_V1_SIZE)) return -1;
	memset(raw + offsetof(struct lp_header, header_checksum), 0, 32);
	sha256(raw, h->header_size, sum);
	if (memcmp(sum, h->header_checksum, 32)) { errno = 0; return -1; }
	if (h->tables_size > lp->geo.metadata_max_size) { errno = 0; return -1; }
	lp->tables = malloc(h->tables_size ? h->tables_size : 1);
	if (!lp->tables || pread_all(fd, lp->tables, h->tables_size, off + h->header_size)) return -1;
	sha256(lp->tables, h->tables_size, sum);
	if (memcmp(sum, h->tables_checksum, 32)) { errno = 0; return -1; }
	struct lp_tdesc *d[] = { &h->partitions, &h->extents, &h->groups, &h->block_devices };
	/* 条目大小必须与 v10 的结构一致（liblp 同样拒绝其它大小） */
	size_t esz[] = { sizeof(struct lp_partition), sizeof(struct lp_extent), 48, sizeof(struct lp_blockdev) };
	for (int i = 0; i < 4; i++)
		if (d[i]->entry_size != esz[i] ||
		    (uint64_t)d[i]->offset + (uint64_t)d[i]->num_entries * d[i]->entry_size > h->tables_size) { errno = 0; return -1; }
	if (h->block_devices.num_entries == 0) { errno = 0; return -1; }
	lp->parts = (void *)(lp->tables + h->partitions.offset);
	lp->exts = (void *)(lp->tables + h->extents.offset);
	lp->bdevs = (void *)(lp->tables + h->block_devices.offset);
	for (uint32_t i = 0; i < h->partitions.num_entries; i++) {
		uint64_t end = (uint64_t)lp->parts[i].first_extent_index + lp->parts[i].num_extents;
		if (end > h->extents.num_entries || lp->parts[i].group_index >= h->groups.num_entries) { errno = 0; return -1; }
	}
	return 0;
}

static int lp_open(const char *dev, int slot, struct lp *lp)
{
	int fd = open(dev, O_RDONLY | O_CLOEXEC);
	if (fd < 0) return -1;
	memset(lp, 0, sizeof(*lp));
	/* 主几何区在 4096，备份在 8192；校验不过就用备份（与 liblp ReadLogicalPartitionGeometry 相同） */
	if (pread_all(fd, &lp->geo, sizeof(lp->geo), LP_RESERVED) || !lp_geometry_ok(&lp->geo)) {
		if (pread_all(fd, &lp->geo, sizeof(lp->geo), LP_RESERVED + LP_GEOMETRY_SIZE) || !lp_geometry_ok(&lp->geo)) {
			close(fd); errno = 0; return -1;
		}
		fprintf(stderr, "psl-tool: 主几何区校验失败，改用备份\n");
	}
	if (slot >= (int)lp->geo.metadata_slot_count) slot = 0;
	off_t base = LP_RESERVED + 2 * LP_GEOMETRY_SIZE;
	off_t primary = base + (off_t)slot * lp->geo.metadata_max_size;
	off_t backup = base + (off_t)lp->geo.metadata_slot_count * lp->geo.metadata_max_size + (off_t)slot * lp->geo.metadata_max_size;
	if (lp_read_at(fd, lp, primary)) {
		if (lp_read_at(fd, lp, backup)) { close(fd); return -1; }
		fprintf(stderr, "psl-tool: 槽 %d 的主元数据校验失败，改用备份\n", slot);
	}
	close(fd);
	return 0;
}

static struct lp_partition *lp_find(struct lp *lp, const char *name, int slot, int exact)
{
	char want[64];
	snprintf(want, sizeof(want), "%s_%c", name, 'a' + slot);
	for (int pass = exact ? 1 : 0; pass < 2; pass++)
		for (uint32_t i = 0; i < lp->hdr.partitions.num_entries; i++) {
			char n[37]; memcpy(n, lp->parts[i].name, 36); n[36] = 0;
			if (!strcmp(n, pass ? name : want)) return &lp->parts[i];
		}
	return NULL;
}

static int cmd_lplist(int argc, char **argv)
{
	struct lp lp;
	int slot = slot_number(argc > 3 ? argv[3] : NULL);
	if (lp_open(argv[2], slot, &lp)) return die("读取 super 元数据失败");
	printf("# metadata v%u.%u slots=%u max=%u block_devices=%u\n", lp.hdr.major, lp.hdr.minor,
	       lp.geo.metadata_slot_count, lp.geo.metadata_max_size, lp.hdr.block_devices.num_entries);
	for (uint32_t i = 0; i < lp.hdr.partitions.num_entries; i++) {
		struct lp_partition *p = &lp.parts[i];
		uint64_t sectors = 0;
		for (uint32_t e = 0; e < p->num_extents && p->first_extent_index + e < lp.hdr.extents.num_entries; e++)
			sectors += lp.exts[p->first_extent_index + e].num_sectors;
		printf("%.36s attrs=0x%x%s%s%s extents=%u size=%" PRIu64 "\n", p->name, p->attributes,
		       (p->attributes & LP_ATTR_READONLY) ? ",readonly" : "", (p->attributes & LP_ATTR_UPDATED) ? ",updated" : "",
		       (p->attributes & LP_ATTR_DISABLED) ? ",disabled" : "", p->num_extents, sectors * LP_SECTOR);
	}
	return 0;
}

static void dm_init(struct dm_ioctl *io, size_t size, const char *name)
{
	memset(io, 0, size);
	io->version[0] = DM_VERSION_MAJOR; io->version[1] = 0; io->version[2] = 0;
	io->data_size = size; io->data_start = sizeof(*io);
	if (name) snprintf(io->name, sizeof(io->name), "%s", name);
}

/* 可写映射前的额外检查：每个 linear extent 都要落在元数据声明的 super 大小之内，且不与同一张表里任何其它
 * 分区重叠（liblp 分配时绝不会这样）。万一元数据坏成这样还通过了校验，可写映射会直接写坏别的（Android 的）分区。 */
static int lp_extents_sane(struct lp *lp, struct lp_partition *p)
{
	uint64_t limit = lp->bdevs[0].size / LP_SECTOR;
	for (uint32_t e = 0; e < p->num_extents; e++) {
		struct lp_extent *x = &lp->exts[p->first_extent_index + e];
		if (x->target_type != LP_TARGET_LINEAR) continue;
		uint64_t a0 = x->target_data, a1 = a0 + x->num_sectors;
		if (a1 < a0 || a1 > limit) {
			fprintf(stderr, "psl-tool: %.36s 的 extent 超出 super（到第 %" PRIu64 " 扇区，super 只有 %" PRIu64 "），拒绝可写映射\n", p->name, a1, limit);
			return 0;
		}
		for (uint32_t i = 0; i < lp->hdr.partitions.num_entries; i++) {
			struct lp_partition *q = &lp->parts[i];
			if (q == p) continue;
			for (uint32_t f = 0; f < q->num_extents; f++) {
				struct lp_extent *y = &lp->exts[q->first_extent_index + f];
				if (y->target_type != LP_TARGET_LINEAR || y->target_source != x->target_source) continue;
				if (a0 < y->target_data + y->num_sectors && y->target_data < a1) {
					fprintf(stderr, "psl-tool: %.36s 与 %.36s 的 extent 重叠，拒绝可写映射\n", p->name, q->name);
					return 0;
				}
			}
		}
	}
	return 1;
}

static int dm_remove_name(int ctl, const char *name)
{
	struct dm_ioctl io;
	dm_init(&io, sizeof(io), name);
	return ioctl(ctl, DM_DEV_REMOVE, &io);
}

/* 先在用户态把整张 dm 表建好、检查完，再 DM_DEV_CREATE；之后任何一步失败都删掉刚建的设备。
 * 留下的空 dm 设备会占住名字：原厂第一阶段 init 给 slot 元数据里的每个逻辑分区建同名 dm 设备，
 * 名字被占用（EBUSY）就 FATAL 重启。 */
/* 表已经在用户态建好：建设备 → 装表 → 恢复 → 建 /dev/mapper 节点，输出 "<name> <major>:<minor>"。
 * 任何一步失败都删掉刚建的设备（留下的空设备会占住名字）。 */
static int dm_commit(struct dm_ioctl *io, const char *name)
{
	int ctl, created = 0, rc = 1;
	struct dm_ioctl c;
	ctl = open("/dev/mapper/control", O_RDWR | O_CLOEXEC);
	if (ctl < 0) return die("打开 /dev/mapper/control 失败");
	dm_init(&c, sizeof(c), name);
	if (ioctl(ctl, DM_DEV_CREATE, &c)) { die("DM_DEV_CREATE"); goto out; }
	created = 1;
	if (ioctl(ctl, DM_TABLE_LOAD, io)) { die("DM_TABLE_LOAD"); goto out; }
	dm_init(&c, sizeof(c), name);
	if (ioctl(ctl, DM_DEV_SUSPEND, &c)) { die("DM_DEV_SUSPEND(resume)"); goto out; }
	dev_t d = c.dev;
	mkdir("/dev/mapper", 0755);
	char path[300];
	snprintf(path, sizeof(path), "/dev/mapper/%s", name);
	if (access(path, F_OK) != 0) mknod(path, S_IFBLK | 0600, makedev(major(d), minor(d)));
	printf("%s %u:%u\n", name, major(d), minor(d));
	rc = 0;
out:
	if (rc && created) {
		int e = errno;
		if (dm_remove_name(ctl, name)) fprintf(stderr, "psl-tool: 回滚：删除 %s 失败: %s\n", name, strerror(errno));
		errno = e;
	}
	close(ctl);
	return rc;
}

static int dm_map(dev_t superdev, struct lp *lp, struct lp_partition *p, const char *name)
{
	/* 每个 target：dm_target_spec（40 字节）+ "MAJ:MIN 扇区" 参数，对齐到 8 字节，64 字节足够 */
	size_t sz = sizeof(struct dm_ioctl) + (size_t)p->num_extents * (sizeof(struct dm_target_spec) + 64) + 64;
	char *buf = calloc(1, sz);
	struct dm_ioctl *io = (void *)buf;
	int rc = 1;
	if (!buf) { die("内存不足"); goto out; }

	dm_init(io, sz, name);
	/* 和 Android fs_mgr 一样按分区属性决定只读；PSL_LP_FORCE_RO=1 时全部只读 */
	/* PSL_LP_FORCE_RW=1：不管 LP 的只读属性，可写映射（只给 PSL 自己的非活动槽用；FORCE_RO 优先） */
	if (getenv("PSL_LP_FORCE_RO") || ((p->attributes & LP_ATTR_READONLY) && !getenv("PSL_LP_FORCE_RW"))) io->flags = DM_READONLY_FLAG;
	if (!(io->flags & DM_READONLY_FLAG) && !lp_extents_sane(lp, p)) goto out;
	size_t off = sizeof(*io);
	uint64_t start = 0;
	for (uint32_t e = 0; e < p->num_extents; e++) {
		uint32_t idx = p->first_extent_index + e;
		if (idx >= lp->hdr.extents.num_entries) { errno = 0; die("extent 越界"); goto out; }
		struct lp_extent *x = &lp->exts[idx];
		struct dm_target_spec *t = (void *)(buf + off);
		char *params = (char *)(t + 1);
		size_t room = sz - off - sizeof(*t);
		int n = 0;
		memset(t, 0, sizeof(*t));
		t->sector_start = start; t->length = x->num_sectors;
		if (x->target_type == LP_TARGET_ZERO) {
			strcpy(t->target_type, "zero"); params[0] = 0;
		} else if (x->target_type == LP_TARGET_LINEAR) {
			if (x->target_source != 0) { errno = 0; die("暂不支持多块设备（retrofit）super"); goto out; }
			strcpy(t->target_type, "linear");
			n = snprintf(params, room, "%u:%u %" PRIu64, major(superdev), minor(superdev), x->target_data);
			if (n < 0 || (size_t)n >= room) { errno = 0; die("dm 表缓冲区不够"); goto out; }
		} else { errno = 0; die("未知 extent 类型"); goto out; }
		size_t len = (sizeof(*t) + (size_t)n + 1 + 7) & ~(size_t)7;
		if (off + len > sz) { errno = 0; die("dm 表缓冲区不够"); goto out; }
		t->next = len; off += len; start += x->num_sectors; io->target_count++;
	}

	rc = dm_commit(io, name);
out:
	free(buf);
	return rc;
}

static int cmd_lpmap(int argc, char **argv, int exact)
{
	struct lp lp; struct stat st;
	int slot = slot_number(argv[3]);
	int first = 4;
	if (stat(argv[2], &st) || !S_ISBLK(st.st_mode)) return die("super 必须是块设备");
	if (lp_open(argv[2], slot, &lp)) return die("读取 super 元数据失败");
	int rc = 0;
	for (int i = first; i < argc; i++) {
		struct lp_partition *p = lp_find(&lp, argv[i], slot, exact);
		if (!p) { fprintf(stderr, "psl-tool: 找不到逻辑分区 %s\n", argv[i]); rc = 2; continue; }
		if (p->attributes & LP_ATTR_DISABLED) { fprintf(stderr, "psl-tool: %.36s 带 DISABLED 属性，拒绝映射\n", p->name); rc = 2; continue; }
		if (p->num_extents == 0) { fprintf(stderr, "psl-tool: %s 没有 extent（空分区）\n", argv[i]); rc = 2; continue; }
		char name[64]; snprintf(name, sizeof(name), "%.36s", p->name);
		if (dm_map(st.st_rdev, &lp, p, name)) rc = 1;
	}
	return rc;
}

/* ---------- dm-verity（PSL 槽镜像：erofs + PSL verity 头 + veritysetup 哈希树，见 rootfs 的 mkverity）---------- */
#define EROFS_SB_OFF 1024
#define EROFS_MAGIC  0xE0F5E1E2u
#define VBLOCK 4096
struct verity {
	uint64_t data_blocks, hash_start, image_bytes;
	char salt[129], root[65];
};
static int is_hex(const char *s, size_t minlen, size_t maxlen)
{
	size_t n = strlen(s);
	if (n < minlen || n > maxlen || (n & 1)) return 0;
	for (; *s; s++) if (!((*s >= '0' && *s <= '9') || (*s >= 'a' && *s <= 'f'))) return 0;
	return 1;
}
/* 在头里找 "key=" 开头的一行，值复制到 out（去掉换行）。找不到返回 0 */
static int hdr_get(const char *hdr, const char *key, char *out, size_t outsz)
{
	size_t kl = strlen(key);
	for (const char *p = hdr; p && *p; p = strchr(p, '\n') ? strchr(p, '\n') + 1 : NULL) {
		if (!strncmp(p, key, kl) && p[kl] == '=') {
			const char *v = p + kl + 1, *e = strchr(v, '\n');
			size_t n = e ? (size_t)(e - v) : strlen(v);
			if (n >= outsz) return 0;
			memcpy(out, v, n); out[n] = 0;
			return 1;
		}
	}
	return 0;
}
static int hdr_u64(const char *hdr, const char *key, uint64_t *out)
{
	char v[32], *end;
	if (!hdr_get(hdr, key, v, sizeof(v)) || !v[0] || strlen(v) > 18) return 0;
	for (char *p = v; *p; p++) if (*p < '0' || *p > '9') return 0;
	*out = strtoull(v, &end, 10);
	return *end == 0;
}
/* 读并检查 verity 头。返回 0 = 可用；1 = 不是带 verity 的 PSL 槽镜像或头不合法（原因写到 stderr） */
static int verity_read(int fd, struct verity *v)
{
	uint8_t sb[128];
	char hdr[VBLOCK + 1], tmp[32];
	uint64_t devsize = 0, dbs = 0, hbs = 0, d;
	errno = 0;
	if (ioctl(fd, BLKGETSIZE64, &devsize)) {            /* 普通文件（测试）：用文件大小 */
		struct stat st;
		if (fstat(fd, &st)) return die("读设备大小失败");
		devsize = (uint64_t)st.st_size;
	}
	errno = 0;
	if (pread_all(fd, sb, sizeof(sb), EROFS_SB_OFF)) return die("读 erofs 超级块失败");
	errno = 0;
	uint32_t magic, blocks;
	memcpy(&magic, sb, 4); memcpy(&blocks, sb + 36, 4);
	if (magic != EROFS_MAGIC) return die("不是 erofs");
	if (sb[12] < 9 || sb[12] > 16) return die("erofs 块大小不合理");
	d = (uint64_t)blocks << sb[12];
	if (!d || d % VBLOCK || d + 3 * (uint64_t)VBLOCK > devsize) return die("erofs 之后放不下 verity 头");
	if (pread_all(fd, hdr, VBLOCK, (off_t)d)) return die("读 verity 头失败");
	errno = 0;
	hdr[VBLOCK] = 0;
	if (strncmp(hdr, "PSLVERITY1\n", 11)) return die("没有 PSL verity 头");
	memset(v, 0, sizeof(*v));
	if (!hdr_u64(hdr, "data_blocks", &v->data_blocks) || !hdr_u64(hdr, "hash_start_block", &v->hash_start) ||
	    !hdr_u64(hdr, "image_bytes", &v->image_bytes) || !hdr_u64(hdr, "data_block_size", &dbs) ||
	    !hdr_u64(hdr, "hash_block_size", &hbs) || !hdr_get(hdr, "algorithm", tmp, sizeof(tmp)) ||
	    !hdr_get(hdr, "salt", v->salt, sizeof(v->salt)) || !hdr_get(hdr, "root_hash", v->root, sizeof(v->root)))
		return die("verity 头缺少字段");
	if (dbs != VBLOCK || hbs != VBLOCK || strcmp(tmp, "sha256")) return die("verity 头：只支持 4096 字节块和 sha256");
	if (!is_hex(v->root, 64, 64) || !is_hex(v->salt, 2, 128)) return die("verity 头：root_hash 或 salt 不是十六进制");
	if (v->data_blocks * VBLOCK != d) return die("verity 头：data_blocks 与 erofs 大小不符");
	if (v->image_bytes % VBLOCK || v->image_bytes > devsize) return die("verity 头：镜像比设备大");
	if (v->hash_start != v->data_blocks + 2 || v->hash_start >= v->image_bytes / VBLOCK) return die("verity 头：hash_start_block 不合理");
	return 0;
}
static int cmd_verityinfo(char **argv)
{
	struct verity v;
	int fd = open(argv[2], O_RDONLY | O_CLOEXEC);
	if (fd < 0) return die(argv[2]);
	int rc = verity_read(fd, &v);
	close(fd);
	if (rc) return 1;
	printf("data_blocks=%" PRIu64 "\nhash_start_block=%" PRIu64 "\nimage_bytes=%" PRIu64 "\nalgorithm=sha256\nsalt=%s\nroot_hash=%s\n",
	       v.data_blocks, v.hash_start, v.image_bytes, v.salt, v.root);
	return 0;
}
static int cmd_veritymap(int argc, char **argv)
{
	struct verity v;
	struct stat st;
	const char *mode = argc > 4 ? argv[4] : "eio", *opt = "";
	if (!strcmp(mode, "restart")) opt = " 1 restart_on_corruption";
	else if (!strcmp(mode, "panic")) opt = " 1 panic_on_corruption";
	else if (strcmp(mode, "eio")) { errno = 0; return die("模式只能是 eio、restart、panic"); }
	int fd = open(argv[2], O_RDONLY | O_CLOEXEC);
	if (fd < 0) return die(argv[2]);
	if (fstat(fd, &st) || !S_ISBLK(st.st_mode)) { close(fd); errno = 0; return die("veritymap 需要块设备"); }
	int rc = verity_read(fd, &v);
	close(fd);
	if (rc) return 1;
	size_t sz = sizeof(struct dm_ioctl) + sizeof(struct dm_target_spec) + 512;
	char *buf = calloc(1, sz);
	if (!buf) return die("内存不足");
	struct dm_ioctl *io = (void *)buf;
	dm_init(io, sz, argv[3]);
	io->flags = DM_READONLY_FLAG;
	io->target_count = 1;
	struct dm_target_spec *t = (void *)(buf + sizeof(*io));
	char *params = (char *)(t + 1);
	t->sector_start = 0; t->length = v.data_blocks * (VBLOCK / 512);
	strcpy(t->target_type, "verity");
	/* 版本 1，数据设备和哈希设备是同一个；数据块、哈希块都是 4096 */
	int n = snprintf(params, 500, "1 %u:%u %u:%u %d %d %" PRIu64 " %" PRIu64 " sha256 %s %s%s",
	                 major(st.st_rdev), minor(st.st_rdev), major(st.st_rdev), minor(st.st_rdev), VBLOCK, VBLOCK,
	                 v.data_blocks, v.hash_start, v.root, v.salt, opt);
	if (n < 0 || n >= 500) { free(buf); errno = 0; return die("dm 表缓冲区不够"); }
	t->next = (sizeof(*t) + (size_t)n + 1 + 7) & ~(size_t)7;
	rc = dm_commit(io, argv[3]);
	free(buf);
	return rc;
}

static int cmd_dmremove(int argc, char **argv)
{
	int ctl = open("/dev/mapper/control", O_RDWR | O_CLOEXEC), rc = 0;
	if (ctl < 0) return die("打开 /dev/mapper/control 失败");
	for (int i = 2; i < argc; i++) {
		if (dm_remove_name(ctl, argv[i])) { fprintf(stderr, "psl-tool: 删除 %s: %s\n", argv[i], strerror(errno)); rc = 1; }
		char path[300]; snprintf(path, sizeof(path), "/dev/mapper/%s", argv[i]); unlink(path);
	}
	close(ctl);
	return rc;
}

static int cmd_reboot(int argc, char **argv)
{
	sync();
	if (argc > 2)
		syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART2, argv[2]);
	syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART, NULL);
	return die("reboot");
}

/* AOSP bootloader_message.h：misc_virtual_ab_message 位于 misc 分区偏移 32 KiB（SYSTEM_SPACE_OFFSET_IN_MISC），
 * { u8 version; u32 magic = 0x56740AB0; u8 merge_status; u8 source_slot; u8 reserved[57]; }，merge_status 取
 * android.hardware.boot MergeStatus：0 NONE、1 UNKNOWN、2 SNAPSHOTTED、3 MERGING、4 CANCELLED。 */
static int cmd_vabstatus(int argc, char **argv)
{
	(void)argc;
	unsigned char m[64];
	static const char *names[] = { "none", "unknown", "snapshotted", "merging", "cancelled" };
	int fd = open(argv[2], O_RDONLY | O_CLOEXEC);
	if (fd < 0) return die("打开 misc 失败");
	if (pread_all(fd, m, sizeof(m), 32 * 1024)) { close(fd); return die("读取 misc 失败"); }
	close(fd);
	uint32_t magic = m[1] | (m[2] << 8) | (m[3] << 16) | ((uint32_t)m[4] << 24);
	if (magic != 0x56740AB0u) { printf("absent\n"); return 0; }
	unsigned st = m[5];
	printf("%s version=%u source_slot=%u\n", st < 5 ? names[st] : "invalid", m[0], m[6]);
	return 0;
}

static int cmd_keyheld(int argc, char **argv)
{
	(void)argc;
	int code = atoi(argv[2]);
	if (code <= 0 || code > KEY_MAX) return 64;
	DIR *d = opendir("/dev/input");
	if (!d) return 1;
	struct dirent *e; int held = 0;
	while (!held && (e = readdir(d))) {
		if (strncmp(e->d_name, "event", 5)) continue;
		char path[300]; snprintf(path, sizeof(path), "/dev/input/%s", e->d_name);
		int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
		if (fd < 0) continue;
		unsigned char bits[KEY_MAX / 8 + 1]; memset(bits, 0, sizeof(bits));
		if (ioctl(fd, EVIOCGKEY(sizeof(bits)), bits) >= 0 && (bits[code / 8] & (1 << (code % 8)))) held = 1;
		close(fd);
	}
	closedir(d);
	return held ? 0 : 1;
}

/* 构建时运行：FIPS 180-2 附录 B 的测试向量 */
static int cmd_selftest(void)
{
	static const struct { const char *msg; const char *hex; } v[] = {
		{ "", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" },
		{ "abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" },
		{ "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1" },
	};
	uint8_t sum[32];
	char hex[65];
	for (size_t i = 0; i < sizeof(v) / sizeof(v[0]); i++) {
		sha256(v[i].msg, strlen(v[i].msg), sum);
		for (int j = 0; j < 32; j++) snprintf(hex + 2 * j, 3, "%02x", sum[j]);
		if (strcmp(hex, v[i].hex)) { fprintf(stderr, "psl-tool: SHA-256 自检失败（向量 %zu）\n", i); return 1; }
	}
	/* 一百万个 'a'（跨很多块） */
	static uint8_t a[1000000];
	memset(a, 'a', sizeof(a));
	sha256(a, sizeof(a), sum);
	for (int j = 0; j < 32; j++) snprintf(hex + 2 * j, 3, "%02x", sum[j]);
	if (strcmp(hex, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0")) { fprintf(stderr, "psl-tool: SHA-256 自检失败（百万 a）\n"); return 1; }
	printf("sha256 selftest ok\n");
	return 0;
}

int main(int argc, char **argv)
{
	if (argc == 2 && !strcmp(argv[1], "selftest")) return cmd_selftest();
	if (argc >= 3 && !strcmp(argv[1], "keyheld")) return cmd_keyheld(argc, argv);
	if (argc >= 3 && !strcmp(argv[1], "lplist")) return cmd_lplist(argc, argv);
	if (argc >= 5 && !strcmp(argv[1], "lpmap")) return cmd_lpmap(argc, argv, 0);
	if (argc >= 5 && !strcmp(argv[1], "lpmapx")) return cmd_lpmap(argc, argv, 1);
	if (argc >= 3 && !strcmp(argv[1], "vabstatus")) return cmd_vabstatus(argc, argv);
	if (argc == 3 && !strcmp(argv[1], "verityinfo")) return cmd_verityinfo(argv);
	if (argc >= 4 && !strcmp(argv[1], "veritymap")) return cmd_veritymap(argc, argv);
	if (argc >= 3 && !strcmp(argv[1], "dmremove")) return cmd_dmremove(argc, argv);
	if (argc >= 2 && !strcmp(argv[1], "reboot")) return cmd_reboot(argc, argv);
	fprintf(stderr, "用法: psl-tool lplist <super> [slot] | lpmap <super> <slot> <name>... | lpmapx <super> <slot> <name>... | vabstatus <misc> | verityinfo <dev> | veritymap <dev> <name> [eio|restart|panic] | dmremove <name>... | reboot [arg] | keyheld <code>\n");
	return 64;
}
