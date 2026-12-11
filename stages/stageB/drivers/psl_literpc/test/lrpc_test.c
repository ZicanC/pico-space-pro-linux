// SPDX-License-Identifier: GPL-2.0
/*
 * lrpc_test - static userspace test of psl_literpc (B4) in a QEMU guest,
 * against the TEST ONLY loopback rpmsg backend psl_lrpc_fakebus.
 *
 * Expected values come from docs/p0-dep-literpc-litequeue.md part I and
 * "(C) LiteRPC", docs/driver-plan.md 6.3. The address-pool expectations are
 * computed by an independent reference model of the allocation rule (section
 * 2: round robin; after the first wrap the lowest free address that is not
 * among the 100 most recently released, else round robin).
 *
 * Loopback (fake bus only, not real rpmsg): a message to an address that has
 * a local endpoint is delivered to it; this lets user endpoints talk to each
 * other and to the AP name service at address 0. Messages for other
 * addresses land in debugfs psl_lrpc_fakebus/remote ("Vivian side").
 *
 * Output: TAP lines, then "LRPC-TEST: PASS|FAIL <ok>/<total>". Exit 0 = PASS.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CREATE_EPT	0x4088b501u
#define DESTROY_EPT	0xb502u
#define MAINLINE_CREATE	0x4028b501u	/* mainline RPMSG_CREATE_EPT_IOCTL (32-byte name) */
#define ADDR_ANY	0xffffffffu
#define SYS_CLASS	"/sys/class/literpc"
#define CTRLDEV		"literpc_ctrl0"
#define FB_DIR		"/sys/kernel/debug/psl_lrpc_fakebus"
#define STALL_FILE	"/sys/kernel/debug/psl_literpc/force_stall"
#define NODE_DIR	"/lrpcdev"
#define POOL_BASE	0x400
#define POOL_NUM	1024
#define REL_MAX		100
#define NPOOL		1030		/* endpoint devices of the pool test */

struct ept_info {
	char name[128];
	uint32_t src;
	uint32_t dst;
};

static int ntest, nfail;

static void ok(int cond, const char *fmt, ...)
{
	va_list ap;

	ntest++;
	if (!cond)
		nfail++;
	printf("%s %d - ", cond ? "ok" : "not ok", ntest);
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	printf("\n");
	fflush(stdout);
}

static void diag(const char *fmt, ...)
{
	va_list ap;

	printf("# ");
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	printf("\n");
	fflush(stdout);
}

/* call returning -1/errno expected to fail with err */
#define CHECK_ERR(expr, err, ...) do {						\
	errno = 0;								\
	long _r = (long)(expr);							\
	int _e = errno;								\
	char _d[200];								\
	snprintf(_d, sizeof(_d), __VA_ARGS__);					\
	ok(_r == -1 && _e == (err), "%s: ret %ld errno %d (%s), want %d (%s)",	\
	   _d, _r, _e, strerror(_e), (err), strerror(err));			\
} while (0)

#define CHECK_RET(expr, want, ...) do {						\
	errno = 0;								\
	long _r = (long)(expr);							\
	int _e = errno;								\
	char _d[200];								\
	snprintf(_d, sizeof(_d), __VA_ARGS__);					\
	ok(_r == (long)(want), "%s: ret %ld (errno %d %s), want %ld", _d, _r,	\
	   _e, _r < 0 ? strerror(_e) : "", (long)(want));			\
} while (0)

static void msleep(int ms)
{
	struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };

	while (nanosleep(&ts, &ts) && errno == EINTR)
		;
}

static double now(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void put32(uint8_t *p, uint32_t v)
{
	p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24;
}

static uint32_t get32(const uint8_t *p)
{
	return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
}

/* ----------------------------------------------------------------- sysfs */

static int read_file(const char *path, char *buf, size_t len)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t n;
	int err;

	if (fd < 0)
		return -errno;
	n = read(fd, buf, len - 1);
	err = errno;
	close(fd);
	if (n < 0)
		return -err;
	buf[n] = '\0';
	while (n > 0 && buf[n - 1] == '\n')
		buf[--n] = '\0';
	return n;
}

static int write_file(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	ssize_t n;
	int err;

	if (fd < 0)
		return -errno;
	n = write(fd, s, strlen(s));
	err = errno;
	close(fd);
	return n < 0 ? -err : 0;
}

static int exists(const char *path)
{
	struct stat st;

	return stat(path, &st) == 0;
}

static const char *attr(const char *dev, const char *name)
{
	static char buf[8][512];
	static int k;
	char path[256];

	k = (k + 1) % 8;
	snprintf(path, sizeof(path), SYS_CLASS "/%s/%s", dev, name);
	if (read_file(path, buf[k], sizeof(buf[k])) < 0)
		snprintf(buf[k], sizeof(buf[k]), "<%s>", strerror(errno));
	return buf[k];
}

static const char *eattr(int id, const char *name)
{
	char dev[32];

	snprintf(dev, sizeof(dev), "literpc%d", id);
	return attr(dev, name);
}

static unsigned long eaddr(int id)
{
	return strtoul(eattr(id, "addr"), NULL, 10);
}

static long ctrl_count(const char *name)
{
	return strtol(attr(CTRLDEV, name), NULL, 10);
}

static int wait_path(const char *path, int present, int ms)
{
	for (int i = 0; i < ms / 10; i++) {
		if (exists(path) == present)
			return 1;
		msleep(10);
	}
	return exists(path) == present;
}

/* literpc<id> below the control directory, as the libraries enumerate them */
static int list_epts(int *ids, int max)
{
	DIR *d = opendir(SYS_CLASS "/" CTRLDEV);
	struct dirent *e;
	int n = 0, id;

	if (!d)
		return 0;
	while ((e = readdir(d))) {
		if (strncmp(e->d_name, "literpc", 7) || !strncmp(e->d_name, "literpc_ctrl", 12))
			continue;
		if (sscanf(e->d_name, "literpc%d", &id) == 1 && n < max)
			ids[n++] = id;
	}
	closedir(d);
	return n;
}

static int class_entries(void)
{
	DIR *d = opendir(SYS_CLASS);
	struct dirent *e;
	int n = 0;

	if (!d)
		return -1;
	while ((e = readdir(d)))
		if (e->d_name[0] != '.')
			n++;
	closedir(d);
	return n;
}

/* ------------------------------------------------------------ dev nodes */

