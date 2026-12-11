// SPDX-License-Identifier: GPL-2.0
/*
 * psl_liteipc (TEST DOUBLE) - stands in for B2b in the psl_litequeue unit
 * tests (drivers/psl_litequeue/test/). Same module name, exports and
 * provider slot as the real psl_liteipc (include/psl_liteipc.h), so
 * psl_litequeue.ko loads against it unchanged. Never part of a P3 stack.
 *
 * It plays Vivian's side of the LiteQueue AP instance command
 * (docs/device-spec.md 13.3): every send is counted (parameter nsends)
 * and recorded (last_req), then answered after reply_ms on a work item
 * (process context, like the real B2b) according to lq_reply:
 *   ok        {0x22231308, 0, 0, 0, 0x10000021}   (device model default)
 *   fail      word 4 = 0x20000021 (result code 2)
 *   badtype   word 4 = 0x10000022 (not a reply)
 *   badid     word 0 = 0x22231309
 *   short     4 words
 *   none      no reply
 *   sendfail  psl_liteipc_send() returns -ETIMEDOUT
 */
#include <linux/auxiliary_bus.h>
#include <linux/module.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/workqueue.h>

#include "psl_compat.h"
#include "psl_vivian.h"
#include "psl_liteipc.h"

static char *lq_reply = "ok";
module_param(lq_reply, charp, 0444);
MODULE_PARM_DESC(lq_reply, "ok|fail|badtype|badid|short|none|sendfail");
static unsigned int reply_ms = 5;
module_param(reply_ms, uint, 0444);
static unsigned int nsends;
module_param(nsends, uint, 0444);
static unsigned int last_req[PSL_IPC_WORDS];
static unsigned int last_req_n = PSL_IPC_WORDS;
module_param_array(last_req, uint, &last_req_n, 0444);

struct psl_liteipc {
	struct auxiliary_device *adev;
	struct psl_vivian *v;
};

struct psl_liteipc_ctx {
	struct psl_liteipc *li;
	u32 msg_id;
	psl_liteipc_rx_fn cb;
	void *priv;
	struct delayed_work reply;
};

static void mock_reply_work(struct work_struct *work)
{
	struct psl_liteipc_ctx *ctx = container_of(to_delayed_work(work),
						   struct psl_liteipc_ctx, reply);
	struct psl_ipc_msg m = { .n = 5, .w = { ctx->msg_id, 0, 0, 0, 0x10000021 } };

	if (!strcmp(lq_reply, "fail"))
		m.w[4] = 0x20000021;
	else if (!strcmp(lq_reply, "badtype"))
		m.w[4] = 0x10000022;
	else if (!strcmp(lq_reply, "badid"))
		m.w[0] = ctx->msg_id + 1;
	else if (!strcmp(lq_reply, "short"))
		m.n = 4;
	if (ctx->cb)
		ctx->cb(ctx->priv, &m);
}

struct psl_liteipc_ctx *psl_liteipc_open(struct psl_liteipc *li, u32 msg_id,
					 psl_liteipc_rx_fn cb, void *priv,
					 unsigned int flags)
{
	struct psl_liteipc_ctx *ctx;

	if (!li)
		return ERR_PTR(-ENODEV);
	if (PSL_MSGID_TX_DOM(msg_id) == 0 || PSL_MSGID_TX_DOM(msg_id) >= PSL_IPC_NR_DOMS ||
	    PSL_MSGID_TX_CHAN(msg_id) >= PSL_IPC_MAX_CHANS ||
	    PSL_MSGID_RX_CHAN(msg_id) >= PSL_IPC_MAX_CHANS)
		return ERR_PTR(-EINVAL);
	ctx = kzalloc(sizeof(*ctx), GFP_KERNEL);
	if (!ctx)
		return ERR_PTR(-ENOMEM);
	ctx->li = li;
	ctx->msg_id = msg_id;
	ctx->cb = cb;
	ctx->priv = priv;
	INIT_DELAYED_WORK(&ctx->reply, mock_reply_work);
	dev_info(&li->adev->dev, "mock: open msg_id %#x\n", msg_id);
	return ctx;
}
EXPORT_SYMBOL_GPL(psl_liteipc_open);

void psl_liteipc_close(struct psl_liteipc_ctx *ctx)
{
	if (!ctx)
		return;
	cancel_delayed_work_sync(&ctx->reply);
	dev_info(&ctx->li->adev->dev, "mock: close msg_id %#x\n", ctx->msg_id);
	kfree(ctx);
}
EXPORT_SYMBOL_GPL(psl_liteipc_close);

int psl_liteipc_send(struct psl_liteipc_ctx *ctx, const u32 *words,
		     unsigned int n, unsigned int timeout_ms)
{
	unsigned int i;

	if (!ctx || !words || n == 0 || n > PSL_IPC_WORDS || words[0] != ctx->msg_id)
		return -EINVAL;
	nsends++;
	for (i = 0; i < PSL_IPC_WORDS; i++)
		last_req[i] = i < n ? words[i] : 0;
	last_req_n = n;
	if (!strcmp(lq_reply, "sendfail"))
		return -ETIMEDOUT;
	if (strcmp(lq_reply, "none"))
		schedule_delayed_work(&ctx->reply, msecs_to_jiffies(reply_ms));
	return 0;
}
EXPORT_SYMBOL_GPL(psl_liteipc_send);

int psl_liteipc_recv(struct psl_liteipc_ctx *ctx, struct psl_ipc_msg *msg,
		     unsigned long timeout)
{
	return -EINVAL;
}
EXPORT_SYMBOL_GPL(psl_liteipc_recv);

static int mock_probe(struct auxiliary_device *adev,
		      const struct auxiliary_device_id *id)
{
	struct psl_vivian *v = psl_vivian_from_adev(adev);
	struct psl_vivian_mbox *mb;
	struct psl_liteipc *li;
	int ret;

	if (!v)
		return -ENODEV;
	mb = psl_vivian_get_mbox(adev);
	if (IS_ERR(mb))
		return PTR_ERR(mb);
	li = kzalloc(sizeof(*li), GFP_KERNEL);
	if (!li)
		return -ENOMEM;
	li->adev = adev;
	li->v = v;
	auxiliary_set_drvdata(adev, li);
	ret = psl_vivian_register_provider(v, PSL_VIVIAN_PROV_LITEIPC, &adev->dev, li);
	if (ret) {
		kfree(li);
		return ret;
	}
	dev_info(&adev->dev, "mock psl_liteipc bound (lq_reply=%s)\n", lq_reply);
	return 0;
}

static void mock_remove(struct auxiliary_device *adev)
{
	struct psl_liteipc *li = auxiliary_get_drvdata(adev);

	psl_vivian_unregister_provider(li->v, PSL_VIVIAN_PROV_LITEIPC, li);
	kfree(li);
}

static const struct auxiliary_device_id mock_ids[] = {
	{ .name = PSL_VIVIAN_AUX_MATCH(PSL_VIVIAN_AUX_LITEIPC) },
	{ }
};
MODULE_DEVICE_TABLE(auxiliary, mock_ids);

static struct auxiliary_driver mock_driver = {
	.name = "psl_liteipc",
	.probe = mock_probe,
	.remove = mock_remove,
	.id_table = mock_ids,
};
module_auxiliary_driver(mock_driver);

MODULE_DESCRIPTION("TEST DOUBLE of psl_liteipc for the psl_litequeue unit tests");
MODULE_LICENSE("GPL");
