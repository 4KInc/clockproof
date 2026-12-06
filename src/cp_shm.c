#include "cp_shm.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

uint64_t cp_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void sleep_ms(unsigned ms)
{
    struct timespec d = { (time_t)(ms / 1000u), (long)(ms % 1000u) * 1000000L };
    nanosleep(&d, NULL);
}

void *cp_shm_create(const char *name, unsigned size, void (*init)(void *))
{
    int fd = shm_open(name, O_RDWR | O_CREAT, 0644);
    if (fd < 0)
        return NULL;
    struct stat st;
    if (fstat(fd, &st) != 0 || ((unsigned long)st.st_size < size && ftruncate(fd, size) != 0)) {
        close(fd);
        return NULL;
    }
    void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED)
        return NULL;

    struct cp_hdr *h = p;
    if (atomic_load_explicit(&h->magic, memory_order_acquire) != CP_SHM_MAGIC || h->version != CP_SHM_VERSION) {
        /* New object, or one from an older build: start clean. Only this
         * process writes it, so there is no one to race with. */
        memset(p, 0, size);
        h->version = CP_SHM_VERSION;
        if (init)
            init(p);
        atomic_store_explicit(&h->magic, CP_SHM_MAGIC, memory_order_release);
    }
    atomic_store(&h->pid, (int32_t)getpid());
    return p;
}

const void *cp_shm_attach(const char *name, unsigned size, unsigned wait_ms)
{
    for (unsigned waited = 0;; waited += 10) {
        int fd = shm_open(name, O_RDONLY, 0);
        if (fd >= 0) {
            struct stat st;
            if (fstat(fd, &st) == 0 && (unsigned long)st.st_size >= size) {
                void *p = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
                close(fd);
                if (p == MAP_FAILED)
                    return NULL;
                const struct cp_hdr *h = p;
                for (;; waited += 10) {
                    if (atomic_load_explicit(&h->magic, memory_order_acquire) == CP_SHM_MAGIC &&
                        h->version == CP_SHM_VERSION)
                        return p;
                    if (waited >= wait_ms)
                        break;
                    sleep_ms(10);
                }
                munmap(p, size);
                errno = EPROTO;
                return NULL;
            }
            close(fd);
        }
        if (waited >= wait_ms) {
            errno = ENOENT;
            return NULL;
        }
        sleep_ms(10);
    }
}

/*
 * Seqlock. The writer makes seq odd, writes, then makes it even. If a writer
 * died mid-write the seq is left odd; the next writer (a restarted odo-sampler)
 * still goes to an odd value first ((s + 1) | 1), so readers never see an even
 * seq over half-written data.
 */
#define SEQ_WRITE(box, val)                                                    \
    do {                                                                       \
        uint32_t s0 = atomic_load_explicit(&(box)->seq, memory_order_relaxed); \
        uint32_t s1 = (s0 + 1u) | 1u;                                          \
        atomic_store_explicit(&(box)->seq, s1, memory_order_relaxed);          \
        atomic_thread_fence(memory_order_release);                             \
        (box)->v = *(val);                                                     \
        atomic_thread_fence(memory_order_release);                             \
        atomic_store_explicit(&(box)->seq, s1 + 1u, memory_order_relaxed);     \
    } while (0)

#define SEQ_READ(box, out, tries)                                                  \
    do {                                                                           \
        for (unsigned i_ = 0; i_ < (tries); i_++) {                                \
            uint32_t a_ = atomic_load_explicit(&(box)->seq, memory_order_acquire); \
            if (a_ & 1u)                                                           \
                continue;                                                          \
            *(out) = (box)->v;                                                     \
            atomic_thread_fence(memory_order_acquire);                             \
            uint32_t b_ = atomic_load_explicit(&(box)->seq, memory_order_relaxed); \
            if (a_ == b_ && a_ != 0)                                               \
                return true;                                                       \
        }                                                                          \
        return false;                                                              \
    } while (0)

void cp_ticks_write(struct cp_seq_ticks *box, const struct cp_ticks *v) { SEQ_WRITE(box, v); }
bool cp_ticks_read(const struct cp_seq_ticks *box, struct cp_ticks *out, unsigned tries) { SEQ_READ(box, out, tries); }
