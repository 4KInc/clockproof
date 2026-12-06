/*
 * Direct register access to the Raspberry Pi 5 RP1 GPIO block (bank 0, GPIO 0-27).
 *
 * odo-sampler reads the wheel-tick inputs and drives the marker pin through
 * this, with no driver process in between. Needs the PROCMGR_AID_MEM_PHYS
 * ability (root by default).
 *
 * RP1 peripherals appear at 0x1f_0000_0000 on the BCM2712 (the BSP starts the
 * I2C driver with -p0x1f00074000, i.e. RP1 i2c1 at local 0x40074000).
 */
#ifndef RP1_GPIO_H
#define RP1_GPIO_H

#include <stdbool.h>
#include <stdint.h>

#define RP1_IO_BANK0_PHYS  0x1f000d0000ull
#define RP1_SYS_RIO0_PHYS  0x1f000e0000ull
#define RP1_PADS_BANK0_PHYS 0x1f000f0000ull

/* RIO register offsets (32-bit words) and atomic aliases. */
#define RP1_RIO_OUT   0x00u
#define RP1_RIO_OE    0x04u
#define RP1_RIO_IN    0x08u
#define RP1_ALIAS_XOR 0x1000u
#define RP1_ALIAS_SET 0x2000u
#define RP1_ALIAS_CLR 0x3000u

#define RP1_FUNCSEL_SYS_RIO 5u

struct rp1_gpio {
    volatile uint32_t *bank;  /* IO_BANK0: STATUS at 8n, CTRL at 8n+4 */
    volatile uint32_t *rio;   /* SYS_RIO0 with its atomic aliases */
    volatile uint32_t *pads;  /* PADS_BANK0: GPIOn at 4 + 4n */
    bool simulated;           /* no hardware: every call is a no-op */
};

/* Map the three register blocks. If `allow_sim` and mapping fails, returns
 * true with simulated = true (for QEMU or a host without RP1). */
bool rp1_gpio_open(struct rp1_gpio *g, bool allow_sim);

/* Configure `pin` (0-27) as a RIO-driven output, driving `level` first so the
 * pin never glitches to the other level while it is being switched over. */
bool rp1_gpio_output(struct rp1_gpio *g, unsigned pin, bool level);

/* RP1 PADS_BANK0 bits (per pin). */
#define RP1_PAD_SCHMITT (1u << 1)
#define RP1_PAD_PDE     (1u << 2)
#define RP1_PAD_PUE     (1u << 3)
#define RP1_PAD_IE      (1u << 6)
#define RP1_PAD_OD      (1u << 7)

/* Configure `pin` (0-27) as a SYS_RIO input: output driver off, input and
 * Schmitt trigger on, pull-up on if `pull_up` (else pull-down off too). */
bool rp1_gpio_input(struct rp1_gpio *g, unsigned pin, bool pull_up);

static inline void rp1_gpio_set(struct rp1_gpio *g, unsigned pin)
{
    if (!g->simulated)
        g->rio[(RP1_ALIAS_SET + RP1_RIO_OUT) / 4u] = 1u << pin;
}

static inline void rp1_gpio_clr(struct rp1_gpio *g, unsigned pin)
{
    if (!g->simulated)
        g->rio[(RP1_ALIAS_CLR + RP1_RIO_OUT) / 4u] = 1u << pin;
}

static inline void rp1_gpio_toggle(struct rp1_gpio *g, unsigned pin)
{
    if (!g->simulated)
        g->rio[(RP1_ALIAS_XOR + RP1_RIO_OUT) / 4u] = 1u << pin;
}

static inline bool rp1_gpio_get(struct rp1_gpio *g, unsigned pin)
{
    if (g->simulated)
        return false;
    return (g->rio[RP1_RIO_IN / 4u] >> pin) & 1u;
}

/* All 28 bank-0 input levels in one read (bit n = GPIO n), so several pins
 * are sampled at the same instant. */
static inline uint32_t rp1_gpio_in_all(struct rp1_gpio *g)
{
    if (g->simulated)
        return 0;
    return g->rio[RP1_RIO_IN / 4u];
}

#endif
