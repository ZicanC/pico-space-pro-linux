// SPDX-License-Identifier: GPL-2.0
/*
 * psl_ipc_logging_stub - stand-in for the three exports of Qualcomm's qcom_ipc_logging that the
 * stock copro_pcie module imports.  The real module cannot load on the stock kernel in QEMU
 * (its minidump/Gunyah dependency chain fails), so copro_pcie would be refused with
 * "Unknown symbol ipc_log_*".
 *
 * Contract (from the callers' point of view):
 *   ipc_log_context_create()  returns a non-NULL opaque context (callers only pass it back)
 *   ipc_log_string()          may be called in hard/soft IRQ context; does nothing unless the
 *                             module parameter "echo" is set, then prints the message
 *   ipc_log_context_destroy() returns 0
 *
 * Prototypes follow Qualcomm's public include/linux/ipc_logging.h (parameter names as in the
 * public ipc_logging.c definitions).  The exports must carry the CRCs that the stock
 * importers recorded; build with stock/modbuild/build-ext-module.sh --stock-crc, which keeps
 * a natural CRC that already matches and replaces one that does not.
 */
#include <linux/atomic.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/printk.h>
#include <linux/types.h>

/*
 * Parameter names matter: the gendwarfksyms CRC includes them.  With these exact spellings
 * all three natural CRCs equal the ones recorded by the stock importers (see the build log).
 */
void *ipc_log_context_create(int max_num_pages, const char *mod_name, uint32_t feature_version);
int ipc_log_context_destroy(void *ctxt);
int ipc_log_string(void *ilctxt, const char *fmt, ...);

#define PSL_IPC_MAX_CTX 32

struct psl_ipc_ctx {
	char name[32];
	int max_num_pages;
	bool used;
};

static struct psl_ipc_ctx psl_ctx[PSL_IPC_MAX_CTX];
static struct psl_ipc_ctx psl_ctx_overflow = { .name = "overflow", .used = true };
static DEFINE_SPINLOCK(psl_ctx_lock);
static atomic_t psl_nstrings = ATOMIC_INIT(0);

static bool echo;
module_param(echo, bool, 0644);
MODULE_PARM_DESC(echo, "print every ipc_log_string() message with pr_info");

void *ipc_log_context_create(int max_num_pages, const char *mod_name, uint32_t feature_version)
{
	struct psl_ipc_ctx *c = &psl_ctx_overflow;
	unsigned long flags;
	int i;

	spin_lock_irqsave(&psl_ctx_lock, flags);
	for (i = 0; i < PSL_IPC_MAX_CTX; i++) {
		if (!psl_ctx[i].used) {
			c = &psl_ctx[i];
			c->used = true;
			c->max_num_pages = max_num_pages;
			strscpy(c->name, mod_name ? mod_name : "?", sizeof(c->name));
			break;
		}
	}
	spin_unlock_irqrestore(&psl_ctx_lock, flags);
	pr_info("context \"%s\" (%d pages, version %u) -> %s\n", mod_name ? mod_name : "?",
		max_num_pages, feature_version, c == &psl_ctx_overflow ? "shared overflow context" : "ok");
	return c;
}
EXPORT_SYMBOL(ipc_log_context_create);

int ipc_log_context_destroy(void *ctxt)
{
	struct psl_ipc_ctx *c = ctxt;
	unsigned long flags;

	if (c && c != &psl_ctx_overflow) {
		spin_lock_irqsave(&psl_ctx_lock, flags);
		c->used = false;
		spin_unlock_irqrestore(&psl_ctx_lock, flags);
	}
	return 0;
}
EXPORT_SYMBOL(ipc_log_context_destroy);

int ipc_log_string(void *ilctxt, const char *fmt, ...)
{
	struct psl_ipc_ctx *c = ilctxt;
	struct va_format vaf;
	va_list args;

	atomic_inc(&psl_nstrings);
	if (!echo || !fmt)
		return 0;
	va_start(args, fmt);
	vaf.fmt = fmt;
	vaf.va = &args;
	pr_info("[%s] %pV\n", c ? c->name : "?", &vaf);
	va_end(args);
	return 0;
}
EXPORT_SYMBOL(ipc_log_string);

static int __init psl_ipc_logging_stub_init(void)
{
	pr_info("loaded (ipc_log_* stand-in)\n");
	return 0;
}

static void __exit psl_ipc_logging_stub_exit(void)
{
	pr_info("unloaded after %d ipc_log_string() calls\n", atomic_read(&psl_nstrings));
}

module_init(psl_ipc_logging_stub_init);
module_exit(psl_ipc_logging_stub_exit);

MODULE_DESCRIPTION("Stand-in for the qcom_ipc_logging exports used by copro_pcie (no-op)");
MODULE_LICENSE("GPL");