static int open_dev(const char *dev, int flags)
{
	char path[256], val[64];
	unsigned int maj, min;

	snprintf(path, sizeof(path), SYS_CLASS "/%s/dev", dev);
	if (read_file(path, val, sizeof(val)) < 0 || sscanf(val, "%u:%u", &maj, &min) != 2) {
		errno = ENOENT;
		return -1;
	}
	snprintf(path, sizeof(path), NODE_DIR "/%s", dev);
	unlink(path);
	if (mknod(path, S_IFCHR | 0600, makedev(maj, min)))
		return -1;
	return open(path, flags | O_CLOEXEC);
}

static int open_ept(int id, int flags)
{
	char dev[32];

	snprintf(dev, sizeof(dev), "literpc%d", id);
	return open_dev(dev, flags);
}

static int create_ept_raw(int cfd, const char *name, size_t nlen, uint32_t src, uint32_t dst)
{
	struct ept_info info;

	memset(&info, 0, sizeof(info));
	memcpy(info.name, name, nlen > 128 ? 128 : nlen);
	info.src = src;
	info.dst = dst;
	return ioctl(cfd, CREATE_EPT, &info);
}

static int last_create_ret;

/* CREATE and return the number of the new literpc<M> (-1 on failure) */
static int create_ept(int cfd, const char *name, uint32_t src, uint32_t dst)
{
	static int before[4096], after[4096];
	int nb, na, i, j, found;

	nb = list_epts(before, 4096);
	last_create_ret = create_ept_raw(cfd, name, strlen(name), src, dst);
	if (last_create_ret)
		return -1;
	na = list_epts(after, 4096);
	for (i = 0; i < na; i++) {
		found = 0;
		for (j = 0; j < nb; j++)
			if (after[i] == before[j])
				found = 1;
		if (!found)
			return after[i];
	}
	return -1;
}

/* ------------------------------------------------------------- messages */

static ssize_t send_msg(int fd, uint32_t dst, uint8_t seq, const void *data, size_t dlen)
{
	uint8_t buf[4096];

	memset(buf, 0, 16);
	put32(buf, 0xdeadbeef);		/* source field: ignored by the driver */
	put32(buf + 4, dst);
	buf[8] = seq;
	memcpy(buf + 16, data, dlen);
	return write(fd, buf, 16 + dlen);
}

static ssize_t recv_msg(int fd, uint8_t *buf, size_t len, int timeout_ms)
{
	struct pollfd p = { .fd = fd, .events = POLLIN };
	int r = poll(&p, 1, timeout_ms);

	if (r == 0) {
		errno = ETIMEDOUT;
		return -1;
	}
	if (r < 0)
		return -1;
	return read(fd, buf, len);
}

/* name query from a user endpoint to the AP name service (address 0, loopback) */
static uint32_t ns_query(int fd, uint32_t myaddr, const void *name, size_t nlen,
			 uint8_t seq, int *err)
{
	uint8_t buf[2048];
	ssize_t n;

	*err = 0;
	n = send_msg(fd, 0, seq, name, nlen);
	if (n != (ssize_t)(16 + nlen)) {
		*err = errno ? errno : EIO;
		return 0;
	}
	n = recv_msg(fd, buf, sizeof(buf), 2000);
	if (n != 20) {
		*err = n < 0 ? errno : EPROTO;
		diag("ns reply length %zd", n);
		return 0;
	}
	if (get32(buf) != 0 || get32(buf + 4) != myaddr || buf[8] != seq) {
		diag("ns reply header src %u dst %u seq 0x%x", get32(buf), get32(buf + 4), buf[8]);
		*err = EPROTO;
		return 0;
	}
	for (int i = 9; i < 16; i++)
		if (buf[i]) {
			*err = EPROTO;
			return 0;
		}
	return get32(buf + 16);
}

static int drain(int fd)
{
	uint8_t buf[2048];
	int n = 0;

	while (recv_msg(fd, buf, sizeof(buf), 200) > 0)
		n++;
	return n;
}

/* ------------------------------------------------------- fake bus remote */

struct remote_msg {
	unsigned int src, dst, len;
	char hex[160];
};

static int remote_read(struct remote_msg *m, int max)
{
	FILE *f = fopen(FB_DIR "/remote", "r");
	int n = 0;

	if (!f)
		return -1;
	while (n < max && fscanf(f, "%x %x %u %159s", &m[n].src, &m[n].dst, &m[n].len, m[n].hex) == 4)
		n++;
	fclose(f);
	return n;
}

static int remote_wait(struct remote_msg *m, int max, int want, int ms)
{
	int n = 0;

	for (int i = 0; i <= ms / 20; i++) {
		n = remote_read(m, max);
		if (n >= want)
			return n;
		msleep(20);
	}
	return n;
}

static void remote_clear(void)
{
	write_file(FB_DIR "/remote", "x");
}

static void inject(uint32_t src, uint32_t dst, const uint8_t *data, size_t len)
{
	static char buf[4096];
	int n = snprintf(buf, sizeof(buf), "%x %x ", src, dst);

	if (!len)
		snprintf(buf + n, sizeof(buf) - n, "-");
	for (size_t i = 0; i < len; i++)
		n += snprintf(buf + n, sizeof(buf) - n, "%02x", data[i]);
	if (write_file(FB_DIR "/inject", buf))
		diag("inject failed: %s", strerror(errno));
}

/* remote-side name query: returns the reply hex ("" if none within ms) */
static const char *remote_query(uint8_t seq, const uint8_t *name, size_t nlen, int ms)
{
	static struct remote_msg m[4];
	uint8_t frame[1100];

	memset(frame, 0, 8);
	frame[0] = seq;
	memcpy(frame + 8, name, nlen);
	remote_clear();
	inject(0x411, 0, frame, 8 + nlen);
	if (remote_wait(m, 4, 1, ms) < 1)
		return "";
	if (m[0].src != 0 || m[0].dst != 0x411 || m[0].len != 12)
		diag("remote reply src %x dst %x len %u", m[0].src, m[0].dst, m[0].len);
	return m[0].hex;
}

static const char *reply_hex(uint8_t seq, uint32_t addr)
{
	static char buf[32];

	snprintf(buf, sizeof(buf), "%02x00000000000000%02x%02x%02x%02x", seq,
		 addr & 0xff, (addr >> 8) & 0xff, (addr >> 16) & 0xff, addr >> 24);
	return buf;
}

/* --------------------------------------------- address pool reference model */

struct model {
	uint8_t used[POOL_NUM];
	unsigned int next;
	int wrapped;
	unsigned int nr_used;
	uint16_t rel[REL_MAX];		/* rel[0] = oldest */
	unsigned int rel_n;
};

static struct model M;

