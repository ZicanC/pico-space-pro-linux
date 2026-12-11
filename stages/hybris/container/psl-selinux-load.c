// psl-selinux-load：把一份编译好的 SELinux 策略装进内核（一次 write() 写完整个文件；
// 内核不接受分段写入，所以不能用 cat）。不改变 enforcing 状态。
//   psl-selinux-load <策略文件>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc != 2) { fprintf(stderr, "用法: %s <策略文件>\n", argv[0]); return 64; }
    int fd = open(argv[1], O_RDONLY | O_CLOEXEC);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) < 0) { perror(argv[1]); return 1; }
    char *buf = malloc((size_t)st.st_size);
    ssize_t n = 0, r;
    while (buf && n < st.st_size && (r = read(fd, buf + n, (size_t)(st.st_size - n))) > 0) n += r;
    if (!buf || n != st.st_size) { fprintf(stderr, "读取 %s 失败\n", argv[1]); return 1; }
    int lfd = open("/sys/fs/selinux/load", O_WRONLY | O_CLOEXEC);
    if (lfd < 0) { perror("/sys/fs/selinux/load"); return 1; }
    if (write(lfd, buf, (size_t)n) != n) { perror("装入策略"); return 1; }
    return 0;
}
