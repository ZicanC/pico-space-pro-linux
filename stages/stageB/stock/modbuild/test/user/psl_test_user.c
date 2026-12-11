// SPDX-License-Identifier: GPL-2.0
/*
 * psl_test_user - exercises /dev/psl_test (module A) from userspace: open, read, write,
 * llseek, poll, ioctl (add / deferred-execution chain / module->kernel indirect calls /
 * notifier into module B / counters), mmap (fault page and remap_pfn_range page), sysfs
 * attribute, module parameter with custom ops, debugfs.  Every one of these makes the kernel
 * call into module code through a function pointer, i.e. through a kCFI check.
 *
 * Prints "PSL-USER: PASS" or "PSL-USER: FAIL (<n>)" and exits 0/1.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include "psl_test.h"

static int fails;

#define CHECK(cond, ...) do {						\
	if (cond) {							\
		printf("PSL-USER: ok   ");				\
	} else {							\
		printf("PSL-USER: FAIL ");				\
		fails++;						\
	}								\
	printf(__VA_ARGS__);						\
	printf("\n");							\
} while (0)

static int file_write(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY);
	ssize_t n;

	if (fd < 0)
		return -errno;
	n = write(fd, s, strlen(s));
	close(fd);
	return n == (ssize_t)strlen(s) ? 0 : -EIO;
}

static int file_read(const char *path, char *buf, size_t len)
{
	int fd = open(path, O_RDONLY);
	ssize_t n;

	if (fd < 0)
		return -errno;
	n = read(fd, buf, len - 1);
	close(fd);
	if (n < 0)
		return -errno;
	buf[n] = '\0';
	return (int)n;
}

int main(int argc, char **argv)
{
	const char *dev = argc > 1 ? argv[1] : "/dev/" PSL_TEST_DEVNAME;
	char buf[256];
	struct psl_test_add add = { .a = 40, .b = 2 };
	struct psl_test_stats st;
	struct pollfd pfd;
	unsigned int ev = 0x5053;
	void *p;
	ssize_t n;
	int fd, r;

	fd = open(dev, O_RDWR);
	CHECK(fd >= 0, "open %s -> %d (%s)", dev, fd, fd < 0 ? strerror(errno) : "ok");
	if (fd < 0)
		return 1;

	n = read(fd, buf, sizeof(buf) - 1);
	buf[n > 0 ? n : 0] = '\0';
	CHECK(n > 0 && strstr(buf, "hello from psl_test_a"), "read -> %zd \"%.*s\"", n,
	      (int)strcspn(buf, "\n"), buf);

	n = write(fd, "written-by-user", 15);
	CHECK(n == 15, "write -> %zd", n);
	r = (int)lseek(fd, 0, SEEK_SET);
	CHECK(r == 0, "llseek(0, SEEK_SET) -> %d", r);
	n = read(fd, buf, sizeof(buf) - 1);
	buf[n > 0 ? n : 0] = '\0';
	CHECK(n == 15 && !strcmp(buf, "written-by-user"), "read back -> %zd \"%s\"", n, buf);

	r = ioctl(fd, PSL_TEST_IOC_ADD, &add);
	CHECK(r == 0 && add.sum == 42, "ioctl ADD(40,2) -> %d sum=%d", r, add.sum);

	pfd.fd = fd;
	pfd.events = POLLIN;
	r = poll(&pfd, 1, 0);
	CHECK(r == 0, "poll before KICK -> %d (no event yet)", r);

	r = ioctl(fd, PSL_TEST_IOC_KICK);
	CHECK(r == 0, "ioctl KICK (work->timer->hrtimer->tasklet->irq_work->kthread->dwork->rcu) -> %d", r);

	r = poll(&pfd, 1, 1000);
	CHECK(r == 1 && (pfd.revents & POLLIN), "poll after KICK -> %d revents 0x%x", r, pfd.revents);

	r = ioctl(fd, PSL_TEST_IOC_CALL_KERNEL);
	CHECK(r == 0, "ioctl CALL_KERNEL (module->kernel indirect calls) -> %d", r);

	r = ioctl(fd, PSL_TEST_IOC_NOTIFY, &ev);
	CHECK(r == 0, "ioctl NOTIFY(0x%x) (A -> B notifier) -> %d (%s)", ev, r, r ? strerror(errno) : "ok");

	p = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, PSL_TEST_MMAP_FAULT * 4096);
	CHECK(p != MAP_FAILED && !strcmp(p, PSL_TEST_PAGE_MAGIC "-fault"), "mmap pgoff 0 (vm_ops->fault) -> \"%s\"",
	      p != MAP_FAILED ? (char *)p : strerror(errno));
	if (p != MAP_FAILED)
		munmap(p, 4096);
	p = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, PSL_TEST_MMAP_REMAP * 4096);
	CHECK(p != MAP_FAILED && !strcmp(p, PSL_TEST_PAGE_MAGIC "-remap"), "mmap pgoff 1 (remap_pfn_range) -> \"%s\"",
	      p != MAP_FAILED ? (char *)p : strerror(errno));
	if (p != MAP_FAILED)
		munmap(p, 4096);

	r = file_write("/sys/bus/platform/devices/psl-test/level", "7");
	CHECK(r == 0, "sysfs write level=7 -> %d", r);
	r = file_read("/sys/bus/platform/devices/psl-test/level", buf, sizeof(buf));
	CHECK(r > 0 && atoi(buf) == 7, "sysfs read level -> %d \"%.*s\"", r, (int)strcspn(buf, "\n"), buf);

	r = file_write("/sys/module/psl_test_a/parameters/verbose", "3");
	CHECK(r == 0, "module parameter write verbose=3 -> %d", r);
	r = file_read("/sys/module/psl_test_a/parameters/verbose", buf, sizeof(buf));
	CHECK(r > 0 && atoi(buf) == 3, "module parameter read verbose -> \"%.*s\"", (int)strcspn(buf, "\n"), buf);

	r = file_read("/sys/kernel/debug/psl_test/stats", buf, sizeof(buf));
	CHECK(r > 0 && strstr(buf, "open "), "debugfs stats (seq_file show) -> %d bytes", r);

	r = ioctl(fd, PSL_TEST_IOC_STATS, &st);
	CHECK(r == 0, "ioctl STATS -> %d", r);
	printf("PSL-USER: counters open=%u release=%u read=%u write=%u ioctl=%u mmap=%u poll=%u llseek=%u "
	       "vm_open=%u vm_close=%u vm_fault=%u probe=%u work=%u delayed_work=%u timer=%u hrtimer=%u "
	       "kthread=%u tasklet=%u irq_work=%u rcu=%u notifier=%u sysfs_show=%u sysfs_store=%u "
	       "param_set=%u param_get=%u debugfs_show=%u kernel_fn_ptr=%u peer_fn_ptr=%u\n",
	       st.open, st.release, st.read, st.write, st.ioctl, st.mmap, st.poll, st.llseek,
	       st.vm_open, st.vm_close, st.vm_fault, st.probe, st.work, st.delayed_work, st.timer,
	       st.hrtimer, st.kthread, st.tasklet, st.irq_work, st.rcu, st.notifier, st.sysfs_show,
	       st.sysfs_store, st.param_set, st.param_get, st.debugfs_show, st.kernel_fn_ptr,
	       st.peer_fn_ptr);
	CHECK(st.open >= 1 && st.read >= 2 && st.write >= 1 && st.llseek >= 1 && st.poll >= 2 &&
	      st.ioctl >= 5 && st.mmap >= 2 && st.vm_open >= 1 && st.vm_close >= 1 && st.vm_fault >= 1 &&
	      st.probe == 1 && st.work >= 1 && st.timer >= 1 && st.hrtimer >= 1 && st.tasklet >= 1 &&
	      st.irq_work >= 1 && st.kthread >= 1 && st.delayed_work >= 1 && st.rcu >= 1 &&
	      st.notifier >= 1 && st.sysfs_show >= 1 && st.sysfs_store >= 1 && st.param_set >= 1 &&
	      st.param_get >= 1 && st.debugfs_show >= 1 && st.kernel_fn_ptr >= 2 && st.peer_fn_ptr >= 2,
	      "every callback type was entered");

	close(fd);
	if (fails)
		printf("PSL-USER: FAIL (%d)\n", fails);
	else
		printf("PSL-USER: PASS\n");
	return fails ? 1 : 0;
}
