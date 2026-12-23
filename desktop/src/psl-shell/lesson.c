// SPDX-License-Identifier: BSL-1.0
/*
 * lesson.c - the lessons: a small card says what to do next (desktop/docs/05-shell.md 6.10, 9.14).
 */
#define _GNU_SOURCE
#include "shell.h"

void
lessons_begin(void)
{
	toast("lesson.c");
}

bool
lessons_on(void)
{
	return false;
}

const struct part part_lesson = {.name = "lesson"};
