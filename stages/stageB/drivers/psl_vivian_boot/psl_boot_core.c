// SPDX-License-Identifier: GPL-2.0-only
/*
 * psl_vivian_boot - AP side of the Vivian co-processor boot over PCIe.
 *
 * Specification (clean room): docs/b7-boot-spec.md sections 2 (storage
 * side), 3.4 (proposed replacement interface), 4 (protocol) and 4.7 (error
 * handling). Design and the list of deliberate differences: docs/b7-impl.md.
 *
 * Vivian is the requester. Its boot loader asks on lite_ipc (4,6), msg_id
 * 0x10630f01, for "image n to Vivian address A"; this driver looks the
 * image up in the current slot, checks the container header, moves the
 * payload to A with the endpoint's HDMA engine (dmaengine, a read channel of
 * the dw-edma instance of psl_vivian_hdma: the engine reads AP memory) and
 * answers on (1,0) with the number of bytes sent. Image 4 may be preceded by
 * a 0x80000-byte command line block. A status message with value 1 after
 * image 5 ends the boot. Nothing is ever sent to Vivian on failure: no
 * negative reply, no retry, no slot fallback (spec 4.7).
 *
 * Image source: request_firmware("vivian/<name>_<slot>.img"), the file
 * being the whole PART_INFO container (header block, payload, trailer).
 * Systems with the images in raw partitions provide them as firmware files
 * from user space; the kernel does not open block devices by name.
 * request_partial_firmware_into_buf() would avoid holding a large image in
 * memory but is not exported by the stock GKI, so the whole file is loaded
 * and its pages are handed to the engine without a copy.
 *
 * Interface (sysfs, on the auxiliary device psl_vivian.boot.<n>):
 *   state           offline | waiting | loading:<name> | booted | failed
 *   slot            a | b (rw); the slot the next image is taken from
 *   slot_used       slot of the last image served
 *   boot            write "1" or "1 <seconds>": start a PCIe boot session
 *   reset           write "cold" or "warm": the hardware sequence (stubs,
 *                   see struct psl_vivian_boot_hw_ops), then a session
 *   last_error      "<errno> <step>" of the last failure, "0" if none
 *   last_status     last status value received
 *   stats           counters, one line
 *   boot_info       the 16-byte boot information record, hex (spec 2.6)
 *   hw              none | simulated
 *   cmdline_append  (binary, rw) text appended to the base command line
 *   cmdline         (binary, ro) the command line as sent
 *   img_<name>/     version, bytes_sent, requests, status per image
 * A KOBJ_CHANGE uevent with PSL_BOOT_STATE=<state> follows each state
 * change.
 *
 * Sessions: download requests are served only inside a session. One starts
 * with a write to "boot" / "reset" or, with autoboot=1 (default), with the
 * first download request; it ends with the status message (booted) or when
 * its time is up (failed, -ETIMEDOUT). With autoboot=0 a request waits in
 * the request slot until a session is started. A request that arrives while another one is being
 * served is dropped, as the reference does (single request slot).
 *
 * Not implemented (vendor user-space compatibility is out of scope): the
 * /dev/cboot ioctl interface, the real-time signal upcall to a boot
 * service, the SPI stages and everything that touches power or reset
 * lines. docs/b7-impl.md says what each would take.
 */
#include <linux/auxiliary_bus.h>
#include <linux/completion.h>
#include <linux/delay.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/dmaengine.h>
#include <linux/firmware.h>
#include <linux/idr.h>
#include <linux/jiffies.h>
#include <linux/kobject.h>
#include <linux/list.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/of.h>
#include <linux/pci.h>
#include <linux/scatterlist.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/sysfs.h>
#include <linux/vmalloc.h>
#include <linux/workqueue.h>

#include "psl_liteipc.h"
#include "psl_part_info.h"
#include "psl_vivian.h"

#define PSL_BOOT_AUX_NAME	"boot"
#define PSL_BOOT_APPEND_MAX	0x19000		/* appended command line bytes */
#define PSL_BOOT_REPLY_MS	1000		/* tx acknowledgment limit */
#define PSL_BOOT_HDMA_POLL_MS	50

static bool psl_boot_autoboot = true;
module_param_named(autoboot, psl_boot_autoboot, bool, 0644);
MODULE_PARM_DESC(autoboot,
		 "start a boot session with the first request (default 1)");

static unsigned int psl_boot_timeout = 260;
module_param_named(boot_timeout, psl_boot_timeout, uint, 0644);
MODULE_PARM_DESC(boot_timeout, "seconds a boot session may take (default 260)");

static unsigned int psl_boot_seg_max = PSL_BOOT_SEG_MAX;
module_param_named(seg_max, psl_boot_seg_max, uint, 0644);
MODULE_PARM_DESC(seg_max,
		 "payload bytes per DMA transfer, a multiple of the page size (default 0x19000000)");

static unsigned int psl_boot_xfer_timeout_ms = 5000;
module_param_named(xfer_timeout_ms, psl_boot_xfer_timeout_ms, uint, 0644);
MODULE_PARM_DESC(xfer_timeout_ms,
		 "completion limit of one DMA transfer in ms (default 5000)");

static unsigned int psl_boot_hdma_wait_ms = 1000;
module_param_named(hdma_wait_ms, psl_boot_hdma_wait_ms, uint, 0644);
MODULE_PARM_DESC(hdma_wait_ms,
		 "how long to wait for a free HDMA channel in ms (default 1000)");

static char *psl_boot_slot_param = "a";
module_param_named(slot, psl_boot_slot_param, charp, 0444);
MODULE_PARM_DESC(slot, "initial slot: a (default) or b");

static char *psl_boot_append_param;
module_param_named(cmdline_append, psl_boot_append_param, charp, 0444);
MODULE_PARM_DESC(cmdline_append, "initial value of the cmdline_append attribute");

static char *psl_boot_hw_param = "none";
module_param_named(hw, psl_boot_hw_param, charp, 0444);
MODULE_PARM_DESC(hw,
		 "hardware steps: none (default, not supported) or simulated (logged only)");

/* ------------------------------------------------------------ hardware */

/**
 * struct psl_vivian_boot_hw_ops - power, reset and SPI steps of a boot
 * @name:	  shown in the "hw" attribute
 * @power_on:	  clocks on, main supply and PMIC enable sequence
 * @power_off:	  power-off notice, then supplies off
 * @assert_reset: drive the reset line to its active level
 * @deassert_reset: release the reset line
 * @spi_boot:	  serve one SPI boot stage (the images before PCIe is up)
 *
 * HARDWARE PART, DELIBERATELY EMPTY. Nothing in this driver drives a GPIO,
 * a regulator, a PMIC register or the SPI bus. What is known is the order
 * of the four GPIOs and one 50 ms pulse (docs/b7-boot-spec.md 1.3); the
 * delays between the rails, the power-good criteria, the PMIC setup, who
 * brings the PCIe link up and the SPI frame format are not. Filling these
 * callbacks needs vendor documentation or kernel logs of a real device;
 * guessing the timing on real hardware can damage it. Until then the only
 * instances are @psl_boot_hw_none (every step returns -EOPNOTSUPP) and
 * @psl_boot_hw_simulated (every step is logged and succeeds; for the QEMU
 * model, where the endpoint is simply there).
 */
