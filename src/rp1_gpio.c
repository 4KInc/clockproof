#include "rp1_gpio.h"

#include <stddef.h>
#include <sys/mman.h>

#define MAP_LEN_BANK 0x1000u
#define MAP_LEN_RIO  0x4000u /* normal + XOR + SET + CLR aliases */
#define MAP_LEN_PADS 0x1000u

static volatile uint32_t *map_regs(uint64_t phys, size_t len)
{
    void *p = mmap_device_memory(NULL, len, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, phys);
    return p == MAP_FAILED ? NULL : (volatile uint32_t *)p;
}

bool rp1_gpio_open(struct rp1_gpio *g, bool allow_sim)
{
    g->simulated = false;
    g->bank = map_regs(RP1_IO_BANK0_PHYS, MAP_LEN_BANK);
    g->rio = map_regs(RP1_SYS_RIO0_PHYS, MAP_LEN_RIO);
    g->pads = map_regs(RP1_PADS_BANK0_PHYS, MAP_LEN_PADS);
    if (g->bank && g->rio && g->pads)
        return true;
    if (!allow_sim)
        return false;
    g->bank = g->rio = g->pads = NULL;
    g->simulated = true;
    return true;
}

bool rp1_gpio_output(struct rp1_gpio *g, unsigned pin, bool level)
{
    if (pin > 27)
        return false;
    if (g->simulated)
        return true;

    /* 1. Latch the output level before anything drives the pin. */
    if (level)
        rp1_gpio_set(g, pin);
    else
        rp1_gpio_clr(g, pin);
    /* 2. Enable the RIO output driver for this pin. */
    g->rio[(RP1_ALIAS_SET + RP1_RIO_OE) / 4u] = 1u << pin;
    /* 3. Pad: input enabled (so RIO_IN reads back the pin), output not disabled. */
    uint32_t pad = g->pads[(4u + 4u * pin) / 4u];
    pad &= ~(1u << 7); /* OD = 0 */
    pad |= (1u << 6);  /* IE = 1 */
    g->pads[(4u + 4u * pin) / 4u] = pad;
    /* 4. Hand the pin to SYS_RIO (FUNCSEL is bits 4:0 of CTRL). */
    uint32_t ctrl = g->bank[(8u * pin + 4u) / 4u];
    ctrl = (ctrl & ~0x1fu) | RP1_FUNCSEL_SYS_RIO;
    g->bank[(8u * pin + 4u) / 4u] = ctrl;
    return true;
}

bool rp1_gpio_input(struct rp1_gpio *g, unsigned pin, bool pull_up)
{
    if (pin > 27)
        return false;
    if (g->simulated)
        return true;

    /* 1. Make sure RIO is not driving the pin. */
    g->rio[(RP1_ALIAS_CLR + RP1_RIO_OE) / 4u] = 1u << pin;
    /* 2. Pad: input + Schmitt on, output disabled, pull as requested. */
    uint32_t pad = g->pads[(4u + 4u * pin) / 4u];
    pad &= ~(RP1_PAD_PUE | RP1_PAD_PDE);
    pad |= RP1_PAD_IE | RP1_PAD_OD | RP1_PAD_SCHMITT | (pull_up ? RP1_PAD_PUE : 0u);
    g->pads[(4u + 4u * pin) / 4u] = pad;
    /* 3. Hand the pin to SYS_RIO so RIO_IN reflects it. */
    uint32_t ctrl = g->bank[(8u * pin + 4u) / 4u];
    ctrl = (ctrl & ~0x1fu) | RP1_FUNCSEL_SYS_RIO;
    g->bank[(8u * pin + 4u) / 4u] = ctrl;
    return true;
}
