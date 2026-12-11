// psl-apex：不依赖 apexd，把 Android 的 .apex / .capex 挂到 <目标>/<apex 名>。
//
//   psl-apex info  <文件.apex|.capex>
//   psl-apex mount <文件.apex|.capex> <apex 根目录> [--work <目录>]
//   psl-apex mount-all <apex 根目录> [--work <目录>] [--only 名字,名字…] <含 apex 的目录>…
//
// .apex 是一个 zip，里面的 apex_payload.img（ext4 或 erofs）以"存储"方式放置，
// 所以可以直接用带偏移的回环设备只读挂载（apexd 也是这么做的，另外加 dm-verity；
// 这里不做 verity：底下的 system/vendor 分区本身由 AVB 保护）。
// .capex 是压缩过的：zip 里的 original_apex 用 deflate 压着一个普通 .apex，
// 先解压到 --work 目录（默认 /run/psl/apex）再挂。
// apex 名取自 apex_manifest.pb 的第 1 个字段（name）。
//
// 只用到 zlib。构建：cc -O2 -o psl-apex psl-apex.c -lz
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/loop.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>
#include <zlib.h>

#define die(...) do { fprintf(stderr, "psl-apex: " __VA_ARGS__); fputc('\n', stderr); exit(1); } while (0)
#define warn(...) do { fprintf(stderr, "psl-apex: " __VA_ARGS__); fputc('\n', stderr); } while (0)

static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t rd32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

struct zentry {
    int found;
    uint16_t method;
    uint64_t csize, usize, data_off;
};

static int pread_full(int fd, void *buf, size_t n, off_t off) {
    uint8_t *p = buf;
    while (n) {
        ssize_t r = pread(fd, p, n, off);
        if (r <= 0) return -1;
        p += r; n -= (size_t)r; off += r;
    }
    return 0;
}

// 在 zip 里找一个条目（不支持 zip64：apex 不会超过 4 GiB）
static int zip_find(int fd, const char *name, struct zentry *e) {
    memset(e, 0, sizeof(*e));
    struct stat st;
    if (fstat(fd, &st) < 0) return -1;
    size_t tail = st.st_size < 65557 ? (size_t)st.st_size : 65557;
    uint8_t *buf = malloc(tail);
    if (!buf || pread_full(fd, buf, tail, st.st_size - (off_t)tail) < 0) { free(buf); return -1; }
    ssize_t i;
    for (i = (ssize_t)tail - 22; i >= 0; i--)
        if (rd32(buf + i) == 0x06054b50) break;
    if (i < 0) { free(buf); return -1; }
    uint16_t count = rd16(buf + i + 10);
    uint32_t cd_size = rd32(buf + i + 12), cd_off = rd32(buf + i + 16);
    free(buf);
    uint8_t *cd = malloc(cd_size ? cd_size : 1);
    if (!cd || pread_full(fd, cd, cd_size, cd_off) < 0) { free(cd); return -1; }
    size_t p = 0, nlen = strlen(name);
    for (uint16_t k = 0; k < count && p + 46 <= cd_size; k++) {
        if (rd32(cd + p) != 0x02014b50) break;
        uint16_t fn = rd16(cd + p + 28), ex = rd16(cd + p + 30), cm = rd16(cd + p + 32);
        if (fn == nlen && p + 46 + fn <= cd_size && memcmp(cd + p + 46, name, nlen) == 0) {
            uint8_t lh[30];
            uint32_t lho = rd32(cd + p + 42);
            if (pread_full(fd, lh, 30, lho) < 0 || rd32(lh) != 0x04034b50) break;
            e->found = 1;
            e->method = rd16(cd + p + 10);
            e->csize = rd32(cd + p + 20);
            e->usize = rd32(cd + p + 24);
            e->data_off = (uint64_t)lho + 30 + rd16(lh + 26) + rd16(lh + 28);
            break;
        }
        p += 46u + fn + ex + cm;
    }
    free(cd);
    return e->found ? 0 : -1;
}