struct psl_vivian_boot_hw_ops {
	const char *name;
	int (*power_on)(struct device *dev);
	int (*power_off)(struct device *dev);
	int (*assert_reset)(struct device *dev);
	int (*deassert_reset)(struct device *dev);
	int (*spi_boot)(struct device *dev, unsigned int stage);
};

static int psl_boot_hw_unsupported(struct device *dev)
{
	return -EOPNOTSUPP;
}

static int psl_boot_hw_spi_unsupported(struct device *dev, unsigned int stage)
{
	return -EOPNOTSUPP;
}

/* STUB: no hardware access is implemented (see the kernel-doc above) */
static const struct psl_vivian_boot_hw_ops psl_boot_hw_none = {
	.name		= "none",
	.power_on	= psl_boot_hw_unsupported,
	.power_off	= psl_boot_hw_unsupported,
	.assert_reset	= psl_boot_hw_unsupported,
	.deassert_reset	= psl_boot_hw_unsupported,
	.spi_boot	= psl_boot_hw_spi_unsupported,
};

static int psl_boot_sim_power_on(struct device *dev)
{
	dev_info(dev, "hw (simulated): power on - nothing driven\n");
	return 0;
}

static int psl_boot_sim_power_off(struct device *dev)
{
	dev_info(dev, "hw (simulated): power off - nothing driven\n");
	return 0;
}

static int psl_boot_sim_assert_reset(struct device *dev)
{
	dev_info(dev, "hw (simulated): assert reset - nothing driven\n");
	return 0;
}

static int psl_boot_sim_deassert_reset(struct device *dev)
{
	dev_info(dev, "hw (simulated): release reset - nothing driven\n");
	return 0;
}

static int psl_boot_sim_spi_boot(struct device *dev, unsigned int stage)
{
	dev_info(dev, "hw (simulated): SPI boot stage %u - skipped\n", stage);
	return 0;
}

/* STUB: logs only; for the QEMU model, never a substitute on real hardware */
static const struct psl_vivian_boot_hw_ops psl_boot_hw_simulated = {
	.name		= "simulated",
	.power_on	= psl_boot_sim_power_on,
	.power_off	= psl_boot_sim_power_off,
	.assert_reset	= psl_boot_sim_assert_reset,
	.deassert_reset	= psl_boot_sim_deassert_reset,
	.spi_boot	= psl_boot_sim_spi_boot,
};

/* --------------------------------------------------------------- state */

enum psl_boot_state {
	PSL_BOOT_OFFLINE,
	PSL_BOOT_WAITING,
	PSL_BOOT_LOADING,
	PSL_BOOT_BOOTED,
	PSL_BOOT_FAILED,
};

struct psl_boot_image {
	unsigned int requests;
	u64 bytes_sent;
	int status;			/* errno of the last request, 0 = sent */
	char version[PSL_VI_STR_MAX + 1];
};

/**
 * struct psl_boot - one endpoint's boot server
 * @dev:	the auxiliary device
 * @v:		the endpoint
 * @ctx:	lite_ipc context of PSL_BOOT_MSG_ID
 * @hw:		hardware steps (stubs)
 * @lock:	protects everything below up to @append_len
 * @state:	session state
 * @loading:	image being served in PSL_BOOT_LOADING
 * @deadline:	jiffies at which the session fails
 * @slot:	slot for the next image
 * @slot_used:	slot of the last image served, -1 before the first
 * @cur_image:	image id of the last download request, -1 before the first
 * @last_error:	errno of the last failure
 * @last_what:	step that failed
 * @last_status: value of the last status message
 * @info:	boot information record
 * @img:	per-image results
 * @append:	appended command line
 * @append_len:	bytes in @append
 * @n_requests: download requests taken
 * @n_dropped:	requests dropped while one was pending
 * @n_unsupported: requests with an unknown command
 * @n_ignored:	command 4 messages
 * @n_faults:	status messages that did not end the boot
 * @n_reply_fail: replies that could not be sent
 * @rx_lock:	protects @pending and @have_pending
 * @pending:	the one request slot
 * @have_pending: @pending holds a request
 * @ready:	probe finished: the work may use @ctx
 * @removing:	remove started: take no more requests
 * @work:	serves @pending
 * @timeout:	ends the session at @deadline
 */
struct psl_boot {
	struct device *dev;
	struct psl_vivian *v;
	struct psl_liteipc_ctx *ctx;
	const struct psl_vivian_boot_hw_ops *hw;

	struct mutex lock;		/* session state, results, text */
	enum psl_boot_state state;
	unsigned int loading;
	unsigned long deadline;
	unsigned int slot;
	int slot_used;
	int cur_image;
	int last_error;
	const char *last_what;
	u32 last_status;
	struct psl_boot_info info;
	struct psl_boot_image img[PSL_BOOT_NR_IMAGES];
	char *append;
	size_t append_len;
	unsigned int n_requests;
	unsigned int n_dropped;
	unsigned int n_unsupported;
	unsigned int n_ignored;
	unsigned int n_faults;
	unsigned int n_reply_fail;

	spinlock_t rx_lock;		/* the request slot */
	struct psl_ipc_msg pending;
	bool have_pending;
	bool ready;
	bool removing;
	struct work_struct work;
	struct delayed_work timeout;
};

static bool psl_boot_session_active(const struct psl_boot *b)
{
	return b->state == PSL_BOOT_WAITING || b->state == PSL_BOOT_LOADING;
}

static int psl_boot_state_str(const struct psl_boot *b, char *buf, size_t len)
{
	switch (b->state) {
	case PSL_BOOT_WAITING:
		return scnprintf(buf, len, "waiting");
	case PSL_BOOT_LOADING:
		return scnprintf(buf, len, "loading:%s",
				 psl_boot_img_name(b->loading) ?: "?");
	case PSL_BOOT_BOOTED:
		return scnprintf(buf, len, "booted");
	case PSL_BOOT_FAILED:
		return scnprintf(buf, len, "failed");
	default:
		return scnprintf(buf, len, "offline");
	}
}

