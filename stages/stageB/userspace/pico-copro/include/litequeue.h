/*
 * litequeue.h - LiteQueue reader/writer API, compatible with the vendor lite_queue.so.
 *
 * Queues are created by Vivian; the AP opens them by name through /dev/lq and
 * reads/writes the shared ring buffer directly from user space after mmap.
 *
 * Local research code. Not affiliated with or endorsed by PICO / ByteDance.
 */
#ifndef PICO_LITEQUEUE_H
#define PICO_LITEQUEUE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define LQ_NAME_LEN 32
#define LQ_MAX_OPEN 64

/* Same layout as the vendor lq_info / the 48-byte OPEN ioctl argument. */
struct lq_info {
    char     name[LQ_NAME_LEN];
    uint32_t e_sz;     /* element size, multiple of 8 */
    uint32_t e_cnt;    /* number of elements */
    uint32_t rsv[2];
};

/* Error codes follow the vendor library: -1 for an invalid/closed handle or an
 * offline driver, -16 when the PCIe link is stalled; -EINVAL for bad arguments.
 * Handles come from a fixed table of LQ_MAX_OPEN slots; a closed handle stays
 * safe to pass (calls return -1). */

/* Open a queue by name. Reading starts at the newest element (history is skipped).
 * Returns a handle or NULL (errno set). */
void *lq_open(const char *name);
int   lq_close(void *lq);

/* Read up to cnt elements into buf (cnt * e_sz bytes). Returns elements read (>= 0)
 * or a negative errno. Never blocks. */
int lq_read(void *lq, void *buf, uint32_t cnt);
/* Write cnt elements (only for queues the AP is allowed to produce into). */
int lq_write(void *lq, const void *buf, uint32_t cnt);
int lq_getinfo(void *lq, struct lq_info *info);
/* Number of unread elements, or a negative errno. */
int lq_get_avail_cnt(void *lq);

/* ---- extensions (not in the vendor library) ---- */

/* Copy only the newest element (skipping everything older). Returns 1 if a new
 * element was available, 0 if not, or a negative errno. */
int lq_read_latest(void *lq, void *elem);
/* Raw producer write index as seen in shared memory. */
int lq_peek_wr_idx(void *lq, uint32_t *wr_idx);

#ifdef __cplusplus
}
#endif
#endif