// 把一个条目读进内存（存储或 deflate）
static uint8_t *zip_read(int fd, const struct zentry *e) {
    uint8_t *out = malloc(e->usize ? e->usize : 1);
    if (!out) return NULL;
    if (e->method == 0) {
        if (pread_full(fd, out, e->usize, (off_t)e->data_off) < 0) { free(out); return NULL; }
        return out;
    }
    if (e->method != 8) { free(out); return NULL; }
    uint8_t *in = malloc(e->csize ? e->csize : 1);
    if (!in || pread_full(fd, in, e->csize, (off_t)e->data_off) < 0) { free(in); free(out); return NULL; }
    z_stream z = {0};
    z.next_in = in; z.avail_in = (uInt)e->csize; z.next_out = out; z.avail_out = (uInt)e->usize;
    int ok = inflateInit2(&z, -15) == Z_OK && inflate(&z, Z_FINISH) == Z_STREAM_END;
    inflateEnd(&z);
    free(in);
    if (!ok) { free(out); return NULL; }
    return out;
}

// 把 deflate 条目流式解压到文件
static int zip_extract(int fd, const struct zentry *e, const char *dst) {
    char tmp[4096];
    snprintf(tmp, sizeof tmp, "%s.tmp", dst);
    int ofd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (ofd < 0) return -1;
    static uint8_t ibuf[1 << 16], obuf[1 << 16];
    int rc = -1;
    if (e->method == 0) {
        uint64_t left = e->usize, off = e->data_off;
        while (left) {
            size_t n = left < sizeof ibuf ? (size_t)left : sizeof ibuf;
            if (pread_full(fd, ibuf, n, (off_t)off) < 0 || write(ofd, ibuf, n) != (ssize_t)n) goto out;
            left -= n; off += n;
        }
        rc = 0;
    } else if (e->method == 8) {
        z_stream z = {0};
        if (inflateInit2(&z, -15) != Z_OK) goto out;
        uint64_t left = e->csize, off = e->data_off;
        int zr = Z_OK;
        while (zr != Z_STREAM_END) {
            if (z.avail_in == 0) {
                size_t n = left < sizeof ibuf ? (size_t)left : sizeof ibuf;
                if (n == 0 || pread_full(fd, ibuf, n, (off_t)off) < 0) break;
                left -= n; off += n;
                z.next_in = ibuf; z.avail_in = (uInt)n;
            }
            z.next_out = obuf; z.avail_out = sizeof obuf;
            zr = inflate(&z, Z_NO_FLUSH);
            if (zr != Z_OK && zr != Z_STREAM_END) break;
            size_t have = sizeof obuf - z.avail_out;
            if (have && write(ofd, obuf, have) != (ssize_t)have) { zr = Z_ERRNO; break; }
        }
        inflateEnd(&z);
        if (zr == Z_STREAM_END) rc = 0;
    }
out:
    close(ofd);
    if (rc == 0) rc = rename(tmp, dst);
    else unlink(tmp);
    return rc;
}

// apex_manifest.pb：字段 1（name，长度前缀字符串）、字段 2（version，varint）
static int manifest_parse(const uint8_t *pb, size_t n, char *name, size_t namesz, uint64_t *version) {
    size_t p = 0;
    name[0] = 0; *version = 0;
    while (p < n) {
        uint64_t key = 0; int sh = 0;
        while (p < n) { uint8_t b = pb[p++]; key |= (uint64_t)(b & 0x7f) << sh; sh += 7; if (!(b & 0x80)) break; }
        uint64_t v = 0; sh = 0;
        int wt = key & 7; uint64_t field = key >> 3;
        if (wt == 0 || wt == 2) {
            while (p < n) { uint8_t b = pb[p++]; v |= (uint64_t)(b & 0x7f) << sh; sh += 7; if (!(b & 0x80)) break; }
        }
        if (wt == 0) { if (field == 2) *version = v; }
        else if (wt == 2) {
            if (v > n - p) return -1;
            if (field == 1 && v < namesz) { memcpy(name, pb + p, v); name[v] = 0; }
            p += v;
        } else if (wt == 1) p += 8;
        else if (wt == 5) p += 4;
        else return -1;
    }
    for (char *c = name; *c; c++)
        if (!((*c >= 'a' && *c <= 'z') || (*c >= 'A' && *c <= 'Z') || (*c >= '0' && *c <= '9') || *c == '.' || *c == '_' || *c == '-'))
            return -1;
    return name[0] && strcmp(name, ".") && strcmp(name, "..") ? 0 : -1;
}