/* Called without the lock, after a state change. */
static void psl_boot_uevent(struct psl_boot *b)
{
	char env[48] = "PSL_BOOT_STATE=";
	size_t n = strlen(env);
	char *envp[2];

	envp[0] = env;
	envp[1] = NULL;
	mutex_lock(&b->lock);
	psl_boot_state_str(b, env + n, sizeof(env) - n);
	mutex_unlock(&b->lock);
	kobject_uevent_env(&b->dev->kobj, KOBJ_CHANGE, envp);
}

static void psl_boot_set_error(struct psl_boot *b, int err, const char *what)
{
	lockdep_assert_held(&b->lock);
	b->last_error = err;
	b->last_what = what;
}

/* Starts (or restarts the clock of) a session. */
static void psl_boot_session_start(struct psl_boot *b, unsigned int seconds)
{
	lockdep_assert_held(&b->lock);
	b->state = PSL_BOOT_WAITING;
	b->cur_image = -1;
	b->last_status = 0;
	psl_boot_set_error(b, 0, NULL);
	psl_boot_info_init(&b->info, b->slot);
	b->info.stage = 1;		/* the PCIe stage */
	b->deadline = jiffies + (unsigned long)seconds * HZ;
	mod_delayed_work(system_wq, &b->timeout, (unsigned long)seconds * HZ);
	dev_info(b->dev, "boot session started: slot %c, %u s\n",
		 psl_boot_slot_char(b->slot), seconds);
}

static void psl_boot_timeout_work(struct work_struct *work)
{
	struct psl_boot *b = container_of(to_delayed_work(work),
					  struct psl_boot, timeout);
	bool failed = false;

	mutex_lock(&b->lock);
	if (!psl_boot_session_active(b)) {
		/* ended meanwhile */
	} else if (time_before(jiffies, b->deadline)) {
		/* the session was restarted: its own timer is pending */
	} else if (b->state == PSL_BOOT_LOADING) {
		/* a transfer has its own limit: look again when it is over */
		schedule_delayed_work(&b->timeout, HZ);
	} else {
		b->state = PSL_BOOT_FAILED;
		psl_boot_set_error(b, -ETIMEDOUT, "session");
		failed = true;
	}
	mutex_unlock(&b->lock);
	if (failed) {
		dev_err(b->dev, "boot session timed out\n");
		psl_boot_uevent(b);
	}
}

/* ------------------------------------------------------------ transfer */

struct psl_boot_xfer {
	struct completion done;
	enum dmaengine_tx_result result;
};

static void psl_boot_xfer_done(void *param,
			       const struct dmaengine_result *result)
{
	struct psl_boot_xfer *x = param;

	x->result = result ? result->result : DMA_TRANS_NOERROR;
	complete(&x->done);
}

/* A channel of the endpoint's engine that moves AP memory to Vivian. */
static bool psl_boot_chan_filter(struct dma_chan *chan, void *param)
{
	struct psl_boot *b = param;
	struct dma_slave_caps caps;

	return chan->device->dev == psl_vivian_dma_dev(b->v) &&
	       !dma_get_slave_caps(chan, &caps) &&
	       (caps.directions & BIT(DMA_MEM_TO_DEV));
}

static struct dma_chan *psl_boot_get_chan(struct psl_boot *b)
{
	unsigned long end = jiffies + msecs_to_jiffies(psl_boot_hdma_wait_ms);
	struct dma_chan *chan;
	dma_cap_mask_t mask;

	dma_cap_zero(mask);
	dma_cap_set(DMA_SLAVE, mask);
	for (;;) {
		chan = dma_request_channel(mask, psl_boot_chan_filter, b);
		if (chan || time_after(jiffies, end) || b->removing)
			return chan;
		msleep(PSL_BOOT_HDMA_POLL_MS);
	}
}

/* Scatterlist over buf[0..len): linear-map or vmalloc memory. */
static int psl_boot_sg(struct sg_table *sgt, const void *buf, size_t len,
		       unsigned int max_seg)
{
	unsigned long first = (unsigned long)buf & PAGE_MASK;
	unsigned int n = DIV_ROUND_UP(offset_in_page(buf) + len, PAGE_SIZE);
	struct page **pages;
	unsigned int i;
	int ret;

	pages = kvmalloc_array(n, sizeof(*pages), GFP_KERNEL);
	if (!pages)
		return -ENOMEM;
	for (i = 0; i < n; i++) {
		const void *p = (const void *)(first + (unsigned long)i * PAGE_SIZE);

		if (is_vmalloc_addr(p))
			pages[i] = vmalloc_to_page(p);
		else if (virt_addr_valid(p))
			pages[i] = virt_to_page(p);
		else
			pages[i] = NULL;
		if (!pages[i]) {
			kvfree(pages);
			return -EFAULT;
		}
	}
	ret = sg_alloc_table_from_pages_segment(sgt, pages, n,
						offset_in_page(buf), len,
						max_seg, GFP_KERNEL);
	kvfree(pages);
	return ret;
}

/*
 * Moves buf[0..len) to Vivian address vaddr: one dmaengine transaction,
 * synchronous. 0, -EBUSY (stalled), -ENODEV (link down, no channel), -EIO
 * (engine reported an abort), -ETIMEDOUT, or a mapping error.
 */
static int psl_boot_dma_write(struct psl_boot *b, const void *buf, size_t len,
			      u64 vaddr)
{
	struct dma_slave_config cfg = {
		.direction = DMA_MEM_TO_DEV,
		.dst_addr = vaddr,
	};
	struct dma_async_tx_descriptor *tx;
	struct psl_boot_xfer *x;
	struct dma_chan *chan;
	struct sg_table sgt;
	struct device *ddev;
	int ret;

	if (psl_vivian_stalled(b->v))
		return -EBUSY;
	if (psl_vivian_link_down(b->v))
		return -ENODEV;
	chan = psl_boot_get_chan(b);
	if (!chan)
		return -ENODEV;
	ddev = chan->device->dev;

	x = kzalloc(sizeof(*x), GFP_KERNEL);
	if (!x) {
		ret = -ENOMEM;
		goto out_chan;
	}
	init_completion(&x->done);
	ret = dmaengine_slave_config(chan, &cfg);
	if (ret)
		goto out_free;
	ret = psl_boot_sg(&sgt, buf, len, dma_get_max_seg_size(ddev));
	if (ret)
		goto out_free;
	ret = dma_map_sgtable(ddev, &sgt, DMA_TO_DEVICE, 0);
	if (ret)
		goto out_sg;
	tx = dmaengine_prep_slave_sg(chan, sgt.sgl, sgt.nents, DMA_MEM_TO_DEV,
				     DMA_PREP_INTERRUPT | DMA_CTRL_ACK);
	if (!tx) {
		ret = -EIO;
		goto out_unmap;
	}
	tx->callback_result = psl_boot_xfer_done;
	tx->callback_param = x;
	ret = dma_submit_error(dmaengine_submit(tx));
	if (ret)
		goto out_unmap;
	dma_async_issue_pending(chan);

	if (!wait_for_completion_timeout(&x->done,
					 msecs_to_jiffies(psl_boot_xfer_timeout_ms))) {
		/*
		 * The engine may still complete later and run the callback:
		 * its context is leaked and the module pinned. The data pages
		 * belong to the caller; the engine only reads them.
		 */
		dmaengine_terminate_sync(chan);
		__module_get(THIS_MODULE);
		x = NULL;
		ret = -ETIMEDOUT;
	} else if (x->result != DMA_TRANS_NOERROR) {
		ret = -EIO;
	}

out_unmap:
	dma_unmap_sgtable(ddev, &sgt, DMA_TO_DEVICE, 0);
out_sg:
	sg_free_table(&sgt);
out_free:
	kfree(x);
out_chan:
	dma_release_channel(chan);
	return ret;
}

