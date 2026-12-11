// SPDX-License-Identifier: GPL-2.0
/*
 * psl_auxtest - stage B check of the auxiliary bus on the test kernel.
 *
 * Creates the binding shape the stage B drivers use ("parent device + auxiliary
 * devices + auxiliary drivers"): a platform device as parent, one auxiliary
 * device "psl_auxtest.dev.0" below it, and an auxiliary driver that matches
 * "psl_auxtest.dev". Probe/remove are logged and counted; the counters are
 * module parameters (read-only in sysfs) so a payload can check them:
 *   /sys/module/psl_auxtest/parameters/probed   1 after a successful bind
 *   /sys/bus/auxiliary/devices/psl_auxtest.dev.0/driver -> psl_auxtest.dev
 * Imports only auxiliary_device_init, __auxiliary_device_add,
 * __auxiliary_driver_register, auxiliary_driver_unregister plus generic driver
 * core symbols, all importable by unsigned modules on the stock GKI.
 */
#include <linux/auxiliary_bus.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/slab.h>

static int probed;
module_param(probed, int, 0444);
MODULE_PARM_DESC(probed, "number of successful auxiliary probes");

static int removed;
module_param(removed, int, 0444);
MODULE_PARM_DESC(removed, "number of auxiliary removes");

static struct platform_device *parent;
static struct auxiliary_device *adev;

static int psl_auxtest_probe(struct auxiliary_device *a,
			     const struct auxiliary_device_id *id)
{
	probed++;
	dev_info(&a->dev, "probe: matched %s (parent %s)\n", id->name,
		 dev_name(a->dev.parent));
	return 0;
}

static void psl_auxtest_remove(struct auxiliary_device *a)
{
	removed++;
	dev_info(&a->dev, "remove\n");
}

static const struct auxiliary_device_id psl_auxtest_ids[] = {
	{ .name = "psl_auxtest.dev" },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, psl_auxtest_ids);

static struct auxiliary_driver psl_auxtest_driver = {
	.probe = psl_auxtest_probe,
	.remove = psl_auxtest_remove,
	.id_table = psl_auxtest_ids,
};

static void psl_auxtest_release(struct device *dev)
{
	kfree(to_auxiliary_dev(dev));
}

static int __init psl_auxtest_init(void)
{
	int ret;

	parent = platform_device_register_simple("psl_auxtest_parent", -1, NULL, 0);
	if (IS_ERR(parent))
		return PTR_ERR(parent);

	ret = auxiliary_driver_register(&psl_auxtest_driver);
	if (ret)
		goto err_parent;

	adev = kzalloc(sizeof(*adev), GFP_KERNEL);
	if (!adev) {
		ret = -ENOMEM;
		goto err_drv;
	}
	adev->name = "dev";
	adev->id = 0;
	adev->dev.parent = &parent->dev;
	adev->dev.release = psl_auxtest_release;

	ret = auxiliary_device_init(adev);
	if (ret) {
		kfree(adev);
		goto err_drv;
	}
	ret = auxiliary_device_add(adev);
	if (ret) {
		auxiliary_device_uninit(adev);
		goto err_drv;
	}
	pr_info("psl_auxtest: %s added, probed=%d\n", dev_name(&adev->dev), probed);
	return 0;

err_drv:
	auxiliary_driver_unregister(&psl_auxtest_driver);
err_parent:
	platform_device_unregister(parent);
	return ret;
}
module_init(psl_auxtest_init);

static void __exit psl_auxtest_exit(void)
{
	auxiliary_device_delete(adev);
	auxiliary_device_uninit(adev);
	auxiliary_driver_unregister(&psl_auxtest_driver);
	platform_device_unregister(parent);
	pr_info("psl_auxtest: unloaded, probed=%d removed=%d\n", probed, removed);
}
module_exit(psl_auxtest_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("stage B: auxiliary bus check (parent + auxiliary device + auxiliary driver)");