static void m_reset(struct model *m)
{
	memset(m, 0, sizeof(*m));
}

static int m_rel_find(struct model *m, unsigned int idx)
{
	for (unsigned int i = 0; i < m->rel_n; i++)
		if (m->rel[i] == idx)
			return i;
	return -1;
}

static int m_alloc(struct model *m)
{
	int idx = -1;
	unsigned int i, n;

	if (m->wrapped)
		for (i = 0; i < POOL_NUM; i++)
			if (!m->used[i] && m_rel_find(m, i) < 0) {
				idx = i;
				break;
			}
	if (idx < 0) {
		for (n = 0; n < POOL_NUM; n++) {
			i = (m->next + n) % POOL_NUM;
			if (!m->used[i]) {
				idx = i;
				break;
			}
		}
		if (idx >= 0) {
			if (m->next + n >= POOL_NUM)
				m->wrapped = 1;
			m->next = (idx + 1) % POOL_NUM;
			if (!m->next)
				m->wrapped = 1;
		}
	}
	if (idx < 0)
		return -1;
	m->used[idx] = 1;
	m->nr_used++;
	int pos = m_rel_find(m, idx);
	if (pos >= 0) {
		memmove(&m->rel[pos], &m->rel[pos + 1], (m->rel_n - pos - 1) * sizeof(m->rel[0]));
		m->rel_n--;
	}
	return POOL_BASE + idx;
}

static void m_release(struct model *m, unsigned int addr)
{
	unsigned int idx = addr - POOL_BASE;

	if (addr < POOL_BASE || idx >= POOL_NUM || !m->used[idx])
		return;
	m->used[idx] = 0;
	m->nr_used--;
	if (m->rel_n == REL_MAX) {
		memmove(&m->rel[0], &m->rel[1], (REL_MAX - 1) * sizeof(m->rel[0]));
		m->rel_n--;
	}
	m->rel[m->rel_n++] = idx;
}

/* open a pool endpoint and compare its address with the model */
static int open_pool(int id, int *fd_out, const char *what)
{
	struct model save = M;
	int want = m_alloc(&M);
	int fd = open_ept(id, O_RDWR);
	unsigned long a;

	if (fd < 0) {
		int e = errno;

		M = save;
		ok(0, "%s: open literpc%d: %s (model addr %d)", what, id, strerror(e), want);
		return -1;
	}
	a = eaddr(id);
	ok((long)a == want, "%s: literpc%d addr %lu, model %d", what, id, a, want);
	*fd_out = fd;
	return (int)a;
}

static void close_pool(int id, int fd)
{
	unsigned long a = eaddr(id);

	close(fd);
	m_release(&M, a);
}

/* ---------------------------------------------------------------- tests */

static int cfd = -1;
static int id_srv, id_dup, id_cli, id_long;
static int fd_srv = -1, fd_cli = -1;
static unsigned int a_srv, a_cli;

static void on_alarm(int sig)
{
	(void)sig;
}

static void arm_alarm(int sec)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_alarm;	/* no SA_RESTART: -ERESTARTSYS -> EINTR */
	sigaction(SIGALRM, &sa, NULL);
	alarm(sec);
}

static void t_basic(void)
{
	ok(!strcmp(attr(CTRLDEV, "device/name"), "rpmsg_chrdev:A55"),
	   "literpc_ctrl0/device/name = '%s' (rpmsg core attribute)", attr(CTRLDEV, "device/name"));
	ok(exists(SYS_CLASS "/" CTRLDEV "/literpc0/ept_name") && exists(SYS_CLASS "/literpc0/addr"),
	   "literpc0 below literpc_ctrl0 and in the class directory");
	ok(!strcmp(attr("literpc0", "ept_name"), "svr-FIXED_ADDR_0"), "literpc0 ept_name = '%s'",
	   attr("literpc0", "ept_name"));
	ok(!strcmp(attr("literpc0", "name"), "svr-FIXED_ADDR_0"), "literpc0 name");
	ok(!strcmp(attr("literpc0", "addr"), "0"), "literpc0 addr = '%s' (name service at 0)",
	   attr("literpc0", "addr"));
	ok(!strcmp(attr("literpc0", "src"), "0") && !strcmp(attr("literpc0", "dst"), "-1"),
	   "literpc0 src '%s' dst '%s'", attr("literpc0", "src"), attr("literpc0", "dst"));
	ok(!strcmp(attr("literpc0", "kernel_ept"), "1"), "literpc0 kernel_ept = 1");
	ok(ctrl_count("addr_used_count") == 0 && ctrl_count("addr_released_list_count") == 0,
	   "ctrl addr_used_count %s addr_released_list_count %s", attr(CTRLDEV, "addr_used_count"),
	   attr(CTRLDEV, "addr_released_list_count"));
	ok(class_entries() == 2, "class directory has literpc_ctrl0 + literpc0 (%d entries)",
	   class_entries());
	CHECK_ERR(open_ept(0, O_RDWR), EBUSY, "open literpc0 (kernel name service)");
}

static void t_ctrl_ioctl(void)
{
	struct ept_info info;

	memset(&info, 0, sizeof(info));
	cfd = open_dev(CTRLDEV, O_RDWR);
	ok(cfd >= 0, "open /dev/literpc_ctrl0: %s", cfd >= 0 ? "ok" : strerror(errno));
	CHECK_ERR(ioctl(cfd, 0x1234, &info), EINVAL, "ctrl unknown ioctl");
	CHECK_ERR(ioctl(cfd, MAINLINE_CREATE, &info), EINVAL, "ctrl mainline RPMSG_CREATE_EPT_IOCTL");
	CHECK_ERR(ioctl(cfd, DESTROY_EPT, 0), EINVAL, "ctrl DESTROY");
	CHECK_ERR(ioctl(cfd, 0x1234, NULL), EINVAL, "ctrl unknown ioctl, NULL arg (command first)");
	CHECK_ERR(ioctl(cfd, CREATE_EPT, NULL), EFAULT, "ctrl CREATE with NULL arg");
	CHECK_ERR(ioctl(cfd, CREATE_EPT, (void *)8), EFAULT, "ctrl CREATE with bad pointer");
}