static void mkdir_p(const char *path) {
    char tmp[4096];
    snprintf(tmp, sizeof tmp, "%s", path);
    for (char *p = tmp + 1; *p; p++)
        if (*p == '/') { *p = 0; mkdir(tmp, 0755); *p = '/'; }
    mkdir(tmp, 0755);
}

static const char *fs_type(int fd, uint64_t off) {
    uint8_t b[2048];
    if (pread_full(fd, b, sizeof b, (off_t)off) < 0) return NULL;
    if (rd32(b + 1024) == 0xE0F5E1E2) return "erofs";
    if (rd16(b + 1024 + 56) == 0xEF53) return "ext4";
    return NULL;
}

// 带偏移的只读回环设备；没有 /dev/loop-control 节点时按需 mknod（原厂内核没有 devtmpfs）
static int loop_setup(int backing, uint64_t off, uint64_t size, char *dev, size_t devsz) {
    int ctl = open("/dev/loop-control", O_RDWR | O_CLOEXEC);
    if (ctl < 0 && errno == ENOENT) {
        mknod("/dev/loop-control", S_IFCHR | 0600, makedev(10, 237));
        ctl = open("/dev/loop-control", O_RDWR | O_CLOEXEC);
    }
    if (ctl < 0) return -1;
    for (int tries = 0; tries < 64; tries++) {
        int n = ioctl(ctl, LOOP_CTL_GET_FREE);
        if (n < 0) break;
        snprintf(dev, devsz, "/dev/loop%d", n);
        int lfd = open(dev, O_RDWR | O_CLOEXEC);
        if (lfd < 0 && errno == ENOENT) {
            mknod(dev, S_IFBLK | 0600, makedev(7, n));
            lfd = open(dev, O_RDWR | O_CLOEXEC);
        }
        if (lfd < 0) break;
        struct loop_config cfg = {0};
        cfg.fd = (uint32_t)backing;
        cfg.block_size = 4096;
        cfg.info.lo_offset = off;
        cfg.info.lo_sizelimit = size;
        cfg.info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR;
        if (ioctl(lfd, LOOP_CONFIGURE, &cfg) == 0) { close(ctl); return lfd; }
        int e = errno;
        close(lfd);
        if (e != EBUSY) { errno = e; break; }
    }
    close(ctl);
    return -1;
}

struct apex {
    char name[256];
    uint64_t version;
    struct zentry payload;
    const char *fstype;
    int fd;             // 含 apex_payload.img 的那个 zip
    char path[4096];    // 它的路径（capex 解压后是 work 目录里的文件）
    int compressed;
};

static int apex_open(const char *file, const char *work, struct apex *a, int extract) {
    memset(a, 0, sizeof *a);
    a->fd = open(file, O_RDONLY | O_CLOEXEC);
    if (a->fd < 0) { warn("%s: %s", file, strerror(errno)); return -1; }
    snprintf(a->path, sizeof a->path, "%s", file);
    struct zentry m, orig;
    if (zip_find(a->fd, "apex_manifest.pb", &m) < 0) { warn("%s: 没有 apex_manifest.pb", file); return -1; }
    uint8_t *pb = zip_read(a->fd, &m);
    if (!pb || manifest_parse(pb, m.usize, a->name, sizeof a->name, &a->version) < 0) {
        warn("%s: apex_manifest.pb 解析失败", file); free(pb); return -1;
    }
    free(pb);
    if (zip_find(a->fd, "original_apex", &orig) == 0) {
        a->compressed = 1;
        if (!extract) return 0;
        mkdir_p(work);
        snprintf(a->path, sizeof a->path, "%s/%s@%llu.apex", work, a->name, (unsigned long long)a->version);
        struct stat st;
        if (stat(a->path, &st) < 0 || (uint64_t)st.st_size != orig.usize) {
            if (zip_extract(a->fd, &orig, a->path) < 0) { warn("%s: 解压 original_apex 失败", file); return -1; }
        }
        close(a->fd);
        a->fd = open(a->path, O_RDONLY | O_CLOEXEC);
        if (a->fd < 0) return -1;
    }
    if (zip_find(a->fd, "apex_payload.img", &a->payload) < 0 || a->payload.method != 0) {
        warn("%s: apex_payload.img 不存在或不是存储方式", a->path); return -1;
    }
    a->fstype = fs_type(a->fd, a->payload.data_off);
    if (!a->fstype) { warn("%s: 认不出 payload 的文件系统", a->path); return -1; }
    return 0;
}

