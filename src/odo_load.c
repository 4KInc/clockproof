/*
 * odo-load: full CPU and memory load on chosen cores, for a fixed time.
 *
 *   odo-load [-t seconds] [-m core_mask] [-r prio] [-b MiB]
 *
 * Defaults: 60 s on cores 0-2 (mask 0x7), SCHED_FIFO 9, 8 MiB per thread.
 * Each core gets one thread that copies between two buffers forever, so it
 * also loads the caches and the memory bus shared with the sampler's core.
 *
 * Safety: a FIFO spinner can starve whatever shares its core, so the controlling
 * thread sleeps on core 0 one priority ABOVE the spinners and stops them when
 * the time is up, and the default priority 9 is below sshd's 10, so the Pi
 * stays reachable.
 * Never put a spinner on the sampler's core.
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cp_rt.h"

static atomic_int stop_all;
static int prio = 9;
static size_t buf_bytes = 8u << 20;

struct worker { unsigned core; pthread_t th; uint64_t passes; };

static void *spin(void *arg)
{
    struct worker *w = arg;
    if (cp_rt_pin_core(w->core) != 0 || cp_rt_fifo(prio) != 0) {
        perror("odo-load: worker setup");
        return NULL;
    }
    char *a = malloc(buf_bytes), *b = malloc(buf_bytes);
    if (!a || !b) return NULL;
    memset(a, (int)w->core, buf_bytes);
    while (!atomic_load_explicit(&stop_all, memory_order_relaxed)) {
        memcpy(b, a, buf_bytes);
        memcpy(a, b, buf_bytes);
        w->passes++;
    }
    free(a);
    free(b);
    return NULL;
}

int main(int argc, char **argv)
{
    unsigned secs = 60, mask = 0x7;
    int c;
    while ((c = getopt(argc, argv, "t:m:r:b:")) != -1) {
        switch (c) {
        case 't': secs = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'm': mask = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'r': prio = atoi(optarg); break;
        case 'b': buf_bytes = (size_t)strtoul(optarg, NULL, 0) << 20; break;
        default:
            fprintf(stderr, "usage: odo-load [-t seconds] [-m core_mask] [-r prio] [-b MiB]\n");
            return 2;
        }
    }
    if (secs < 1 || secs > 3600 || mask == 0 || mask > 0xf || prio < 1 || prio > 200 || buf_bytes == 0) {
        fprintf(stderr, "odo-load: bad arguments (1-3600 s, mask 0x1-0xf, prio 1-200)\n");
        return 2;
    }
    if (mask & 0x8)
        fprintf(stderr, "odo-load: WARNING: core 3 is the sampler's core\n");

    /* The controller: core 0, one above the spinners, so it always gets to stop them. */
    if (cp_rt_pin_core(0) != 0 || cp_rt_fifo(prio + 1) != 0) {
        perror("odo-load: controller setup (run as root)");
        return 1;
    }

    struct worker w[4];
    unsigned n = 0;
    for (unsigned core = 0; core < 4; core++) {
        if (!(mask & (1u << core))) continue;
        w[n].core = core;
        w[n].passes = 0;
        if (pthread_create(&w[n].th, NULL, spin, &w[n]) != 0) {
            perror("odo-load: pthread_create");
            atomic_store(&stop_all, 1);
            break;
        }
        n++;
    }
    fprintf(stderr, "odo-load: %u threads, mask 0x%x, FIFO %d, %zu MiB x2 each, %u s\n",
            n, mask, prio, buf_bytes >> 20, secs);

    struct timespec t = {(time_t)secs, 0};
    nanosleep(&t, NULL);
    atomic_store(&stop_all, 1);
    for (unsigned i = 0; i < n; i++) {
        pthread_join(w[i].th, NULL);
        printf("core %u: %llu copy passes (%.1f GiB moved)\n", w[i].core, (unsigned long long)w[i].passes,
               (double)w[i].passes * 2.0 * (double)buf_bytes / (1u << 30));
    }
    return 0;
}