/* ------------------------------------------------------- command line */

/* base (device tree /chosen/copro_bootargs) + ' ' + appended text */
static char *psl_boot_cmdline(struct psl_boot *b, size_t *len)
{
	const char *base = NULL;
	size_t alen = b->append_len;
	char *s;

	lockdep_assert_held(&b->lock);
	if (of_chosen)
		of_property_read_string(of_chosen, "copro_bootargs", &base);
	if (!base)
		base = "";
	/* a write with echo leaves a newline: not part of the command line */
	while (alen && (b->append[alen - 1] == '\n' || !b->append[alen - 1]))
		alen--;
	s = kasprintf(GFP_KERNEL, "%s%s%.*s", base,
		      *base && alen ? " " : "", (int)alen,
		      alen ? b->append : "");
	if (s)
		*len = strlen(s);
	return s;
}

static int psl_boot_send_cmdline(struct psl_boot *b, const char *text,
				 size_t len, u64 addr)
{
	u8 *blk;
	int ret;

	blk = kvmalloc(PSL_BOOT_CMDLINE_BLOCK, GFP_KERNEL);
	if (!blk)
		return -ENOMEM;
	if (!psl_boot_cmdline_block(blk, text, len))
		ret = -EOVERFLOW;
	else
		ret = psl_boot_dma_write(b, blk, PSL_BOOT_CMDLINE_BLOCK, addr);
	kvfree(blk);
	return ret;
}

/* ------------------------------------------------------------ requests */

static int psl_boot_pi_errno(enum psl_pi_err e)
{
	switch (e) {
	case PSL_PI_OK:
		return 0;
	case PSL_PI_E_CRC:
		return -EBADMSG;	/* -74, as the reference */
	case PSL_PI_E_OVERFLOW:
		return -EOVERFLOW;
	case PSL_PI_E_RANGE:
		return -ERANGE;
	default:
		return -EINVAL;
	}
}

/*
 * Serves one download request. Returns 0 when the image went out (the reply
 * may still have failed) or a negative errno; *what names the failed step.
 */
static int psl_boot_serve(struct psl_boot *b, const struct psl_boot_req *req,
			  unsigned int slot, const char *cmdline,
			  size_t cmdline_len, u32 *sent, const char **what)
{
	unsigned int seg_max = max_t(unsigned int, PAGE_SIZE,
				     round_down(psl_boot_seg_max, PAGE_SIZE));
	u32 reply[PSL_BOOT_MSG_WORDS];
	char name[PSL_BOOT_FW_NAME_MAX];
	const struct firmware *fw;
	struct psl_version_info vi;
	struct psl_part_info pi;
	u64 addr = req->addr;
	enum psl_pi_err e;
	u32 off;
	int ret;

	*what = "image id";
	if (psl_boot_fw_name(name, sizeof(name), req->image, slot) < 0)
		return -EINVAL;

	*what = "open";
	ret = request_firmware(&fw, name, b->dev);
	if (ret)
		return ret;

	*what = "header";
	e = psl_part_info_parse(fw->data, min_t(size_t, fw->size, PSL_PI_BLOCK),
				fw->size, &pi);
	if (e != PSL_PI_OK) {
		dev_err(b->dev, "%s: %s\n", name, psl_pi_strerror(e));
		ret = psl_boot_pi_errno(e);
		goto out;
	}
	if (pi.flags)
		dev_notice(b->dev, "%s: accepted with flags 0x%x\n", name,
			   pi.flags);
	/* the trailer is informational: no version when it is absent or bad */
	mutex_lock(&b->lock);
	if (psl_version_info_parse(fw->data + pi.data_off + pi.data_size,
				   fw->size - pi.data_off - pi.data_size, &vi))
		strscpy(b->img[req->image].version, vi.str);
	else
		b->img[req->image].version[0] = '\0';
	mutex_unlock(&b->lock);

	if (req->cmdline && req->image == PSL_BOOT_IMG_KERNEL) {
		*what = "cmdline";
		ret = psl_boot_send_cmdline(b, cmdline, cmdline_len, addr);
		if (ret)
			goto out;
		addr += PSL_BOOT_CMDLINE_BLOCK;
	}

	*what = "transfer";
	for (off = 0; off < pi.data_size; ) {
		u32 n = min(pi.data_size - off, seg_max);

		if (b->removing) {
			ret = -ECANCELED;
			goto out;
		}
		ret = psl_boot_dma_write(b, fw->data + pi.data_off + off, n,
					 addr + off);
		if (ret)
			goto out;
		off += n;
	}
	*sent = pi.data_size;

	psl_boot_reply_encode(req, pi.data_size, reply);
	ret = psl_liteipc_send(b->ctx, reply, PSL_BOOT_MSG_WORDS,
			       PSL_BOOT_REPLY_MS);
	if (ret) {
		/* recorded; the image did go out (spec 4.3: only logged) */
		dev_err(b->dev, "%s: reply not sent: %d\n", name, ret);
		mutex_lock(&b->lock);
		b->n_reply_fail++;
		psl_boot_set_error(b, ret, "reply");
		mutex_unlock(&b->lock);
		ret = 0;
	}
out:
	release_firmware(fw);
	return ret;
}