static void t_create(void)
{
	char longname[129];

	id_srv = create_ept(cfd, "svr-echo", ADDR_ANY, ADDR_ANY);
	ok(id_srv == 1 && last_create_ret == 0, "CREATE svr-echo -> 0, literpc%d", id_srv);
	ok(!strcmp(eattr(id_srv, "addr"), "4294967295"), "closed endpoint addr = '%s'",
	   eattr(id_srv, "addr"));
	ok(!strcmp(eattr(id_srv, "src"), "-1") && !strcmp(eattr(id_srv, "dst"), "-1") &&
	   !strcmp(eattr(id_srv, "kernel_ept"), "0") && !strcmp(eattr(id_srv, "ept_name"), "svr-echo"),
	   "attrs src '%s' dst '%s' kernel_ept '%s' ept_name '%s'", eattr(id_srv, "src"),
	   eattr(id_srv, "dst"), eattr(id_srv, "kernel_ept"), eattr(id_srv, "ept_name"));
	ok(exists(SYS_CLASS "/" CTRLDEV "/literpc1/ept_name"), "literpc1 below the control device");

	id_dup = create_ept(cfd, "svr-echo", ADDR_ANY, 0x1234);
	ok(id_dup == 2 && last_create_ret == 0, "CREATE duplicate name -> 0, literpc%d (no check)", id_dup);
	ok(!strcmp(eattr(id_dup, "dst"), "4660"), "dst stored: '%s'", eattr(id_dup, "dst"));

	for (int i = 0; i < 128; i++)
		longname[i] = 'a' + i % 26;
	longname[128] = '\0';
	id_long = create_ept(cfd, longname, ADDR_ANY, ADDR_ANY);	/* 128 bytes, no NUL */
	ok(id_long == 3, "CREATE 128-byte name without NUL -> literpc%d", id_long);
	ok(!strcmp(eattr(id_long, "ept_name"), longname), "ept_name keeps all 128 bytes (%zu)",
	   strlen(eattr(id_long, "ept_name")));
	ok(strlen(eattr(id_long, "name")) == 31 && !strncmp(eattr(id_long, "name"), longname, 31),
	   "name = first 31 bytes (%zu)", strlen(eattr(id_long, "name")));

	a_srv = open_pool(id_srv, &fd_srv, "open svr-echo");
	ok(!strcmp(eattr(id_srv, "src"), "1024"), "src rewritten with the pool address: '%s'",
	   eattr(id_srv, "src"));
	CHECK_ERR(open_ept(id_srv, O_RDWR), EBUSY, "second open of literpc%d", id_srv);
	ok(ctrl_count("addr_used_count") == 1, "addr_used_count = %ld", ctrl_count("addr_used_count"));

	id_cli = create_ept(cfd, "client", ADDR_ANY, ADDR_ANY);
	a_cli = open_pool(id_cli, &fd_cli, "open client (round robin)");
}

static void t_ns_user(void)
{
	char n27[29], n28[30];
	uint8_t junk[40], big[1000];
	int err, id27, fd27, fd_dup;
	uint32_t r;

	r = ns_query(fd_cli, a_cli, "echo", 5, 0x5a, &err);
	ok(!err && r == a_srv, "name query 'echo' -> 0x%x (want 0x%x) err %d", r, a_srv, err);
	ok(!strcmp(eattr(id_srv, "connected_cnt"), "1"), "connected_cnt = %s", eattr(id_srv, "connected_cnt"));
	r = ns_query(fd_cli, a_cli, "nosuch", 7, 0x5b, &err);
	ok(!err && r == 0xffffffff, "name query 'nosuch' -> 0x%x", r);

	/* first endpoint device with the name decides (creation order) */
	close_pool(id_srv, fd_srv);
	fd_srv = -1;
	ok(!strcmp(eattr(id_srv, "addr"), "4294967295") && !strcmp(eattr(id_srv, "src"), "1024"),
	   "after close: addr '%s', src kept '%s'", eattr(id_srv, "addr"), eattr(id_srv, "src"));
	open_pool(id_dup, &fd_dup, "open duplicate svr-echo");
	r = ns_query(fd_cli, a_cli, "echo", 5, 0x5c, &err);
	ok(!err && r == 0xffffffff, "first svr-echo closed, second open -> 0x%x (first match decides)", r);
	close_pool(id_dup, fd_dup);
	a_srv = open_pool(id_srv, &fd_srv, "reopen svr-echo");
	r = ns_query(fd_cli, a_cli, "echo", 5, 0x5d, &err);
	ok(!err && r == a_srv, "reopened -> 0x%x (want 0x%x)", r, a_srv);

	/* name length rules: NUL within the first 28 data bytes */
	memset(n27, 'n', 27);
	n27[27] = '\0';
	{
		char full[40];

		snprintf(full, sizeof(full), "svr-%s", n27);
		id27 = create_ept(cfd, full, ADDR_ANY, ADDR_ANY);
	}
	unsigned int a27 = open_pool(id27, &fd27, "open svr-<27 chars>");
	r = ns_query(fd_cli, a_cli, n27, 28, 0x60, &err);
	ok(!err && r == a27, "27-char name + NUL (28 bytes) -> 0x%x (want 0x%x)", r, a27);
	r = ns_query(fd_cli, a_cli, n27, 27, 0x61, &err);
	ok(!err && r == 0xffffffff, "27 bytes without NUL -> 0x%x", r);
	memset(n28, 'n', 28);
	r = ns_query(fd_cli, a_cli, n28, 28, 0x62, &err);
	ok(!err && r == 0xffffffff, "28 bytes without NUL -> 0x%x (no fortify trap)", r);
	n28[28] = '\0';
	r = ns_query(fd_cli, a_cli, n28, 29, 0x63, &err);
	ok(!err && r == 0xffffffff, "NUL at byte 29 -> 0x%x", r);
	memset(junk, 0xff, sizeof(junk));
	memcpy(junk, "echo", 5);
	r = ns_query(fd_cli, a_cli, junk, sizeof(junk), 0x64, &err);
	ok(!err && r == a_srv, "'echo\\0' + trailing bytes -> 0x%x", r);
	r = ns_query(fd_cli, a_cli, "", 1, 0x65, &err);
	ok(!err && r == 0xffffffff, "empty name -> 0x%x", r);
	memset(big, 'B', sizeof(big));
	r = ns_query(fd_cli, a_cli, big, sizeof(big), 0x66, &err);
	ok(!err && r == 0xffffffff, "1000 bytes without NUL -> 0x%x", r);
	r = ns_query(fd_cli, a_cli, "FIXED_ADDR_0", 13, 0x67, &err);
	ok(!err && r == 0, "'FIXED_ADDR_0' resolves the name service itself -> 0x%x", r);
	close_pool(id27, fd27);
}

