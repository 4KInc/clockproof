/* M0 smoke test: proves the cross-build, deploy and run path from this Mac.
 * As root it also maps RP1 and prints the levels of the tick inputs, without
 * reconfiguring any pin. */
#include <stdio.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

#include "cp_shm.h"
#include "rp1_gpio.h"

int main(void)
{
    struct utsname u;
    struct timespec res;
    uname(&u);
    clock_getres(CLOCK_MONOTONIC, &res);
    printf("clockproof hello: %s %s %s, %ld cpus, CLOCK_MONOTONIC res %ld ns, uid %d\n",
           u.sysname, u.release, u.machine, sysconf(_SC_NPROCESSORS_ONLN), res.tv_nsec, (int)getuid());

    struct rp1_gpio g;
    if (!rp1_gpio_open(&g, false)) {
        printf("RP1 not mapped (run as root to read GPIO %d/%d)\n", CP_GPIO_A, CP_GPIO_B);
        return 0;
    }
    uint32_t in = rp1_gpio_in_all(&g);
    printf("RIO_IN 0x%07x: GPIO%d(A)=%u GPIO%d(B)=%u\n", (unsigned)in,
           CP_GPIO_A, (unsigned)((in >> CP_GPIO_A) & 1u), CP_GPIO_B, (unsigned)((in >> CP_GPIO_B) & 1u));
    return 0;
}