static void psl_boot_download(struct psl_boot *b,
			      const struct psl_boot_req *req)
{
	const char *what = NULL;
	char *cmdline = NULL;
	size_t cmdline_len = 0;
	unsigned int slot;
	u32 sent = 0;
	int ret;

	mutex_lock(&b->lock);
	b->n_requests++;
	b->cur_image = req->image;
	b->info.cur_image = req->image;
	slot = b->slot;
	b->state = PSL_BOOT_LOADING;
	b->loading = req->image;
	if (req->cmdline && req->image == PSL_BOOT_IMG_KERNEL)
		cmdline = psl_boot_cmdline(b, &cmdline_len);
	mutex_unlock(&b->lock);
	psl_boot_uevent(b);

	if (req->cmdline && req->image == PSL_BOOT_IMG_KERNEL && !cmdline) {
		ret = -ENOMEM;
		what = "cmdline";
	} else {
		ret = psl_boot_serve(b, req, slot, cmdline, cmdline_len, &sent,
				     &what);
	}
	kfree(cmdline);

	mutex_lock(&b->lock);
	if (req->image < PSL_BOOT_NR_IMAGES) {
		struct psl_boot_image *im = &b->img[req->image];

		im->requests++;
		im->status = ret;
		if (!ret) {
			im->bytes_sent += sent;
			b->slot_used = slot;
		}
	}
	if (ret)
		psl_boot_set_error(b, ret, what);
	if (b->state == PSL_BOOT_LOADING)
		b->state = PSL_BOOT_WAITING;
	mutex_unlock(&b->lock);
	if (ret)
		dev_err(b->dev, "image %u to 0x%llx failed at %s: %d (no reply)\n",
			req->image, req->addr, what, ret);
	else
		dev_info(b->dev, "image %u (%s_%c) to 0x%llx: %u bytes%s\n",
			 req->image, psl_boot_img_name(req->image),
			 psl_boot_slot_char(slot), req->addr, sent,
			 req->cmdline && req->image == PSL_BOOT_IMG_KERNEL ?
			 " after the command line block" : "");
	psl_boot_uevent(b);
}

static void psl_boot_status(struct psl_boot *b, const struct psl_boot_req *req)
{
	bool booted = false;

	mutex_lock(&b->lock);
	b->last_status = req->status;
	if (psl_boot_session_active(b) && req->status == PSL_BOOT_STATUS_OK &&
	    b->cur_image == PSL_BOOT_IMG_SCP_FW) {
		b->state = PSL_BOOT_BOOTED;
		b->info.magic = 0;
		booted = true;
	} else {
		b->n_faults++;
	}
	mutex_unlock(&b->lock);
	if (booted) {
		cancel_delayed_work(&b->timeout);
		dev_info(b->dev, "Vivian reports status 1 after image 5: booted\n");
		psl_boot_uevent(b);
	} else {
		dev_warn(b->dev, "status %u with last image %d: boot goes on\n",
			 req->status, b->cur_image);
	}
}

static void psl_boot_handle(struct psl_boot *b, const struct psl_ipc_msg *msg)
{
	struct psl_boot_req req;

	if (!psl_boot_req_decode(msg->w, &req))
		return;
	switch (req.cmd) {
	case PSL_BOOT_CMD_DOWNLOAD:
		psl_boot_download(b, &req);
		break;
	case PSL_BOOT_CMD_STATUS:
		psl_boot_status(b, &req);
		break;
	case PSL_BOOT_CMD_REPEAT:
		/* the reference repeats its last download here: not done */
		mutex_lock(&b->lock);
		b->n_ignored++;
		mutex_unlock(&b->lock);
		dev_notice(b->dev, "command 4 ignored\n");
		break;
	default:
		mutex_lock(&b->lock);
		b->n_unsupported++;
		psl_boot_set_error(b, -EOPNOTSUPP, "command");
		mutex_unlock(&b->lock);
		dev_warn(b->dev, "unsupported command 0x%x (no reply)\n",
			 msg->w[1]);
		break;
	}
}

static void psl_boot_work(struct work_struct *work)
{
	struct psl_boot *b = container_of(work, struct psl_boot, work);
	struct psl_ipc_msg msg;
	bool started;

	for (;;) {
		if (!READ_ONCE(b->ready) || READ_ONCE(b->removing))
			return;
		started = false;
		mutex_lock(&b->lock);
		spin_lock(&b->rx_lock);
		if (!b->have_pending ||
		    (!psl_boot_session_active(b) && !psl_boot_autoboot)) {
			spin_unlock(&b->rx_lock);
			mutex_unlock(&b->lock);
			return;
		}
		msg = b->pending;
		b->have_pending = false;
		spin_unlock(&b->rx_lock);
		/* only a download request opens a session by itself */
		if (!psl_boot_session_active(b) &&
		    (msg.w[1] & PSL_BOOT_CMD_MASK) == PSL_BOOT_CMD_DOWNLOAD) {
			psl_boot_session_start(b, psl_boot_timeout);
			started = true;
		}
		mutex_unlock(&b->lock);
		if (started)
			psl_boot_uevent(b);
		psl_boot_handle(b, &msg);
	}
}

/* lite_ipc delivery context (process); may run inside psl_liteipc_open() */
static void psl_boot_rx(void *priv, const struct psl_ipc_msg *msg)
{
	struct psl_boot *b = priv;
	bool dropped = false;

	spin_lock(&b->rx_lock);
	if (b->removing) {
		spin_unlock(&b->rx_lock);
		return;
	}
	if (b->have_pending) {
		dropped = true;
	} else {
		b->pending = *msg;
		b->have_pending = true;
	}
	spin_unlock(&b->rx_lock);
	if (dropped) {
		mutex_lock(&b->lock);
		b->n_dropped++;
		mutex_unlock(&b->lock);
		dev_warn(b->dev, "request 0x%x dropped: one is pending\n",
			 msg->w[1]);
		return;
	}
	schedule_work(&b->work);
}

/* --------------------------------------------------------------- sysfs */

static ssize_t state_show(struct device *dev, struct device_attribute *attr,
			  char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	char st[32];

	mutex_lock(&b->lock);
	psl_boot_state_str(b, st, sizeof(st));
	mutex_unlock(&b->lock);
	return sysfs_emit(buf, "%s\n", st);
}
static DEVICE_ATTR_RO(state);

static ssize_t slot_show(struct device *dev, struct device_attribute *attr,
			 char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%c\n", psl_boot_slot_char(READ_ONCE(b->slot)));
}

static ssize_t slot_store(struct device *dev, struct device_attribute *attr,
			  const char *buf, size_t count)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	unsigned int slot;

	if (sysfs_streq(buf, "a"))
		slot = PSL_BOOT_SLOT_A;
	else if (sysfs_streq(buf, "b"))
		slot = PSL_BOOT_SLOT_B;
	else
		return -EINVAL;
	mutex_lock(&b->lock);
	b->slot = slot;
	b->info.slot = slot;
	mutex_unlock(&b->lock);
	return count;
}
static DEVICE_ATTR_RW(slot);

static ssize_t slot_used_show(struct device *dev,
			      struct device_attribute *attr, char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	int slot = READ_ONCE(b->slot_used);

	if (slot < 0)
		return sysfs_emit(buf, "-\n");
	return sysfs_emit(buf, "%c\n", psl_boot_slot_char(slot));
}
static DEVICE_ATTR_RO(slot_used);

