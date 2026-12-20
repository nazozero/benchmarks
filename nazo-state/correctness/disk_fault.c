/* Linux test-only fault point. The runner creates a fresh cwd for each child.
 * Never change filesystem free space, permissions or global I/O settings. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <unistd.h>

static int match(int fd, const char *phase) {
    struct stat file, wal;
    const char *mode = getenv("TEST_DISK_FAULT");
    return mode && !strcmp(mode, phase) && !access("armed", F_OK) &&
           !fstat(fd, &file) && !stat("state/state.wal", &wal) &&
           file.st_dev == wal.st_dev && file.st_ino == wal.st_ino;
}

static void marker(const char *path) {
    int fd = open(path, O_WRONLY|O_CREAT|O_APPEND, 0600);
    if (fd < 0 || syscall(SYS_write,fd,"1",1) != 1) _exit(98);
    close(fd);
}

static int flush(int fd, int call) {
    if (match(fd,"eio")) {
        marker("injected");
        errno = EIO;
        return -1;
    }
    if (!match(fd,"delay")) return syscall(call,fd);
    marker("injected");
    for (int i=0; i<10000 && !access("armed",F_OK); ++i) usleep(1000);
    int rc = syscall(call,fd);
    if (!rc) marker("completed");
    return rc;
}
int fdatasync(int fd) {return flush(fd,SYS_fdatasync);}
int fsync(int fd) {return flush(fd,SYS_fsync);}

static int refuse(int fd) {
    if (!match(fd,"full")) return 0;
    marker("injected");
    errno = ENOSPC;
    return 1;
}
ssize_t write(int fd,const void *buf,size_t n) {
    return refuse(fd) ? -1 : syscall(SYS_write,fd,buf,n);
}
ssize_t writev(int fd,const struct iovec *v,int n) {
    return refuse(fd) ? -1 : syscall(SYS_writev,fd,v,n);
}
