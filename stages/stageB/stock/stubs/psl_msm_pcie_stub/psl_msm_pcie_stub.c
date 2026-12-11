// SPDX-License-Identifier: GPL-2.0
/*
 * psl_msm_pcie_stub - stand-in for the ten msm_pcie_* exports of Qualcomm's pci-msm-drv that
 * the stock copro_pcie module imports.  The real pci-msm-drv cannot load on the stock kernel
 * in QEMU (glink/rproc/clock dependencies fail) and could not drive an endpoint behind QEMU's
 * generic ECAM host bridge anyway; copro_pcie only needs these calls to succeed.
 *
 * Behaviour (docs/p0-dep-copro_pcie.md section 6):
 *   msm_pcie_register_event()         0, registration remembered (events can be injected
 *                                     through debugfs psl_msm_pcie_stub/inject_event)
 *   msm_pcie_deregister_event()       0, registration forgotten
 *   msm_pcie_pm_control()             0 (suspend/resume of the link are no-ops)
 *   msm_pcie_err_handler_register()   0, stores the device in the handler like the real one
 *   msm_pcie_err_handler_unregister() forgets the handler
 *   msm_pcie_config_access()          no-op
 *   msm_pcie_get_link_status()        0, *link_up = true
 *   msm_pcie_do_recovery()            PCI_ERS_RESULT_RECOVERED, nothing done
 *   msm_pcie_remove_ep()/rescan_ep()  0, nothing done (logged)
 *
 * The first three prototypes and the notify/register structures are those of Qualcomm's
 * public include/linux/msm_pcie.h; the other seven are private extensions of the stock
 * pci-msm-drv whose prototypes were inferred from the call sites in copro_pcie.  The
 * gendwarfksyms CRC of a prototype depends on every name in its type expansion, which cannot
 * be reproduced for private types: build with stock/modbuild/build-ext-module.sh --stock-crc
 * so that the exports carry the CRCs the stock importers recorded.
 */
#include <linux/completion.h>
#include <linux/debugfs.h>
#include <linux/kernel.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/pci.h>
#include <linux/seq_file.h>
#include <linux/types.h>
#include <linux/uaccess.h>

/* ---- public msm_pcie.h definitions */
enum msm_pcie_pm_opt {
	MSM_PCIE_DRV_SUSPEND = 1,
	MSM_PCIE_SUSPEND = 2,
	MSM_PCIE_RESUME = 4,
	MSM_PCIE_DISABLE_PC = 8,
	MSM_PCIE_ENABLE_PC = 0x10,
	MSM_PCIE_HANDLE_LINKDOWN = 0x20,
	MSM_PCIE_DRV_PC_CTRL = 0x40,
};

enum msm_pcie_event {
	MSM_PCIE_EVENT_INVALID = 0,
	MSM_PCIE_EVENT_LINKDOWN = 0x1,
	MSM_PCIE_EVENT_LINKUP = 0x2,
	MSM_PCIE_EVENT_WAKEUP = 0x4,
	MSM_PCIE_EVENT_L1SS_TIMEOUT = 0x8,
	MSM_PCIE_EVENT_DRV_CONNECT = 0x10,
	MSM_PCIE_EVENT_DRV_DISCONNECT = 0x20,
	MSM_PCIE_EVENT_LINK_RECOVER = 0x40,
};

enum msm_pcie_trigger {
	MSM_PCIE_TRIGGER_CALLBACK,
	MSM_PCIE_TRIGGER_COMPLETION,
};

struct msm_pcie_notify {
	enum msm_pcie_event event;
	void *user;
	void *data;
	u32 options;
};

struct msm_pcie_register_event {
	struct list_head node;
	u32 events;
	void *user;
	enum msm_pcie_trigger mode;
	void (*callback)(struct msm_pcie_notify *notify);
	struct msm_pcie_notify notify;
	struct completion *completion;
	u32 options;
};

/*
 * ---- private error-handler registration of the stock pci-msm-drv (0x38 bytes; layout
 * inferred from copro_pcie, see docs/p0-dep-copro_pcie.md section 6)
 */
