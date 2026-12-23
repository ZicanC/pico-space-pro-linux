// SPDX-License-Identifier: BSL-1.0
/*
 * setup.c - the first use, and the calibration of the eyes (desktop/docs/05-shell.md 6.10, 9.13).
 */
#define _GNU_SOURCE
#include "shell.h"

void
setup_begin(bool from_desktop)
{
	(void)from_desktop;
	mode_ask(MODE_OPEN);
	toast("setup.c");
}

void
setup_eyes(void)
{
	toast("setup.c");
}

bool
setup_going_on(void)
{
	return false;
}

void
setup_end(void)
{
}

bool
setup_eyes_there(void)
{
	return false;
}

const struct part part_setup = {.name = "setup"};