static void t_ns_remote(void)
{
	uint8_t name[1100];
	struct remote_msg m[80];
	const char *h;
	int n;

	h = remote_query(0x5b, (const uint8_t *)"echo", 5, 2000);
	ok(!strcmp(h, reply_hex(0x5b, a_srv)), "remote query 'echo': reply %s (want %s)", h,
	   reply_hex(0x5b, a_srv));

	remote_clear();
	inject(0x411, 0, (const uint8_t *)"\x01\x02\x03\x04\x05", 5);
	inject(0x411, 0, NULL, 0);
	msleep(300);
	ok(remote_read(m, 4) == 0, "frames shorter than 8 bytes (5, 0): no reply");

	h = remote_query(0x77, NULL, 0, 2000);
	ok(!strcmp(h, reply_hex(0x77, 0xffffffff)), "8-byte frame, no name: %s", h);
	memset(name, 'A', sizeof(name));
	h = remote_query(0x78, name, 28, 2000);
	ok(!strcmp(h, reply_hex(0x78, 0xffffffff)), "28 bytes without NUL: %s (no panic)", h);
	h = remote_query(0x79, name, 27, 2000);
	ok(!strcmp(h, reply_hex(0x79, 0xffffffff)), "27 bytes without NUL: %s", h);
	h = remote_query(0x7a, name, 1000, 2000);
	ok(!strcmp(h, reply_hex(0x7a, 0xffffffff)), "1000 bytes without NUL: %s", h);
	h = remote_query(0x7b, (const uint8_t *)"client\0garbage", 14, 2000);
	ok(!strcmp(h, reply_hex(0x7b, 0xffffffff)), "'client' (no svr- endpoint): %s", h);

	{
		char tx0[64], cb0[64];
		uint8_t f[13] = { 0x7c, 0, 0, 0, 0, 0, 0, 0, 'e', 'c', 'h', 'o', 0 };

		snprintf(tx0, sizeof(tx0), "%s", attr("literpc0", "tx_cnt"));
		snprintf(cb0, sizeof(cb0), "%s", attr("literpc0", "cb_cnt"));
		inject(0, 0, f, sizeof(f));
		msleep(300);
		ok(strcmp(cb0, attr("literpc0", "cb_cnt")) && !strcmp(tx0, attr("literpc0", "tx_cnt")),
		   "query from address 0 received (%s -> %s) but not answered (%s -> %s)", cb0,
		   attr("literpc0", "cb_cnt"), tx0, attr("literpc0", "tx_cnt"));
	}

	/* burst: the driver queues at most 32 queries; it must not crash */
	remote_clear();
	for (int i = 0; i < 64; i++) {
		uint8_t f[13] = { (uint8_t)i, 0, 0, 0, 0, 0, 0, 0, 'e', 'c', 'h', 'o', 0 };

		inject(0x412, 0, f, sizeof(f));
	}
	n = remote_wait(m, 80, 64, 2000);
	int good = 0;
	for (int i = 0; i < n; i++)
		if (m[i].dst == 0x412 && !strcmp(m[i].hex + 2, reply_hex(0, a_srv) + 2))
			good++;
	ok(n >= 1 && n <= 64 && good == n, "64-query burst: %d replies, %d well-formed", n, good);
}

static void t_data(void)
{
	uint8_t buf[2048];
	ssize_t n;

	CHECK_RET(send_msg(fd_cli, a_srv, 0x11, "hello", 5), 21, "client -> server write");
	n = recv_msg(fd_srv, buf, sizeof(buf), 2000);
	ok(n == 21 && get32(buf) == a_cli && get32(buf + 4) == a_srv && buf[8] == 0x11 &&
	   !memcmp(buf + 16, "hello", 5),
	   "server read %zd bytes: src %u dst %u seq 0x%x", n, get32(buf), get32(buf + 4), buf[8]);
	CHECK_RET(send_msg(fd_srv, a_cli, 0x11, "world!", 6), 22, "server -> client reply");
	n = recv_msg(fd_cli, buf, sizeof(buf), 2000);
	ok(n == 22 && get32(buf) == a_srv && get32(buf + 4) == a_cli && !memcmp(buf + 16, "world!", 6),
	   "client read %zd bytes: src %u dst %u", n, get32(buf), get32(buf + 4));
	ok(!strncmp(eattr(id_cli, "tx_cnt"), "succ:", 5) && !strncmp(eattr(id_srv, "cb_cnt"), "cb_cnt:", 7),
	   "statistics: tx_cnt '%s' cb_cnt '%s'", eattr(id_cli, "tx_cnt"), eattr(id_srv, "cb_cnt"));
}

static void t_lengths(void)
{
	uint8_t buf[4096], rb[2048];
	ssize_t n;
	int good;

	memset(buf, 0, sizeof(buf));
	put32(buf + 4, a_srv);
	CHECK_ERR(write(fd_cli, buf, 0), EINVAL, "write 0 bytes");
	CHECK_ERR(write(fd_cli, buf, 16), EINVAL, "write 16 bytes (empty payload)");
	CHECK_ERR(write(fd_cli, buf, 1017), EINVAL, "write 1017 bytes");
	CHECK_ERR(write(fd_cli, buf, 4096), EINVAL, "write 4096 bytes");
	CHECK_RET(write(fd_cli, buf, 17), 17, "write 17 bytes");
	n = recv_msg(fd_srv, rb, sizeof(rb), 2000);
	ok(n == 17, "server read 17 -> %zd", n);
	for (int i = 8; i < 1016; i++)
		buf[i] = (uint8_t)(i * 7);
	CHECK_RET(write(fd_cli, buf, 1016), 1016, "write 1016 bytes (1008-byte payload)");
	n = recv_msg(fd_srv, rb, sizeof(rb), 2000);
	good = n == 1016 && !memcmp(rb + 8, buf + 8, 1008);
	ok(good, "server read 1016 bytes, payload intact (%zd)", n);
	put32(buf + 4, 0xffffffff);
	CHECK_ERR(write(fd_cli, buf, 17), EINVAL, "write to dst 0xffffffff (rpmsg layer)");
}