static ssize_t last_error_show(struct device *dev,
			       struct device_attribute *attr, char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	ssize_t n;

	mutex_lock(&b->lock);
	if (b->last_error)
		n = sysfs_emit(buf, "%d %s\n", b->last_error,
			       b->last_what ?: "?");
	else
		n = sysfs_emit(buf, "0\n");
	mutex_unlock(&b->lock);
	return n;
}
static DEVICE_ATTR_RO(last_error);

static ssize_t last_status_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", READ_ONCE(b->last_status));
}
static DEVICE_ATTR_RO(last_status);

static ssize_t stats_show(struct device *dev, struct device_attribute *attr,
			  char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	ssize_t n;

	mutex_lock(&b->lock);
	n = sysfs_emit(buf,
		       "requests=%u dropped=%u unsupported=%u ignored=%u faults=%u reply_failed=%u\n",
		       b->n_requests, b->n_dropped, b->n_unsupported,
		       b->n_ignored, b->n_faults, b->n_reply_fail);
	mutex_unlock(&b->lock);
	return n;
}
static DEVICE_ATTR_RO(stats);

static ssize_t boot_info_show(struct device *dev,
			      struct device_attribute *attr, char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	u8 raw[PSL_BOOT_INFO_SIZE];

	mutex_lock(&b->lock);
	psl_boot_info_pack(&b->info, raw);
	mutex_unlock(&b->lock);
	return sysfs_emit(buf, "%*phN\n", PSL_BOOT_INFO_SIZE, raw);
}
static DEVICE_ATTR_RO(boot_info);

static ssize_t hw_show(struct device *dev, struct device_attribute *attr,
		       char *buf)
{
	struct psl_boot *b = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%s\n", b->hw->name);
}
static DEVICE_ATTR_RO(hw);

/* Starts a session by request; -EBUSY while one is running. */
static int psl_boot_trigger(struct psl_boot *b, unsigned int seconds)
{
	int ret = 0;

	if (psl_vivian_link_down(b->v))
		return -ENODEV;
	mutex_lock(&b->lock);
	if (psl_boot_session_active(b))
		ret = -EBUSY;
	else
		psl_boot_session_start(b, seconds);
	mutex_unlock(&b->lock);
	if (ret)
		return ret;
	psl_boot_uevent(b);
	schedule_work(&b->work);	/* a request may be waiting */
	return 0;
}

static ssize_t boot_store(struct device *dev, struct device_attribute *attr,
			  const char *buf, size_t count)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	unsigned int go, seconds = psl_boot_timeout;
	int n, ret;

	n = sscanf(buf, "%u %u", &go, &seconds);
	if (n < 1 || go != 1 || !seconds || seconds > 3600)
		return -EINVAL;
	ret = psl_boot_trigger(b, seconds);
	return ret ?: count;
}
static DEVICE_ATTR_WO(boot);

/*
 * The cold / warm sequence around a boot (spec 1.2, 1.3): power or reset,
 * the two SPI stages, then the PCIe stage. Every hardware step is a stub
 * (struct psl_vivian_boot_hw_ops): with hw=none the first one fails with
 * -EOPNOTSUPP and nothing else happens.
 */
static ssize_t reset_store(struct device *dev, struct device_attribute *attr,
			   const char *buf, size_t count)
{
	struct psl_boot *b = dev_get_drvdata(dev);
	const struct psl_vivian_boot_hw_ops *hw = b->hw;
	int ret;

	if (sysfs_streq(buf, "cold")) {
		ret = hw->power_off(dev);
		if (!ret)
			ret = hw->power_on(dev);
	} else if (sysfs_streq(buf, "warm")) {
		ret = hw->assert_reset(dev);
		if (!ret)
			ret = hw->deassert_reset(dev);
	} else {
		return -EINVAL;
	}
	if (!ret)
		ret = hw->spi_boot(dev, 0);
	if (!ret)
		ret = hw->spi_boot(dev, 1);
	if (!ret)
		ret = psl_boot_trigger(b, psl_boot_timeout);
	return ret ?: count;
}
static DEVICE_ATTR_WO(reset);

static struct attribute *psl_boot_attrs[] = {
	&dev_attr_state.attr,
	&dev_attr_slot.attr,
	&dev_attr_slot_used.attr,
	&dev_attr_last_error.attr,
	&dev_attr_last_status.attr,
	&dev_attr_stats.attr,
	&dev_attr_boot_info.attr,
	&dev_attr_hw.attr,
	&dev_attr_boot.attr,
	&dev_attr_reset.attr,
	NULL
};

static ssize_t cmdline_append_read(struct file *file, struct kobject *kobj,
				   struct bin_attribute *attr, char *buf,
				   loff_t off, size_t count)
{
	struct psl_boot *b = dev_get_drvdata(kobj_to_dev(kobj));
	ssize_t n;

	mutex_lock(&b->lock);
	n = memory_read_from_buffer(buf, count, &off, b->append,
				    b->append_len);
	mutex_unlock(&b->lock);
	return n;
}

/* A write at offset 0 replaces the text, a write at its end extends it. */
static ssize_t cmdline_append_write(struct file *file, struct kobject *kobj,
				    struct bin_attribute *attr, char *buf,
				    loff_t off, size_t count)
{
	struct psl_boot *b = dev_get_drvdata(kobj_to_dev(kobj));
	ssize_t ret = count;

	mutex_lock(&b->lock);
	if ((off && off != b->append_len) || memchr(buf, 0, count)) {
		ret = -EINVAL;
	} else if (off + count > PSL_BOOT_APPEND_MAX) {
		ret = -EFBIG;
	} else {
		memcpy(b->append + off, buf, count);
		b->append_len = off + count;
	}
	mutex_unlock(&b->lock);
	return ret;
}
static BIN_ATTR_RW(cmdline_append, PSL_BOOT_APPEND_MAX);

static ssize_t cmdline_read(struct file *file, struct kobject *kobj,
			    struct bin_attribute *attr, char *buf, loff_t off,
			    size_t count)
{
	struct psl_boot *b = dev_get_drvdata(kobj_to_dev(kobj));
	size_t len = 0;
	ssize_t n;
	char *s;

	mutex_lock(&b->lock);
	s = psl_boot_cmdline(b, &len);
	mutex_unlock(&b->lock);
	if (!s)
		return -ENOMEM;
	n = memory_read_from_buffer(buf, count, &off, s, len);
	kfree(s);
	return n;
}
static BIN_ATTR_RO(cmdline, 0);

static struct bin_attribute *psl_boot_bin_attrs[] = {
	&bin_attr_cmdline_append,
	&bin_attr_cmdline,
	NULL
};

static const struct attribute_group psl_boot_group = {
	.attrs = psl_boot_attrs,
	.bin_attrs = psl_boot_bin_attrs,
};

