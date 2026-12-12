// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_bddisplay - a stand-in for the AP-side display node /dev/bd_display0
 * (stage B12, docs/b12-display-rpc.md section 7).
 *
 * The emulated AP runs a mainline kernel and a virtual graphics adapter, so
 * none of the stock display stack is present and the node that gates the
 * head-mounted display does not exist. This module provides that node and
 * nothing else: it answers the two requests the boot path needs, records
 * their arguments, and hands each call to user space as one text line that a
 * forwarder (userspace/vst/psl-vst-ap.c) turns into a LiteRPC request to the
 * co-processor.
 *
 * It is TEST SCAFFOLDING, not a reimplementation of any vendor driver: it
 * drives no hardware, programs no display, and knows nothing about what the
 * real driver does with these calls. The two request numbers and the
 * argument layout come from compositor/src/psl-bddisplay/psl-bddisplay.c,
 * whose own comment records that they have not been exercised on hardware.
 *
 *   /dev/bd_display0
 *     ioctl _IOW('D', 6, struct psl_bd_power_state)  "check-power a=<a> b=<b>"
 *     ioctl _IO('D', 7)                              "boot-display-on"
 *     read()/poll()   one line per call, oldest first, blocking unless
 *                     O_NONBLOCK; a reader that is too slow loses the oldest
 *                     lines and sees "overrun n=<count>" instead
 *     every other request -> -ENOTTY, so a caller cannot mistake this
 *                     stand-in for a driver that implements more
 *
 * Module parameters: none. Nothing is logged at probe beyond one line.
 */

#include <linux/fs.h>
#include <linux/init.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/poll.h>
#include <linux/sched.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/wait.h>

#define PSL_BD_NAME     "bd_display0"
#define PSL_BD_LINES    32
#define PSL_BD_LINE     64

struct psl_bd_power_state {
	__u32 a;
	__u32 b;
};

#define PSL_BD_CHECK_POWER_STATE	_IOW('D', 6, struct psl_bd_power_state)
#define PSL_BD_COPRO_BOOT_DISPLAY_ON	_IO('D', 7)

static DEFINE_MUTEX(psl_bd_lock);
static DECLARE_WAIT_QUEUE_HEAD(psl_bd_wait);
static char psl_bd_ring[PSL_BD_LINES][PSL_BD_LINE];
static unsigned int psl_bd_head;	/* next slot to write */
static unsigned int psl_bd_tail;	/* next slot to read */
static unsigned int psl_bd_lost;	/* lines the ring dropped */
static unsigned int psl_bd_n_power;
static unsigned int psl_bd_n_boot;

/* Appends one event line. Caller holds psl_bd_lock. */
static void psl_bd_post(const char *fmt, ...)
{
	va_list ap;

	if ((psl_bd_head - psl_bd_tail) >= PSL_BD_LINES) {
		psl_bd_tail++;
		psl_bd_lost++;
	}
	va_start(ap, fmt);
	vsnprintf(psl_bd_ring[psl_bd_head % PSL_BD_LINES], PSL_BD_LINE, fmt, ap);
	va_end(ap);
	psl_bd_head++;
	wake_up_interruptible(&psl_bd_wait);
}

static long psl_bd_ioctl(struct file *f, unsigned int cmd, unsigned long arg)
{
	struct psl_bd_power_state ps;

	switch (cmd) {
	case PSL_BD_CHECK_POWER_STATE:
		if (copy_from_user(&ps, (void __user *)arg, sizeof(ps)))
			return -EFAULT;
		mutex_lock(&psl_bd_lock);
		psl_bd_n_power++;
		psl_bd_post("check-power a=%u b=%u", ps.a, ps.b);
		mutex_unlock(&psl_bd_lock);
		return 0;
	case PSL_BD_COPRO_BOOT_DISPLAY_ON:
		mutex_lock(&psl_bd_lock);
		psl_bd_n_boot++;
		psl_bd_post("boot-display-on");
		mutex_unlock(&psl_bd_lock);
		return 0;
	default:
		return -ENOTTY;
	}
}

static ssize_t psl_bd_read(struct file *f, char __user *buf, size_t len,
			   loff_t *off)
{
	char line[PSL_BD_LINE + 24];
	size_t n;
	int rc;

	for (;;) {
		mutex_lock(&psl_bd_lock);
		if (psl_bd_lost) {
			n = scnprintf(line, sizeof(line), "overrun n=%u\n",
				      psl_bd_lost);
			psl_bd_lost = 0;
			mutex_unlock(&psl_bd_lock);
			break;
		}
		if (psl_bd_head != psl_bd_tail) {
			n = scnprintf(line, sizeof(line), "%s\n",
				      psl_bd_ring[psl_bd_tail % PSL_BD_LINES]);
			psl_bd_tail++;
			mutex_unlock(&psl_bd_lock);
			break;
		}
		mutex_unlock(&psl_bd_lock);
		if (f->f_flags & O_NONBLOCK)
			return -EAGAIN;
		rc = wait_event_interruptible(psl_bd_wait,
					      psl_bd_head != psl_bd_tail ||
					      psl_bd_lost);
		if (rc)
			return rc;
	}
	if (n > len)
		n = len;
	if (copy_to_user(buf, line, n))
		return -EFAULT;
	return n;
}

static __poll_t psl_bd_poll(struct file *f, struct poll_table_struct *pt)
{
	__poll_t mask = 0;

	poll_wait(f, &psl_bd_wait, pt);
	mutex_lock(&psl_bd_lock);
	if (psl_bd_head != psl_bd_tail || psl_bd_lost)
		mask |= EPOLLIN | EPOLLRDNORM;
	mutex_unlock(&psl_bd_lock);
	return mask;
}

static const struct file_operations psl_bd_fops = {
	.owner		= THIS_MODULE,
	.unlocked_ioctl	= psl_bd_ioctl,
	.compat_ioctl	= compat_ptr_ioctl,
	.read		= psl_bd_read,
	.poll		= psl_bd_poll,
	.llseek		= noop_llseek,
};

static struct miscdevice psl_bd_misc = {
	.minor	= MISC_DYNAMIC_MINOR,
	.name	= PSL_BD_NAME,
	.fops	= &psl_bd_fops,
	.mode	= 0600,
};

static int __init psl_bd_init(void)
{
	int rc = misc_register(&psl_bd_misc);

	if (rc)
		return rc;
	pr_info("psl_bddisplay: /dev/%s (test stand-in, requests 0x%lx 0x%lx)\n",
		PSL_BD_NAME, (unsigned long)PSL_BD_CHECK_POWER_STATE,
		(unsigned long)PSL_BD_COPRO_BOOT_DISPLAY_ON);
	return 0;
}

static void __exit psl_bd_exit(void)
{
	misc_deregister(&psl_bd_misc);
	pr_info("psl_bddisplay: removed after %u check-power, %u boot-display-on\n",
		psl_bd_n_power, psl_bd_n_boot);
}

module_init(psl_bd_init);
module_exit(psl_bd_exit);
MODULE_DESCRIPTION("Stand-in for the AP-side display node /dev/bd_display0 (stage B12)");
MODULE_LICENSE("GPL");
