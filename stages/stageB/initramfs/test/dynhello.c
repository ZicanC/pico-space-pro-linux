// SPDX-License-Identifier: MIT
/*
 * dynhello - dynamically linked glibc test program for the stage B initramfs:
 * proves that /payload/lib (loader + libraries) works, that dlopen() works from
 * there, and shows the address-space layout (fixed under norandmaps).
 */
#include <dlfcn.h>
#include <gnu/libc-version.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
	int local = 0;
	void *heap = malloc(16);
	void *h = dlopen("libc.so.6", RTLD_NOW);
	const char *(*ver)(void) = h ? (const char *(*)(void))dlsym(h, "gnu_get_libc_version") : NULL;

	printf("dynhello: glibc %s dlopen(libc.so.6)=%s dlsym=%s\n", gnu_get_libc_version(),
	       h ? "ok" : dlerror(), ver ? ver() : "missing");
	printf("dynhello: layout stack=%p heap=%p main=%p printf=%p tag=%s\n",
	       (void *)&local, heap, (void *)main, (void *)printf, argc > 1 ? argv[1] : "-");
	free(heap);
	return h && ver ? 0 : 1;
}
