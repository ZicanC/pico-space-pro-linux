// SPDX-License-Identifier: MIT
/*
 * barpoke - one MMIO access of an exact width through an mmap()ed file.
 *
 *   barpoke FILE OFFSET WIDTH            read, prints 0x<value>
 *   barpoke FILE OFFSET WIDTH VALUE      write
 *
 * FILE is normally /sys/bus/pci/devices/<bdf>/resourceN (needs no /dev/mem,
 * so it also works on kernels built without CONFIG_DEVMEM); WIDTH is 8, 16,
 * 32 or 64 bits. OFFSET must be aligned to the access width.
 */
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static int usage(void)
{
    fprintf(stderr, "usage: barpoke FILE OFFSET WIDTH(8|16|32|64) [VALUE]\n");
    return 2;
}

int main(int argc, char **argv)
{
    if (argc != 4 && argc != 5) {
        return usage();
    }

    const char *path = argv[1];
    uint64_t offset = strtoull(argv[2], NULL, 0);
    unsigned width = (unsigned)strtoul(argv[3], NULL, 0);
    int is_write = argc == 5;
    uint64_t value = is_write ? strtoull(argv[4], NULL, 0) : 0;

    if ((width != 8 && width != 16 && width != 32 && width != 64) ||
        offset % (width / 8)) {
        return usage();
    }

    long page = sysconf(_SC_PAGESIZE);
    uint64_t base = offset & ~((uint64_t)page - 1);

    int fd = open(path, O_RDWR | O_SYNC);
    if (fd < 0) {
        fprintf(stderr, "barpoke: open %s: %s\n", path, strerror(errno));
        return 1;
    }
    void *map = mmap(NULL, (size_t)page, PROT_READ | PROT_WRITE, MAP_SHARED,
                     fd, (off_t)base);
    if (map == MAP_FAILED) {
        fprintf(stderr, "barpoke: mmap %s @0x%" PRIx64 ": %s\n", path, base,
                strerror(errno));
        return 1;
    }

    volatile void *p = (volatile char *)map + (offset - base);

    if (is_write) {
        switch (width) {
        case 8:  *(volatile uint8_t *)p = (uint8_t)value; break;
        case 16: *(volatile uint16_t *)p = (uint16_t)value; break;
        case 32: *(volatile uint32_t *)p = (uint32_t)value; break;
        default: *(volatile uint64_t *)p = value; break;
        }
    } else {
        switch (width) {
        case 8:  value = *(volatile uint8_t *)p; break;
        case 16: value = *(volatile uint16_t *)p; break;
        case 32: value = *(volatile uint32_t *)p; break;
        default: value = *(volatile uint64_t *)p; break;
        }
        printf("0x%0*" PRIx64 "\n", (int)(width / 4), value);
    }

    munmap(map, (size_t)page);
    close(fd);
    return 0;
}