struct msm_pcie_err_handler {
	struct list_head node;
	struct pci_dev *dev;		/* written by msm_pcie_err_handler_register() */
	pci_ers_result_t (*error_detected)(struct pci_dev *dev, u32 state);
	pci_ers_result_t (*mmio_enabled)(struct pci_dev *dev);
	pci_ers_result_t (*slot_reset)(struct pci_dev *dev);
	void (*resume)(struct pci_dev *dev);
};
static_assert(sizeof(struct msm_pcie_register_event) == 0x60);
static_assert(offsetof(struct msm_pcie_register_event, options) == 0x58);
static_assert(sizeof(struct msm_pcie_err_handler) == 0x38);

int msm_pcie_register_event(struct msm_pcie_register_event *reg);
int msm_pcie_deregister_event(struct msm_pcie_register_event *reg);
int msm_pcie_pm_control(enum msm_pcie_pm_opt pm_opt, u32 busnr, void *user, void *data,
			u32 options);
int msm_pcie_err_handler_register(struct pci_dev *dev, struct msm_pcie_err_handler *handler);
void msm_pcie_err_handler_unregister(struct pci_dev *dev);
void msm_pcie_config_access(u32 rc_idx, u32 dev_id, bool allow);
int msm_pcie_get_link_status(struct pci_dev *dev, bool *link_up);
pci_ers_result_t msm_pcie_do_recovery(struct pci_dev *dev, u32 state,
				      pci_ers_result_t (*reset_subordinates)(struct pci_dev *dev));
int msm_pcie_remove_ep(u32 rc_idx, u32 dev_id);
int msm_pcie_rescan_ep(u32 rc_idx, u32 dev_id);

/* ---- state: registrations, for debugfs listing and event injection */
#define PSL_MAX_REG 8

static DEFINE_MUTEX(psl_lock);
static struct msm_pcie_register_event *psl_regs[PSL_MAX_REG];
static struct msm_pcie_err_handler *psl_errh[PSL_MAX_REG];
static struct dentry *psl_dbg;

int msm_pcie_register_event(struct msm_pcie_register_event *reg)
{
	int i, ret = -ENOSPC;

	if (!reg)
		return -EINVAL;
	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++) {
		if (!psl_regs[i] || psl_regs[i] == reg) {
			psl_regs[i] = reg;
			ret = 0;
			break;
		}
	}
	mutex_unlock(&psl_lock);
	pr_info("register_event: events 0x%x mode %d options 0x%x -> %d\n", reg->events,
		reg->mode, reg->options, ret);
	return ret;
}
EXPORT_SYMBOL(msm_pcie_register_event);

int msm_pcie_deregister_event(struct msm_pcie_register_event *reg)
{
	int i;

	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++)
		if (psl_regs[i] == reg)
			psl_regs[i] = NULL;
	mutex_unlock(&psl_lock);
	pr_info("deregister_event\n");
	return 0;
}
EXPORT_SYMBOL(msm_pcie_deregister_event);

int msm_pcie_pm_control(enum msm_pcie_pm_opt pm_opt, u32 busnr, void *user, void *data,
			u32 options)
{
	pr_info("pm_control: opt 0x%x bus %u options 0x%x -> 0 (no-op)\n", pm_opt, busnr, options);
	return 0;
}
EXPORT_SYMBOL(msm_pcie_pm_control);

int msm_pcie_err_handler_register(struct pci_dev *dev, struct msm_pcie_err_handler *handler)
{
	int i, ret = -ENOSPC;

	if (!dev || !handler)
		return -EINVAL;
	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++) {
		if (!psl_errh[i] || psl_errh[i] == handler) {
			handler->dev = dev;
			psl_errh[i] = handler;
			ret = 0;
			break;
		}
	}
	mutex_unlock(&psl_lock);
	pr_info("err_handler_register: %s -> %d\n", pci_name(dev), ret);
	return ret;
}
EXPORT_SYMBOL(msm_pcie_err_handler_register);

void msm_pcie_err_handler_unregister(struct pci_dev *dev)
{
	int i;

	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++)
		if (psl_errh[i] && psl_errh[i]->dev == dev)
			psl_errh[i] = NULL;
	mutex_unlock(&psl_lock);
	pr_info("err_handler_unregister\n");
}
EXPORT_SYMBOL(msm_pcie_err_handler_unregister);

