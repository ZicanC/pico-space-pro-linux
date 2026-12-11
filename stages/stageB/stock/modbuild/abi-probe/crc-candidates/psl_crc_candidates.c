// SPDX-License-Identifier: GPL-2.0
/*
 * CRC candidates: find the prototypes that reproduce the CRCs the stock modules recorded
 * for the qcom_ipc_logging / pci-msm-drv exports (gendwarfksyms hashes the DWARF type
 * expansion including parameter and member names, not the symbol name).
 */
#include <linux/completion.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/pci.h>
#include <linux/types.h>

#define CAND(n, ret, args, body) ret psl_cand_##n args; ret psl_cand_##n args { body } EXPORT_SYMBOL(psl_cand_##n);

/* ipc_log_context_create: stock 0x946a038b */
CAND(c1, void *, (int max_num_pages, const char *modname, uint16_t user_version), return NULL;)
CAND(c2, void *, (int max_num_pages, const char *modname, uint32_t user_version), return NULL;)
CAND(c3, void *, (int max_num_pages, const char *mod_name, uint16_t user_version), return NULL;)
CAND(c4, void *, (int max_num_pages, const char *modname, uint32_t feature_version), return NULL;)
CAND(c5, void *, (int max_num_pages, const char *modname, u32 feature_version), return NULL;)
CAND(c6, void *, (int max_num_pages, const char *modname, uint16_t feature_version), return NULL;)
CAND(c7, void *, (int max_num_pages, const char *mod_name, uint32_t feature_version), return NULL;)
CAND(c8, void *, (int max_num_pages, const char *mod_name, u32 feature_version), return NULL;)
CAND(c9, void *, (int max_num_pages, const char *mod_name, uint16_t feature_version), return NULL;)
CAND(c10, void *, (int max_num_pages, const char *mod_name, u16 user_version), return NULL;)
CAND(c11, void *, (int max_num_pages, const char *modname, unsigned int feature_version), return NULL;)
CAND(c12, void *, (int max_num_pages, const char *mod_name, unsigned int feature_version), return NULL;)
CAND(c13, void *, (int max_num_pages, const char *mod_name, int feature_version), return NULL;)
CAND(c14, void *, (int max_num_pages, const char *mod_name, uint32_t user_version), return NULL;)
/* ipc_log_context_destroy: stock 0x059e503c */
CAND(d1, int, (void *ctxt), return 0;)
CAND(d2, int, (void *ilctxt), return 0;)

/* msm_pcie_*: public include/linux/msm_pcie.h definitions */
enum msm_pcie_config {
	MSM_PCIE_CONFIG_INVALID = 0,
	MSM_PCIE_CONFIG_NO_CFG_RESTORE = 0x1,
	MSM_PCIE_CONFIG_LINKDOWN = 0x2,
	MSM_PCIE_CONFIG_NO_RECOVERY = 0x4,
	MSM_PCIE_CONFIG_NO_L1SS_TO = 0x8,
	MSM_PCIE_CONFIG_NO_DRV_PC = 0x10,
	MSM_PCIE_CONFIG_FORCE_PC = 0x20,
};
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
/* pm_control: stock 0x5df79c99 */
CAND(p1, int, (enum msm_pcie_pm_opt pm_opt, u32 busnr, void *user, void *data, u32 options), return 0;)
/* register/deregister_event: stock 0x7eabc06f */
CAND(r1, int, (struct msm_pcie_register_event *reg), return 0;)
/* remove_ep / rescan_ep: stock 0x5c0037fa */
CAND(e1, int, (u32 rc_idx, u32 dev_id), return 0;)
CAND(e2, int, (u32 rc_idx), return 0;)
CAND(e3, int, (u32 rc_idx, u32 bdf), return 0;)
CAND(e4, int, (u32 rc_index, u32 dev_id), return 0;)
/* config_access: stock 0x3b0f26fa */
CAND(a1, void, (u32 rc_idx, u32 dev_id, bool allow), )
CAND(a2, int, (u32 rc_idx, u32 dev_id, bool allow), return 0;)
CAND(a3, void, (struct pci_dev *dev, bool allow), )
CAND(a4, int, (struct pci_dev *dev, bool allow), return 0;)
/* get_link_status: stock 0xdac9fc43 */
CAND(g1, int, (struct pci_dev *dev, bool *link_up), return 0;)
CAND(g2, int, (struct pci_dev *pci_dev), return 0;)
CAND(g3, int, (struct pci_dev *dev), return 0;)
CAND(g4, bool, (struct pci_dev *dev), return 0;)
/* err_handler_unregister: stock 0x5c54a68b */
CAND(u1, void, (struct pci_dev *dev), )
CAND(u2, int, (struct pci_dev *dev), return 0;)
CAND(u3, void, (struct pci_dev *pdev), )

MODULE_LICENSE("GPL");