static void t_read(void)
{
	uint8_t buf[2048], pat[92];
	struct pollfd p;
	ssize_t n;
	double t0;
	pid_t pid;
	int st, fl;

	for (int i = 0; i < 92; i++)
		pat[i] = i;
	send_msg(fd_cli, a_srv, 0x21, pat + 8, 84);	/* 100 bytes */
	p = (struct pollfd){ .fd = fd_srv, .events = POLLIN };
	poll(&p, 1, 2000);
	n = read(fd_srv, buf, 20);
	ok(n == 20 && get32(buf) == a_cli && buf[8] == 0x21 && !memcmp(buf + 16, pat + 8, 4),
	   "read with 20-byte buffer -> %zd, prefix intact", n);
	fl = fcntl(fd_srv, F_GETFL);
	fcntl(fd_srv, F_SETFL, fl | O_NONBLOCK);
	CHECK_ERR(read(fd_srv, buf, sizeof(buf)), EAGAIN, "rest of a truncated message is dropped");

	send_msg(fd_cli, a_srv, 0x22, "x", 1);
	poll(&p, 1, 2000);
	CHECK_RET(read(fd_srv, buf, 0), 0, "read with 0-byte buffer");
	CHECK_ERR(read(fd_srv, buf, sizeof(buf)), EAGAIN, "0-byte read consumed the message");

	p = (struct pollfd){ .fd = fd_srv, .events = POLLIN | POLLRDNORM | POLLOUT | POLLPRI };
	n = poll(&p, 1, 0);
	ok(n == 0 && p.revents == 0, "poll on empty queue: %zd revents 0x%x (never POLLOUT)", n, p.revents);
	send_msg(fd_cli, a_srv, 0x23, "y", 1);
	p = (struct pollfd){ .fd = fd_srv, .events = POLLIN | POLLRDNORM | POLLOUT | POLLPRI };
	n = poll(&p, 1, 2000);
	ok(n == 1 && p.revents == (POLLIN | POLLRDNORM), "poll with a message: revents 0x%x", p.revents);
	drain(fd_srv);
	fcntl(fd_srv, F_SETFL, fl);

	pid = fork();
	if (pid == 0) {
		msleep(300);
		_exit(send_msg(fd_cli, a_srv, 0x24, "late", 4) == 20 ? 0 : 1);
	}
	t0 = now();
	n = read(fd_srv, buf, sizeof(buf));
	ok(n == 20 && buf[8] == 0x24 && now() - t0 > 0.2, "blocking read woken by a message after %.2f s",
	   now() - t0);
	waitpid(pid, &st, 0);

	arm_alarm(1);
	CHECK_ERR(read(fd_srv, buf, sizeof(buf)), EINTR, "blocking read interrupted by a signal");
	alarm(0);
}

static void t_queue(void)
{
	uint8_t buf[64];
	int i, inorder = 1, n = 3000;

	for (i = 0; i < n; i++) {
		uint8_t d[8];

		put32(d, i);
		put32(d + 4, ~i);
		if (send_msg(fd_cli, a_srv, (uint8_t)i, d, 8) != 24)
			break;
	}
	ok(i == n, "%d messages written without reading", i);
	for (i = 0; i < 1000 && strtol(eattr(id_srv, "queue_depth"), NULL, 10) < n; i++)
		msleep(10);
	ok(strtol(eattr(id_srv, "queue_depth"), NULL, 10) == n &&
	   strtol(eattr(id_srv, "queue_depth_max"), NULL, 10) >= n,
	   "unbounded queue: queue_depth %s queue_depth_max %s", eattr(id_srv, "queue_depth"),
	   eattr(id_srv, "queue_depth_max"));
	for (i = 0; i < n; i++) {
		if (recv_msg(fd_srv, buf, sizeof(buf), 1000) != 24 || get32(buf + 16) != (uint32_t)i) {
			inorder = 0;
			break;
		}
	}
	ok(inorder && !strcmp(eattr(id_srv, "queue_depth"), "0"), "all %d read in order (stopped at %d)", n, i);
}

static void t_tx_full(void)
{
	int fl = fcntl(fd_cli, F_GETFL);

	write_file(FB_DIR "/tx_full", "1");
	fcntl(fd_cli, F_SETFL, fl | O_NONBLOCK);
	CHECK_ERR(send_msg(fd_cli, a_srv, 0x31, "z", 1), ENOMEM,
		  "O_NONBLOCK write without tx buffer (rpmsg_trysendto value unchanged)");
	fcntl(fd_cli, F_SETFL, fl);
	arm_alarm(1);
	CHECK_ERR(send_msg(fd_cli, a_srv, 0x32, "z", 1), EINTR,
		  "blocking write waiting for a tx buffer, interrupted (-ERESTARTSYS)");
	alarm(0);
	write_file(FB_DIR "/tx_full", "0");
	CHECK_RET(send_msg(fd_cli, a_srv, 0x33, "z", 1), 17, "write after tx buffers are back");
	ok(drain(fd_srv) == 1, "exactly one message arrived");
}

static void t_stall(void)
{
	uint8_t buf[64];
	struct remote_msg m[4];
	int fl;

	ok(write_file(STALL_FILE, "1") == 0, "force_stall = 1");
	CHECK_ERR(send_msg(fd_cli, a_srv, 0x41, "s", 1), EBUSY, "write while stalled");
	CHECK_ERR(write(fd_cli, buf, 5), EBUSY, "5-byte write while stalled (stall checked first)");
	ok(!strcmp(eattr(id_cli, "pcie_stall_cnt"), "2"), "pcie_stall_cnt = %s", eattr(id_cli, "pcie_stall_cnt"));
	fl = fcntl(fd_srv, F_GETFL);
	fcntl(fd_srv, F_SETFL, fl | O_NONBLOCK);
	CHECK_ERR(read(fd_srv, buf, sizeof(buf)), EAGAIN, "read not gated by the stall");
	fcntl(fd_srv, F_SETFL, fl);
	remote_clear();
	{
		uint8_t f[13] = { 0x42, 0, 0, 0, 0, 0, 0, 0, 'e', 'c', 'h', 'o', 0 };

		inject(0x411, 0, f, sizeof(f));
	}
	msleep(300);
	ok(remote_read(m, 4) == 0, "name service sends no reply while stalled");
	ok(write_file(STALL_FILE, "0") == 0, "force_stall = 0");
	CHECK_RET(send_msg(fd_cli, a_srv, 0x43, "s", 1), 17, "write after the stall");
	ok(drain(fd_srv) == 1, "message delivered");
}