/* per-image directories img_<name>/ */
enum psl_boot_img_what {
	PSL_BOOT_IA_VERSION,
	PSL_BOOT_IA_BYTES_SENT,
	PSL_BOOT_IA_REQUESTS,
	PSL_BOOT_IA_STATUS,
	PSL_BOOT_IA_NR
};

struct psl_boot_img_attr {
	struct device_attribute attr;
	u8 img;
	u8 what;
};

static ssize_t psl_boot_img_show(struct device *dev,
				 struct device_attribute *attr, char *buf)
{
	struct psl_boot_img_attr *ia =
		container_of(attr, struct psl_boot_img_attr, attr);
	struct psl_boot *b = dev_get_drvdata(dev);
	struct psl_boot_image *im = &b->img[ia->img];
	ssize_t n;

	mutex_lock(&b->lock);
	switch (ia->what) {
	case PSL_BOOT_IA_VERSION:
		n = sysfs_emit(buf, "%s\n", im->version);
		break;
	case PSL_BOOT_IA_BYTES_SENT:
		n = sysfs_emit(buf, "%llu\n", im->bytes_sent);
		break;
	case PSL_BOOT_IA_REQUESTS:
		n = sysfs_emit(buf, "%u\n", im->requests);
		break;
	default:
		n = sysfs_emit(buf, "%d\n", im->status);
		break;
	}
	mutex_unlock(&b->lock);
	return n;
}

#define PSL_BOOT_IMG_ATTR(_img, _what, _name)				\
	{ .attr = __ATTR(_name, 0444, psl_boot_img_show, NULL),	\
	  .img = (_img), .what = (_what) }

