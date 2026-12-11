/* SPDX-License-Identifier: GPL-2.0 */
/*
 * In-kernel interface between the two smoke-test modules.
 */
#ifndef PSL_TEST_KAPI_H
#define PSL_TEST_KAPI_H

#include <linux/notifier.h>

/* Called by module B through function pointers (module -> module indirect calls). */
struct psl_test_ops {
	int (*mul)(int a, int b);
	const char *(*name)(void);
	void (*count_peer_call)(void);
};

int psl_test_a_add(int a, int b);
const struct psl_test_ops *psl_test_a_get_ops(void);
int psl_test_a_register_notifier(struct notifier_block *nb);
int psl_test_a_unregister_notifier(struct notifier_block *nb);
/* exported in the symbol namespace PSL_TEST */
int psl_test_a_ns_magic(void);

extern const char psl_test_a_banner[];

#endif /* PSL_TEST_KAPI_H */