static void t_destroy(void)
{
	uint8_t buf[64];
	struct pollfd p;
	int fd, idr;
	char path[128];

	open_pool(id_dup, &fd, "open literpc2 for DESTROY");
	unsigned long a = eaddr(id_dup);
	CHECK_ERR(ioctl(fd, 0x1234, 0), EINVAL, "endpoint unknown ioctl");
	CHECK_ERR(ioctl(fd, CREATE_EPT, 0), EINVAL, "endpoint CREATE ioctl");
	CHECK_RET(ioctl(fd, DESTROY_EPT, 0), 0, "DESTROY on literpc%d", id_dup);
	m_release(&M, a);
	snprintf(path, sizeof(path), SYS_CLASS "/literpc%d", id_dup);
	ok(!exists(path), "sysfs entry gone after DESTROY");
	CHECK_ERR(read(fd, buf, sizeof(buf)), EPIPE, "read after DESTROY");
	CHECK_ERR(send_msg(fd, a_srv, 0x51, "d", 1), EPIPE, "write after DESTROY");
	p = (struct pollfd){ .fd = fd, .events = POLLIN | POLLOUT };
	ok(poll(&p, 1, 0) == 1 && p.revents == POLLERR, "poll after DESTROY: revents 0x%x", p.revents);
	CHECK_RET(ioctl(fd, DESTROY_EPT, 0), 0, "second DESTROY (idempotent)");
	CHECK_RET(close(fd), 0, "close after DESTROY");
	ok(ctrl_count("addr_used_count") == (long)M.nr_used &&
	   ctrl_count("addr_released_list_count") == (long)M.rel_n,
	   "pool counters %ld/%ld, model %u/%u", ctrl_count("addr_used_count"),
	   ctrl_count("addr_released_list_count"), M.nr_used, M.rel_n);
	idr = create_ept(cfd, "reuse", ADDR_ANY, ADDR_ANY);
	ok(idr == id_dup, "the freed number is reused: literpc%d", idr);
}

static void t_reopen_fixed(void)
{
	int idf, idf2, idf0, idp, idv, fdf, fdp, fdv;
	struct model peek;
	int p;
	unsigned long old = eaddr(id_cli);

	close_pool(id_cli, fd_cli);
	ok(!strcmp(eattr(id_cli, "addr"), "4294967295") && strtoul(eattr(id_cli, "src"), NULL, 10) == old,
	   "client closed: addr '%s' src '%s'", eattr(id_cli, "addr"), eattr(id_cli, "src"));
	a_cli = open_pool(id_cli, &fd_cli, "reopen client (new pool address)");

	idf = create_ept(cfd, "fixed", 0x300, ADDR_ANY);
	fdf = open_ept(idf, O_RDWR);
	ok(fdf >= 0 && !strcmp(eattr(idf, "addr"), "768") && !strcmp(eattr(idf, "src"), "768"),
	   "fixed src 0x300: addr '%s'", eattr(idf, "addr"));
	idf2 = create_ept(cfd, "fixed2", 0x300, ADDR_ANY);
	ok(idf2 > 0, "CREATE with a fixed src already in use succeeds (literpc%d)", idf2);
	CHECK_ERR(open_ept(idf2, O_RDWR), EINVAL, "open with a conflicting fixed src");
	idf0 = create_ept(cfd, "fixed0", 0, ADDR_ANY);
	CHECK_ERR(open_ept(idf0, O_RDWR), EINVAL, "open with fixed src 0 (name service owns it)");

	/* a fixed endpoint occupies the next pool address: that open fails, the next works */
	peek = M;
	p = m_alloc(&peek);
	idp = create_ept(cfd, "fixedpool", p, ADDR_ANY);
	fdp = open_ept(idp, O_RDWR);
	ok(fdp >= 0 && (int)eaddr(idp) == p, "fixed src = next pool address 0x%x: open ok", p);
	idv = create_ept(cfd, "victim", ADDR_ANY, ADDR_ANY);
	{
		int want = m_alloc(&M);

		CHECK_ERR(open_ept(idv, O_RDWR), EINVAL, "pool address 0x%x taken on the bus", want);
		m_release(&M, want);
	}
	open_pool(idv, &fdv, "retry gets the following address");
	close_pool(idv, fdv);
	close(fdp);
	close(fdf);
}

static void set_channel(int on)
{
	ok(write_file(FB_DIR "/channel", on ? "1" : "0") == 0, "fake bus channel %d", on);
}

static void t_pool(void)
{
	static int ids[NPOOL], fds[NPOOL];
	char name[32];
	int i, mism = 0, nops = 4000, c2;
	unsigned int lcg = 12345;
	struct rlimit rl = { 8192, 8192 };

	setrlimit(RLIMIT_NOFILE, &rl);
	close(fd_srv);
	close(fd_cli);
	close(cfd);
	fd_srv = fd_cli = cfd = -1;
	set_channel(0);
	ok(wait_path(SYS_CLASS "/" CTRLDEV, 0, 2000) && class_entries() == 0,
	   "channel removed: class directory empty (%d)", class_entries());
	set_channel(1);
	ok(wait_path(SYS_CLASS "/" CTRLDEV, 1, 2000) && !strcmp(attr("literpc0", "ept_name"), "svr-FIXED_ADDR_0"),
	   "new channel: literpc_ctrl0 + literpc0 = name service again");
	m_reset(&M);
	c2 = open_dev(CTRLDEV, O_RDWR);
	/* fresh channel: only literpc0 exists, so CREATE number i gets literpc<i+1> */
	for (i = 0; i < NPOOL; i++) {
		snprintf(name, sizeof(name), "p%d", i);
		ids[i] = i + 1;
		fds[i] = -1;
		if (create_ept_raw(c2, name, strlen(name), ADDR_ANY, ADDR_ANY))
			break;
	}
	ok(i == NPOOL && !strcmp(eattr(1, "ept_name"), "p0") && !strcmp(eattr(515, "ept_name"), "p514") &&
	   !strcmp(eattr(NPOOL, "ept_name"), "p1029"),
	   "%d endpoint devices created, literpc1/515/%d = %s/%s/%s", i, NPOOL, eattr(1, "ept_name"),
	   eattr(515, "ept_name"), eattr(NPOOL, "ept_name"));

	/* first round: strictly increasing 0x400..0x7ff */
	for (i = 0; i < POOL_NUM; i++) {
		int fd = open_ept(ids[i], O_RDWR);
		int want = m_alloc(&M);

		if (fd < 0 || (int)eaddr(ids[i]) != want || want != POOL_BASE + i) {
			mism++;
			if (mism < 5)
				diag("p%d: fd %d addr %lu want %d", i, fd, eaddr(ids[i]), want);
		}
		fds[i] = fd;
	}
	ok(mism == 0, "first round: 1024 opens get 0x400..0x7ff in order (%d mismatches)", mism);
	CHECK_ERR(open_ept(ids[POOL_NUM], O_RDWR), ENOMEM, "1025th open: pool exhausted");
	ok(ctrl_count("addr_used_count") == 1024, "addr_used_count = %ld", ctrl_count("addr_used_count"));

	/* release 0x400..0x464 (101): the list keeps the last 100, 0x400 dropped */
	for (i = 0; i <= 100; i++) {
		close_pool(ids[i], fds[i]);
		fds[i] = -1;
	}
	ok(ctrl_count("addr_released_list_count") == 100 && M.rel_n == 100,
	   "released list holds 100 (%ld)", ctrl_count("addr_released_list_count"));
	open_pool(ids[POOL_NUM], &fds[POOL_NUM], "after wrap: lowest free not recently released");
	ok(eaddr(ids[POOL_NUM]) == 0x400, "  = 0x400 (%lu)", eaddr(ids[POOL_NUM]));
	open_pool(ids[POOL_NUM + 1], &fds[POOL_NUM + 1], "all free ones recently released: round robin");
	ok(eaddr(ids[POOL_NUM + 1]) == 0x401, "  = 0x401 (%lu)", eaddr(ids[POOL_NUM + 1]));

	/* random open/close sequence against the model */
	mism = 0;
	for (int op = 0; op < nops; op++) {
		lcg = lcg * 1103515245u + 12345u;
		i = (lcg >> 8) % NPOOL;
		if (fds[i] >= 0) {
			close_pool(ids[i], fds[i]);
			fds[i] = -1;
			continue;
		}
		struct model save = M;
		int want = m_alloc(&M);
		int fd = open_ept(ids[i], O_RDWR);

		if (want < 0) {
			if (!(fd < 0 && errno == ENOMEM)) {
				mism++;
				diag("op %d: p%d expected ENOMEM, got fd %d", op, i, fd);
			}
			if (fd >= 0)
				close(fd);
			M = save;
			continue;
		}
		if (fd < 0 || (int)eaddr(ids[i]) != want) {
			mism++;
			if (mism < 5)
				diag("op %d: p%d fd %d addr %lu model %d", op, i, fd, eaddr(ids[i]), want);
			if (fd < 0)
				M = save;
		}
		fds[i] = fd;
		if (op % 500 == 0 && (ctrl_count("addr_used_count") != (long)M.nr_used ||
				      ctrl_count("addr_released_list_count") != (long)M.rel_n)) {
			mism++;
			diag("op %d: counters %ld/%ld model %u/%u", op, ctrl_count("addr_used_count"),
			     ctrl_count("addr_released_list_count"), M.nr_used, M.rel_n);
		}
	}
	ok(mism == 0, "%d random open/close operations match the reference model (%d mismatches)",
	   nops, mism);
	for (i = 0; i < NPOOL; i++)
		if (fds[i] >= 0) {
			close_pool(ids[i], fds[i]);
			fds[i] = -1;
		}
	ok(ctrl_count("addr_used_count") == 0 && ctrl_count("addr_released_list_count") == (long)M.rel_n,
	   "all closed: used %ld released-list %ld (model %u)", ctrl_count("addr_used_count"),
	   ctrl_count("addr_released_list_count"), M.rel_n);
	close(c2);
}

