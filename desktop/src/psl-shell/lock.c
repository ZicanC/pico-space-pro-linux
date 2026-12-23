// SPDX-License-Identifier: BSL-1.0
/*
 * lock.c - the PIN and the pad on which it is typed (desktop/docs/05-shell.md 6.9, 9.12).
 */
#define _GNU_SOURCE
#include "shell.h"

bool
lock_has_pin(void)
{
	return false;
}

void
lock_now(void)
{
	toast(T("There is no PIN yet", "还没有设密码"));
}

void
lock_begin(void)
{
	mode_unlocked();
}

void
lock_end(void)
{
}

void
lock_set(const char *from)
{
	(void)from;
	toast("lock.c");
}

void
lock_remove(const char *from)
{
	(void)from;
	toast("lock.c");
}

const struct part part_lock = {.name = "lock"};