static int is_mountpoint(const char *dir) {
    struct stat a, b;
    char parent[4100];
    snprintf(parent, sizeof parent, "%s/..", dir);
    return stat(dir, &a) == 0 && stat(parent, &b) == 0 && a.st_dev != b.st_dev;
}

static int apex_mount(const char *file, const char *root, const char *work) {
    struct apex a;
    if (apex_open(file, work, &a, 1) < 0) return -1;
    char target[4096], dev[64];
    snprintf(target, sizeof target, "%s/%s", root, a.name);
    mkdir_p(target);
    if (is_mountpoint(target)) { printf("SKIP %s (已挂载)\n", a.name); close(a.fd); return 0; }
    int lfd = loop_setup(a.fd, a.payload.data_off, a.payload.usize, dev, sizeof dev);
    if (lfd < 0) { warn("%s: 建回环设备失败: %s", a.name, strerror(errno)); close(a.fd); return -1; }
    int rc = mount(dev, target, a.fstype, MS_RDONLY | MS_NODEV | MS_NOSUID, NULL);
    int e = errno;
    close(lfd);   // AUTOCLEAR：卸载时回环设备自动释放
    close(a.fd);
    if (rc < 0) { warn("%s: mount %s (%s) 失败: %s", a.name, dev, a.fstype, strerror(e)); return -1; }
    printf("MOUNT %s version=%llu fs=%s%s -> %s\n", a.name, (unsigned long long)a.version, a.fstype,
           a.compressed ? " (capex)" : "", target);
    return 0;
}

static int has_suffix(const char *s, const char *suf) {
    size_t n = strlen(s), m = strlen(suf);
    return n >= m && strcmp(s + n - m, suf) == 0;
}

static int in_list(const char *list, const char *name) {
    if (!list) return 1;
    size_t n = strlen(name);
    for (const char *p = list; *p;) {
        const char *q = strchrnul(p, ',');
        if ((size_t)(q - p) == n && memcmp(p, name, n) == 0) return 1;
        p = *q ? q + 1 : q;
    }
    return 0;
}

int main(int argc, char **argv) {
    const char *work = "/run/psl/apex", *only = NULL;
    if (argc >= 3 && strcmp(argv[1], "info") == 0) {
        struct apex a;
        if (apex_open(argv[2], work, &a, 0) < 0) return 1;
        printf("name=%s version=%llu compressed=%d", a.name, (unsigned long long)a.version, a.compressed);
        if (!a.compressed)
            printf(" fs=%s payload_offset=%llu payload_size=%llu", a.fstype,
                   (unsigned long long)a.payload.data_off, (unsigned long long)a.payload.usize);
        putchar('\n');
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "mount") == 0) {
        if (argc >= 6 && strcmp(argv[4], "--work") == 0) work = argv[5];
        return apex_mount(argv[2], argv[3], work) < 0;
    }
    if (argc >= 4 && strcmp(argv[1], "mount-all") == 0) {
        const char *root = argv[2];
        int i = 3, fails = 0;
        for (; i + 1 < argc && argv[i][0] == '-'; i += 2) {
            if (strcmp(argv[i], "--work") == 0) work = argv[i + 1];
            else if (strcmp(argv[i], "--only") == 0) only = argv[i + 1];
            else die("未知选项 %s", argv[i]);
        }
        for (; i < argc; i++) {
            struct dirent **ents;
            int n = scandir(argv[i], &ents, NULL, alphasort);
            if (n < 0) { warn("%s: %s", argv[i], strerror(errno)); continue; }
            for (int k = 0; k < n; k++) {
                const char *fn = ents[k]->d_name;
                if (!has_suffix(fn, ".apex") && !has_suffix(fn, ".capex")) continue;
                char path[4096];
                snprintf(path, sizeof path, "%s/%s", argv[i], fn);
                if (only) {
                    struct apex a;
                    if (apex_open(path, work, &a, 0) < 0) { fails++; continue; }
                    close(a.fd);
                    if (!in_list(only, a.name)) continue;
                }
                if (apex_mount(path, root, work) < 0) fails++;
            }
        }
        return fails ? 1 : 0;
    }
    fprintf(stderr, "用法: psl-apex info <apex> | mount <apex> <根> [--work 目录] | "
                    "mount-all <根> [--work 目录] [--only 名字,…] <目录>…\n");
    return 64;
}