static void t_removal(void)
{
	uint8_t buf[64];
	struct pollfd p;
	int c2, fda, fdb, st, idn, fdn, err;
	unsigned int an;
	pid_t pid;

	c2 = open_dev(CTRLDEV, O_RDWR);
	fda = open_ept(1, O_RDWR);
	fdb = open_ept(2, O_RDWR);
	ok(c2 >= 0 && fda >= 0 && fdb >= 0, "ctrl + two endpoints open before channel removal");
	pid = fork();
	if (pid == 0) {
		ssize_t n = read(fda, buf, sizeof(buf));

		_exit(n == -1 && errno == EPIPE ? 0 : 1);
	}
	msleep(300);
	set_channel(0);
	waitpid(pid, &st, 0);
	ok(WIFEXITED(st) && WEXITSTATUS(st) == 0, "blocked reader woken with EPIPE by channel removal");
	CHECK_ERR(read(fda, buf, sizeof(buf)), EPIPE, "read on an fd of a removed channel");
	CHECK_ERR(send_msg(fdb, 0x401, 0x61, "r", 1), EPIPE, "write on an fd of a removed channel");
	p = (struct pollfd){ .fd = fda, .events = POLLIN };
	ok(poll(&p, 1, 0) == 1 && p.revents == POLLERR, "poll: revents 0x%x", p.revents);
	CHECK_RET(ioctl(fdb, DESTROY_EPT, 0), 0, "DESTROY after removal");
	ok(class_entries() == 0, "all %d endpoint devices removed with the channel (%d entries left)",
	   NPOOL + 1, class_entries());
	CHECK_ERR(create_ept_raw(c2, "late", 4, ADDR_ANY, ADDR_ANY), ENODEV, "CREATE on the old control fd");

	set_channel(1);
	ok(wait_path(SYS_CLASS "/" CTRLDEV, 1, 2000) && class_entries() == 2 &&
	   !strcmp(attr("literpc0", "ept_name"), "svr-FIXED_ADDR_0") && !strcmp(attr("literpc0", "addr"), "0"),
	   "new cycle with old fds still open: literpc_ctrl0 + literpc0 (%d entries)", class_entries());
	m_reset(&M);
	cfd = open_dev(CTRLDEV, O_RDWR);
	idn = create_ept(cfd, "c2", ADDR_ANY, ADDR_ANY);
	ok(idn == 1, "first endpoint of the new cycle is literpc%d", idn);
	an = open_pool(idn, &fdn, "fresh pool after the new cycle");
	ok(ns_query(fdn, an, "nosuch", 7, 0x70, &err) == 0xffffffff && !err, "name service answers again");
	close(fda);
	close(fdb);
	close(c2);
	close_pool(idn, fdn);
	close(cfd);
}

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	printf("TAP version 13\n");
	mkdir(NODE_DIR, 0700);
	if (!exists(FB_DIR))
		mount("debugfs", "/sys/kernel/debug", "debugfs", 0, NULL);
	if (!wait_path(SYS_CLASS "/" CTRLDEV, 1, 10000)) {
		ok(0, "literpc_ctrl0 did not appear");
		printf("1..%d\nLRPC-TEST: FAIL 0/%d\n", ntest, ntest);
		return 1;
	}
	m_reset(&M);
	t_basic();
	t_ctrl_ioctl();
	t_create();
	t_ns_user();
	t_ns_remote();
	t_data();
	t_lengths();
	t_read();
	t_queue();
	t_tx_full();
	t_stall();
	t_destroy();
	t_reopen_fixed();
	t_pool();
	t_removal();
	printf("1..%d\n", ntest);
	printf("LRPC-TEST: %s %d/%d\n", nfail ? "FAIL" : "PASS", ntest - nfail, ntest);
	return nfail ? 1 : 0;
}