void msm_pcie_config_access(u32 rc_idx, u32 dev_id, bool allow)
{
	pr_info("config_access: rc %u dev 0x%x allow %d (no-op)\n", rc_idx, dev_id, allow);
}
EXPORT_SYMBOL(msm_pcie_config_access);

int msm_pcie_get_link_status(struct pci_dev *dev, bool *link_up)
{
	if (link_up)
		*link_up = true;
	return 0;
}
EXPORT_SYMBOL(msm_pcie_get_link_status);

pci_ers_result_t msm_pcie_do_recovery(struct pci_dev *dev, u32 state,
				      pci_ers_result_t (*reset_subordinates)(struct pci_dev *dev))
{
	pr_info("do_recovery: state 0x%x (no-op)\n", state);
	return PCI_ERS_RESULT_RECOVERED;
}
EXPORT_SYMBOL(msm_pcie_do_recovery);

int msm_pcie_remove_ep(u32 rc_idx, u32 dev_id)
{
	pr_info("remove_ep: rc %u dev 0x%x (no-op)\n", rc_idx, dev_id);
	return 0;
}
EXPORT_SYMBOL(msm_pcie_remove_ep);

int msm_pcie_rescan_ep(u32 rc_idx, u32 dev_id)
{
	pr_info("rescan_ep: rc %u dev 0x%x (no-op)\n", rc_idx, dev_id);
	return 0;
}
EXPORT_SYMBOL(msm_pcie_rescan_ep);

/* ---- debugfs: list registrations, inject an event into the registered callbacks */
static int psl_regs_show(struct seq_file *s, void *unused)
{
	int i;

	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++)
		if (psl_regs[i])
			seq_printf(s, "event-reg %d: events 0x%x mode %d options 0x%x callback %ps\n", i,
				   psl_regs[i]->events, psl_regs[i]->mode, psl_regs[i]->options,
				   psl_regs[i]->callback);
	for (i = 0; i < PSL_MAX_REG; i++)
		if (psl_errh[i])
			seq_printf(s, "err-handler %d: dev %s\n", i, pci_name(psl_errh[i]->dev));
	mutex_unlock(&psl_lock);
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(psl_regs);

static ssize_t psl_inject_write(struct file *file, const char __user *ubuf, size_t len,
				loff_t *ppos)
{
	struct msm_pcie_register_event *reg;
	unsigned int event;
	int i, ret, n = 0;

	ret = kstrtouint_from_user(ubuf, len, 0, &event);
	if (ret)
		return ret;
	mutex_lock(&psl_lock);
	for (i = 0; i < PSL_MAX_REG; i++) {
		reg = psl_regs[i];
		if (!reg || !(reg->events & event))
			continue;
		reg->notify.event = event;
		reg->notify.user = reg->user;
		reg->notify.data = NULL;
		reg->notify.options = 0;
		if (reg->mode == MSM_PCIE_TRIGGER_CALLBACK && reg->callback)
			reg->callback(&reg->notify);
		else if (reg->mode == MSM_PCIE_TRIGGER_COMPLETION && reg->completion)
			complete(reg->completion);
		n++;
	}
	mutex_unlock(&psl_lock);
	pr_info("inject_event 0x%x: delivered to %d registration(s)\n", event, n);
	return len;
}

static const struct file_operations psl_inject_fops = {
	.owner = THIS_MODULE,
	.write = psl_inject_write,
	.llseek = noop_llseek,
};

static int __init psl_msm_pcie_stub_init(void)
{
	psl_dbg = debugfs_create_dir("psl_msm_pcie_stub", NULL);
	debugfs_create_file("registrations", 0444, psl_dbg, NULL, &psl_regs_fops);
	debugfs_create_file("inject_event", 0200, psl_dbg, NULL, &psl_inject_fops);
	pr_info("loaded (msm_pcie_* stand-in)\n");
	return 0;
}

static void __exit psl_msm_pcie_stub_exit(void)
{
	debugfs_remove_recursive(psl_dbg);
	pr_info("unloaded\n");
}

module_init(psl_msm_pcie_stub_init);
module_exit(psl_msm_pcie_stub_exit);

MODULE_DESCRIPTION("Stand-in for the pci-msm-drv exports used by copro_pcie");
MODULE_LICENSE("GPL");