static struct psl_boot_img_attr
psl_boot_img_attrs[PSL_BOOT_NR_IMAGES][PSL_BOOT_IA_NR] = {
	{
		PSL_BOOT_IMG_ATTR(0, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(0, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(0, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(0, PSL_BOOT_IA_STATUS, status),
	},
	{
		PSL_BOOT_IMG_ATTR(1, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(1, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(1, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(1, PSL_BOOT_IA_STATUS, status),
	},
	{
		PSL_BOOT_IMG_ATTR(2, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(2, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(2, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(2, PSL_BOOT_IA_STATUS, status),
	},
	{
		PSL_BOOT_IMG_ATTR(3, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(3, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(3, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(3, PSL_BOOT_IA_STATUS, status),
	},
	{
		PSL_BOOT_IMG_ATTR(4, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(4, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(4, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(4, PSL_BOOT_IA_STATUS, status),
	},
	{
		PSL_BOOT_IMG_ATTR(5, PSL_BOOT_IA_VERSION, version),
		PSL_BOOT_IMG_ATTR(5, PSL_BOOT_IA_BYTES_SENT, bytes_sent),
		PSL_BOOT_IMG_ATTR(5, PSL_BOOT_IA_REQUESTS, requests),
		PSL_BOOT_IMG_ATTR(5, PSL_BOOT_IA_STATUS, status),
	},
};

static struct attribute *
psl_boot_img_ptrs[PSL_BOOT_NR_IMAGES][PSL_BOOT_IA_NR + 1] = {
	{
		&psl_boot_img_attrs[0][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[0][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[0][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[0][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
	{
		&psl_boot_img_attrs[1][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[1][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[1][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[1][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
	{
		&psl_boot_img_attrs[2][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[2][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[2][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[2][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
	{
		&psl_boot_img_attrs[3][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[3][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[3][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[3][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
	{
		&psl_boot_img_attrs[4][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[4][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[4][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[4][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
	{
		&psl_boot_img_attrs[5][PSL_BOOT_IA_VERSION].attr.attr,
		&psl_boot_img_attrs[5][PSL_BOOT_IA_BYTES_SENT].attr.attr,
		&psl_boot_img_attrs[5][PSL_BOOT_IA_REQUESTS].attr.attr,
		&psl_boot_img_attrs[5][PSL_BOOT_IA_STATUS].attr.attr,
		NULL
	},
};

static const struct attribute_group psl_boot_img_groups[PSL_BOOT_NR_IMAGES] = {
	{ .name = "img_sbl", .attrs = psl_boot_img_ptrs[0] },
	{ .name = "img_spl", .attrs = psl_boot_img_ptrs[1] },
	{ .name = "img_c_ddr", .attrs = psl_boot_img_ptrs[2] },
	{ .name = "img_uboot", .attrs = psl_boot_img_ptrs[3] },
	{ .name = "img_kernel", .attrs = psl_boot_img_ptrs[4] },
	{ .name = "img_scp_fw", .attrs = psl_boot_img_ptrs[5] },
};

static const struct attribute_group *psl_boot_groups[] = {
	&psl_boot_group,
	&psl_boot_img_groups[0],
	&psl_boot_img_groups[1],
	&psl_boot_img_groups[2],
	&psl_boot_img_groups[3],
	&psl_boot_img_groups[4],
	&psl_boot_img_groups[5],
	NULL
};

/* ------------------------------------------------------ auxiliary driver */

static int psl_boot_probe(struct auxiliary_device *adev,
			  const struct auxiliary_device_id *id)
{
	struct device *dev = &adev->dev;
	struct psl_liteipc_ctx *ctx;
	struct psl_liteipc *li;
	struct psl_boot *b;
	size_t n;

	li = psl_vivian_get_liteipc(adev);
	if (IS_ERR(li))
		return PTR_ERR(li);	/* -EPROBE_DEFER until it is there */

	b = devm_kzalloc(dev, sizeof(*b), GFP_KERNEL);
	if (!b)
		return -ENOMEM;
	b->append = devm_kzalloc(dev, PSL_BOOT_APPEND_MAX, GFP_KERNEL);
	if (!b->append)
		return -ENOMEM;
	b->dev = dev;
	b->v = psl_vivian_from_adev(adev);
	if (!b->v)
		return -ENODEV;
	mutex_init(&b->lock);
	spin_lock_init(&b->rx_lock);
	INIT_WORK(&b->work, psl_boot_work);
	INIT_DELAYED_WORK(&b->timeout, psl_boot_timeout_work);
	b->state = PSL_BOOT_OFFLINE;
	b->slot_used = -1;
	b->cur_image = -1;
	b->slot = sysfs_streq(psl_boot_slot_param, "b") ? PSL_BOOT_SLOT_B
							 : PSL_BOOT_SLOT_A;
	b->hw = sysfs_streq(psl_boot_hw_param, "simulated") ?
		&psl_boot_hw_simulated : &psl_boot_hw_none;
	psl_boot_info_init(&b->info, b->slot);
	b->info.magic = 0;		/* no boot in progress */
	if (psl_boot_append_param) {
		n = strnlen(psl_boot_append_param, PSL_BOOT_APPEND_MAX);
		memcpy(b->append, psl_boot_append_param, n);
		b->append_len = n;
	}
	auxiliary_set_drvdata(adev, b);

	/* early requests are replayed from inside this call */
	ctx = psl_liteipc_open(li, PSL_BOOT_MSG_ID, psl_boot_rx, b,
			       PSL_LITEIPC_F_REPLAY);
	if (IS_ERR(ctx)) {
		cancel_work_sync(&b->work);
		return dev_err_probe(dev, PTR_ERR(ctx),
				     "no lite_ipc context for 0x%08x\n",
				     PSL_BOOT_MSG_ID);
	}
	b->ctx = ctx;
	WRITE_ONCE(b->ready, true);
	dev_info(dev, "serving 0x%08x: slot %c, autoboot %d, hw %s\n",
		 PSL_BOOT_MSG_ID, psl_boot_slot_char(b->slot),
		 psl_boot_autoboot, b->hw->name);
	schedule_work(&b->work);
	return 0;
}

static void psl_boot_remove(struct auxiliary_device *adev)
{
	struct psl_boot *b = auxiliary_get_drvdata(adev);

	spin_lock(&b->rx_lock);
	b->removing = true;
	spin_unlock(&b->rx_lock);
	psl_liteipc_abort(b->ctx);	/* a reply being sent returns */
	cancel_work_sync(&b->work);
	psl_liteipc_close(b->ctx);	/* no callback after this */
	cancel_work_sync(&b->work);
	cancel_delayed_work_sync(&b->timeout);
}

static const struct auxiliary_device_id psl_boot_aux_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_BOOT_AUX_NAME) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_boot_aux_ids);

static struct auxiliary_driver psl_boot_aux_driver = {
	.probe = psl_boot_probe,
	.remove = psl_boot_remove,
	.id_table = psl_boot_aux_ids,
	.driver = {
		.dev_groups = psl_boot_groups,
	},
};

/*
 * One auxiliary device below every endpoint bound to psl_vivian_pci, added
 * when the endpoint has bound (or at module load) and deleted before the
 * endpoint's driver is removed; both run under the endpoint's device lock.
 * psl_vivian_pci itself knows nothing about this module.
 */
struct psl_boot_link {
	struct list_head node;
	struct device *parent;
	struct auxiliary_device *adev;
	int id;
};

static DEFINE_MUTEX(psl_boot_links_lock);
static LIST_HEAD(psl_boot_links);
static DEFINE_IDA(psl_boot_link_ida);

static struct psl_boot_link *psl_boot_link_find(struct device *parent)
{
	struct psl_boot_link *l;

	list_for_each_entry(l, &psl_boot_links, node)
		if (l->parent == parent)
			return l;
	return NULL;
}

static void psl_boot_link_free(struct psl_boot_link *l)
{
	list_del(&l->node);
	psl_vivian_aux_destroy(l->adev);
	ida_free(&psl_boot_link_ida, l->id);
	kfree(l);
}

static void psl_boot_link_add(struct device *parent)
{
	struct psl_vivian *v = psl_vivian_from_dev(parent);
	struct psl_boot_link *l;

	/* only the endpoint itself, not a device below it */
	if (!v || &psl_vivian_pdev(v)->dev != parent)
		return;
	mutex_lock(&psl_boot_links_lock);
	if (psl_boot_link_find(parent))
		goto unlock;
	l = kzalloc(sizeof(*l), GFP_KERNEL);
	if (!l)
		goto unlock;
	l->parent = parent;
	l->id = ida_alloc(&psl_boot_link_ida, GFP_KERNEL);
	if (l->id < 0)
		goto err_free;
	l->adev = psl_vivian_aux_create(parent, PSL_BOOT_AUX_NAME, l->id);
	if (IS_ERR(l->adev)) {
		dev_err(parent, "no %s auxiliary device: %pe\n",
			PSL_BOOT_AUX_NAME, l->adev);
		goto err_ida;
	}
	list_add_tail(&l->node, &psl_boot_links);
	goto unlock;
err_ida:
	ida_free(&psl_boot_link_ida, l->id);
err_free:
	kfree(l);
unlock:
	mutex_unlock(&psl_boot_links_lock);
}

static void psl_boot_link_del(struct device *parent)
{
	struct psl_boot_link *l;

	mutex_lock(&psl_boot_links_lock);
	l = psl_boot_link_find(parent);
	if (l)
		psl_boot_link_free(l);
	mutex_unlock(&psl_boot_links_lock);
}

static int psl_boot_pci_event(struct notifier_block *nb, unsigned long action,
			      void *data)
{
	switch (action) {
	case BUS_NOTIFY_BOUND_DRIVER:
		psl_boot_link_add(data);
		break;
	case BUS_NOTIFY_UNBIND_DRIVER:
		psl_boot_link_del(data);
		break;
	}
	return NOTIFY_DONE;
}

static struct notifier_block psl_boot_pci_nb = {
	.notifier_call = psl_boot_pci_event,
};

static int __init psl_boot_init(void)
{
	struct pci_dev *pdev = NULL;
	int ret;

	ret = auxiliary_driver_register(&psl_boot_aux_driver);
	if (ret)
		return ret;
	ret = bus_register_notifier(&pci_bus_type, &psl_boot_pci_nb);
	if (ret) {
		auxiliary_driver_unregister(&psl_boot_aux_driver);
		return ret;
	}
	for_each_pci_dev(pdev) {
		device_lock(&pdev->dev);
		psl_boot_link_add(&pdev->dev);
		device_unlock(&pdev->dev);
	}
	return 0;
}
module_init(psl_boot_init);

static void __exit psl_boot_exit(void)
{
	struct psl_boot_link *l, *tmp;

	bus_unregister_notifier(&pci_bus_type, &psl_boot_pci_nb);
	mutex_lock(&psl_boot_links_lock);
	list_for_each_entry_safe(l, tmp, &psl_boot_links, node)
		psl_boot_link_free(l);
	mutex_unlock(&psl_boot_links_lock);
	auxiliary_driver_unregister(&psl_boot_aux_driver);
	ida_destroy(&psl_boot_link_ida);
}
module_exit(psl_boot_exit);

MODULE_DESCRIPTION("Vivian co-processor boot over PCIe, AP side (clean-room, stage B)");
MODULE_FIRMWARE("vivian/uboot_a.img");
MODULE_FIRMWARE("vivian/kernel_a.img");
MODULE_FIRMWARE("vivian/scp_fw_a.img");
MODULE_FIRMWARE("vivian/uboot_b.img");
MODULE_FIRMWARE("vivian/kernel_b.img");
MODULE_FIRMWARE("vivian/scp_fw_b.img");
MODULE_LICENSE("GPL");
