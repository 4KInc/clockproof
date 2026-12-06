#include "cp_rt.h"

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/neutrino.h>

int cp_rt_runmask(unsigned mask)
{
    /* Runmask and inherit mask (4 CPUs on the Pi 5, so one word each): this
     * thread and any thread it creates stay on the cores in `mask`. */
    struct {
        int size;
        unsigned runmask[1];
        unsigned inherit[1];
    } m = { 1, { mask }, { mask } };
    if (ThreadCtl(_NTO_TCTL_RUNMASK_GET_AND_SET_INHERIT, &m) == -1)
        return -1;
    return 0;
}

int cp_rt_pin_core(unsigned core)
{
    if (core >= 32)
        return -1;
    return cp_rt_runmask(1u << core);
}

int cp_rt_fifo(int prio)
{
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc != 0) {
        errno = rc;
        return -1;
    }
    return 0;
}

int cp_rt_lock_memory(unsigned stack_bytes)
{
    if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0)
        return -1;
    /* Touch the stack now so the loop never faults it in later. */
    volatile unsigned char buf[stack_bytes > 65536 ? 65536 : stack_bytes];
    for (unsigned i = 0; i < sizeof(buf); i += 64)
        buf[i] = 0;
    return 0;
}
