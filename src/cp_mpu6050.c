#include "cp_mpu6050.h"

#include <string.h>

#define CHUNK 240   /* 20 frames per transfer */

void cp_mpu_init(struct cp_mpu *m, const char *path, unsigned addr)
{
    memset(m, 0, sizeof *m);
    i2c_bus_init(&m->bus, path, 400000, 20000000ull); /* 400 kHz, 20 ms per transfer */
    m->addr = addr;
}

static int fail(struct cp_mpu *m, enum i2c_result r)
{
    m->errors++;
    m->last = r;
    m->up = 0;
    return (int)r;
}

static enum i2c_result rd(struct cp_mpu *m, uint8_t reg, void *out, size_t n)
{
    return i2c_bus_xfer(&m->bus, m->addr, &reg, 1, out, n);
}

static enum i2c_result wr(struct cp_mpu *m, uint8_t reg, uint8_t val)
{
    uint8_t w[2] = { reg, val };
    return i2c_bus_write(&m->bus, m->addr, w, 2);
}

int cp_mpu_setup_dev(struct cp_mpu *m)
{
    enum i2c_result r;
    m->up = 0;
    if ((r = rd(m, CP_MPU_WHO_AM_I, &m->who, 1)) != I2C_OK) return fail(m, r);
    /* Something answered: write nothing unless it says it is an MPU-6050 (another
     * part at 0x68, such as an RTC, would get the setup writes). */
    if (m->who != CP_MPU_WHO_VALUE) { m->errors++; return CP_MPU_NOT_MPU; }
    for (unsigned i = 0; i < cp_mpu_setup_n; i++)
        if ((r = wr(m, cp_mpu_setup[i].reg, cp_mpu_setup[i].val)) != I2C_OK) return fail(m, r);
    /* read back the rate and range registers */
    for (unsigned i = 1; i <= 4; i++) {
        uint8_t v;
        if ((r = rd(m, cp_mpu_setup[i].reg, &v, 1)) != I2C_OK) return fail(m, r);
        if (v != cp_mpu_setup[i].val) { m->errors++; return CP_MPU_READBACK; }
    }
    m->up = 1;
    return 0;
}

int cp_mpu_poll(struct cp_mpu *m, void (*fn)(void *ctx, const cp_imu_raw_t *r), void *ctx)
{
    uint8_t st, cnt[2];
    enum i2c_result r;
    if ((r = rd(m, CP_MPU_INT_STATUS, &st, 1)) != I2C_OK) { fail(m, r); return -1; }
    if ((r = rd(m, CP_MPU_FIFO_COUNTH, cnt, 2)) != I2C_OK) { fail(m, r); return -1; }
    unsigned n = ((unsigned)cnt[0] << 8) | cnt[1];
    if ((st & CP_MPU_FIFO_OFLOW) || n >= CP_MPU_FIFO_BYTES) {
        m->resets++;
        /* As in setup: FIFO_RESET works only while FIFO_EN is 0, then enable again. */
        if ((r = wr(m, CP_MPU_USER_CTRL, CP_MPU_FIFO_RESET)) != I2C_OK ||
            (r = wr(m, CP_MPU_USER_CTRL, CP_MPU_FIFO_ON)) != I2C_OK) { fail(m, r); return -1; }
        return -2;
    }
    n -= n % CP_IMU_FRAME;
    unsigned got = 0;
    while (got < n) {
        unsigned k = n - got > CHUNK ? CHUNK : n - got;
        if ((r = rd(m, CP_MPU_FIFO_R_W, m->buf + got, k)) != I2C_OK) { fail(m, r); return -1; }
        got += k;
    }
    for (unsigned i = 0; i < n; i += CP_IMU_FRAME) {
        cp_imu_raw_t s;
        cp_imu_decode(m->buf + i, &s);
        fn(ctx, &s);
    }
    m->samples += n / CP_IMU_FRAME;
    return (int)(n / CP_IMU_FRAME);
}
