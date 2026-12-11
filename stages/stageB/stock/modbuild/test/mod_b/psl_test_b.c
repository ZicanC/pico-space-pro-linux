// SPDX-License-Identifier: GPL-2.0
/*
 * psl_test_b - module B of the out-of-tree module build smoke test.
 *
 * Imports module A's symbols (a GPL function, a function returning an ops table, exported
 * data, a namespaced symbol, notifier registration), calls A through function pointers
 * (module -> module indirect calls, kCFI-checked in this module), subscribes to A's notifier
 * chain (A -> B indirect call) and creates the "psl-test" platform device so that A's
 * platform driver probes.
 */
#include <linux/err.h>
#include <linux/module.h>
#include <linux/notifier.h>
#include <linux/platform_device.h>
#include <linux/string.h>

#include "psl_test_kapi.h"

static struct platform_device *psl_pdev;
static const struct psl_test_ops *psl_ops;
static unsigned long psl_last_event;

static int psl_b_notify(struct notifier_block *nb, unsigned long event, void *data)
{
	if (!data)
		return NOTIFY_BAD;
	psl_last_event = event;
	/* B -> A through a function pointer obtained from A */
	psl_ops->count_peer_call();
	pr_info("notifier: event 0x%lx\n", event);
	return NOTIFY_OK;
}

static struct notifier_block psl_b_nb = {
	.notifier_call = psl_b_notify,
};

static int __init psl_test_b_init(void)
{
	int sum, prod, magic, ret;
	const char *name;

	sum = psl_test_a_add(40, 2);
	psl_ops = psl_test_a_get_ops();
	prod = psl_ops->mul(6, 7);
	name = psl_ops->name();
	psl_ops->count_peer_call();
	magic = psl_test_a_ns_magic();
	pr_info("A says: add(40,2)=%d mul(6,7)=%d name=%s banner=\"%s\" ns_magic=0x%x\n",
		sum, prod, name, psl_test_a_banner, magic);
	if (sum != 42 || prod != 42 || strcmp(name, "psl_test_a") || magic != 0x50534c ||
	    strcmp(psl_test_a_banner, "psl_test_a exported data")) {
		pr_err("unexpected answers from module A\n");
		return -EINVAL;
	}

	ret = psl_test_a_register_notifier(&psl_b_nb);
	if (ret)
		return ret;

	psl_pdev = platform_device_register_simple("psl-test", PLATFORM_DEVID_NONE, NULL, 0);
	if (IS_ERR(psl_pdev)) {
		ret = PTR_ERR(psl_pdev);
		psl_test_a_unregister_notifier(&psl_b_nb);
		return ret;
	}
	pr_info("platform device %s registered, bound to driver: %s\n", dev_name(&psl_pdev->dev),
		psl_pdev->dev.driver ? psl_pdev->dev.driver->name : "(none)");
	return 0;
}

static void __exit psl_test_b_exit(void)
{
	platform_device_unregister(psl_pdev);
	psl_test_a_unregister_notifier(&psl_b_nb);
	pr_info("exit (last notifier event 0x%lx)\n", psl_last_event);
}

module_init(psl_test_b_init);
module_exit(psl_test_b_exit);

MODULE_IMPORT_NS(PSL_TEST);
MODULE_DESCRIPTION("Out-of-tree module build smoke test, module B (consumer)");
MODULE_LICENSE("GPL");
