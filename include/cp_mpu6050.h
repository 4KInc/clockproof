/* MPU-6050 on the QNX I2C bus (QNX only; the register logic is in cp_imu.c).
 * Samples come from the sensor's FIFO at its own 200 Hz clock, so polling jitter
 * cannot drop, repeat or mistime a sample: a late poll just reads more frames. */
#ifndef CP_MPU6050_H
#define CP_MPU6050_H

#include <stdint.h>

#include "cp_imu.h"
#include "i2c_bus.h"

struct cp_mpu {
    struct i2c_bus bus;
    unsigned addr;
    int up;                 /* configured and streaming */
    uint8_t who;            /* WHO_AM_I as read (0x68 on a genuine MPU-6050) */
    uint64_t samples;       /* frames delivered */
    uint64_t resets;        /* FIFO overflows (samples lost, window restarted) */
    uint64_t errors;        /* failed transfers */
    enum i2c_result last;   /* result of the last failed transfer */
    uint8_t buf[CP_MPU_FIFO_BYTES];
};

/* cp_mpu_setup_dev() results besides the i2c_result codes */
#define CP_MPU_WHO_VALUE 0x68   /* WHO_AM_I of an MPU-6050 */
#define CP_MPU_NOT_MPU   10     /* a device answered, WHO_AM_I is not 0x68: nothing written */
#define CP_MPU_READBACK  11     /* configured, but a rate or range register read back wrong */

void cp_mpu_init(struct cp_mpu *m, const char *path, unsigned addr);
/* Probe and configure; 0 on success, else an i2c_result (I2C_NACK: nothing answers),
 * CP_MPU_NOT_MPU or CP_MPU_READBACK. */
int cp_mpu_setup_dev(struct cp_mpu *m);
/* Drain the FIFO: calls fn once per sample. Returns frames delivered, -1 on a
 * transfer error (m->up cleared: call cp_mpu_setup_dev again), -2 on an overflow
 * (FIFO reset; samples were lost, so restart any window). */
int cp_mpu_poll(struct cp_mpu *m, void (*fn)(void *ctx, const cp_imu_raw_t *r), void *ctx);

#endif
