/* Host tests for the IMU core (src/cp_imu.c). */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "cp_imu.h"

static int fails, checks;
#define CHECK(c) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } } while (0)

/* One window of a 1 g gravity vector on z plus a sine of `amp` g at `hz` on z. */
static void window(cp_imu_feat_t *f, double hz, double amp, double gyro_amp, double o[CP_IMU_NFEAT], unsigned long *t)
{
    int done = 0;
    for (unsigned i = 0; i < CP_IMU_WIN; i++, (*t)++) {
        double s = sin(2 * M_PI * hz * (double)*t / CP_IMU_HZ);
        cp_imu_raw_t r = { 0, 0, (int16_t)lround((1.0 + amp * s) * CP_IMU_ACC_LSB_G),
                           (int16_t)lround(gyro_amp * s * CP_IMU_GYR_LSB_DPS), 0, 0 };
        done = cp_imu_feat_push(f, &r, o);
        CHECK(done == (i == CP_IMU_WIN - 1));
    }
}

int main(void)
{
    /* decode: big-endian, accel then gyro */
    const uint8_t b[12] = { 0x20, 0x00, 0xE0, 0x00, 0x7F, 0xFF, 0x80, 0x00, 0x00, 0x41, 0xFF, 0xBF };
    cp_imu_raw_t r;
    cp_imu_decode(b, &r);
    CHECK(r.ax == 8192 && r.ay == -8192 && r.az == 32767 && r.gx == -32768 && r.gy == 65 && r.gz == -65);

    /* setup sequence: wake first, FIFO enabled last, 200 Hz, +-4 g, +-500 dps */
    CHECK(cp_mpu_setup_n == 8);
    CHECK(cp_mpu_setup[0].reg == 0x6B && cp_mpu_setup[0].val == 0x01);
    CHECK(cp_mpu_setup[1].reg == 0x19 && 1000 / (1 + cp_mpu_setup[1].val) == CP_IMU_HZ);
    CHECK(cp_mpu_setup[3].val == 0x08 && cp_mpu_setup[4].val == 0x08);
    CHECK(cp_mpu_setup[cp_mpu_setup_n - 1].reg == 0x6A && cp_mpu_setup[cp_mpu_setup_n - 1].val == CP_MPU_FIFO_ON);
    CHECK(CP_MPU_FIFO_BYTES % CP_IMU_FRAME != 0); /* a full FIFO ends mid-frame: overflow means reset */

    cp_imu_feat_t f;
    unsigned long t = 0;
    double still[CP_IMU_NFEAT], low[CP_IMU_NFEAT], high[CP_IMU_NFEAT];
    cp_imu_feat_init(&f);
    window(&f, 10, 0, 0, still, &t);
    window(&f, 10, 0, 0, still, &t);
    /* still: nothing but rounding of a constant: magnitude RMS 0 -> log10(1e-12) */
    CHECK(still[0] < -11 && still[1] < -11 && still[4] == 0);

    /* the first window after init or restart is already settled: a sensor at rest
     * (gravity only) must not look like vibration because the filters start from 0 */
    double first[CP_IMU_NFEAT];
    cp_imu_feat_init(&f);
    window(&f, 10, 0, 0, first, &t);
    CHECK(first[2] < -9 && first[3] < -9);
    cp_imu_raw_t tilt = { 4096, -2048, 7000, 0, 0, 0 };   /* gravity on all axes, after a restart */
    cp_imu_feat_restart(&f);
    for (unsigned i = 0; i < CP_IMU_WIN; i++) cp_imu_feat_push(&f, &tilt, first);
    CHECK(first[2] < -9 && first[3] < -9);

    cp_imu_feat_init(&f);
    window(&f, 10, 0.05, 2, low, &t);   /* the tone's own onset still rings: use the second window */
    window(&f, 10, 0.05, 2, low, &t);
    cp_imu_feat_init(&f);
    window(&f, 35, 0.05, 2, high, &t);
    window(&f, 35, 0.05, 2, high, &t);
    /* RMS of a 0.05 g sine is 0.0354 g; of a 2 deg/s sine 1.414 deg/s */
    CHECK(fabs(low[0] - log10(0.05 / sqrt(2))) < 0.01 && fabs(high[0] - log10(0.05 / sqrt(2))) < 0.01);
    CHECK(fabs(low[1] - log10(2 / sqrt(2))) < 0.01);
    /* the band-pass that contains the tone holds its power (0.00125 g^2) within 1 dB */
    CHECK(fabs(low[2] - log10(0.00125)) < 0.1 && fabs(high[3] - log10(0.00125)) < 0.1);
    CHECK(low[2] - low[3] > 0.5 && high[3] - high[2] > 0.5);
    /* zero crossings: 2 per cycle */
    CHECK(fabs(low[4] - 20.0 / CP_IMU_WIN) <= 2.0 / CP_IMU_WIN && fabs(high[4] - 70.0 / CP_IMU_WIN) <= 2.0 / CP_IMU_WIN);

    /* vibration across gravity (gravity on z, 0.05 g at 35 Hz on x) is seen in full */
    cp_imu_feat_init(&f);
    double side[CP_IMU_NFEAT];
    for (int w = 0; w < 2; w++)
        for (unsigned i = 0; i < CP_IMU_WIN; i++, t++) {
            double sn = sin(2 * M_PI * 35 * (double)t / CP_IMU_HZ);
            cp_imu_raw_t r = { (int16_t)lround(0.05 * sn * CP_IMU_ACC_LSB_G), 0, (int16_t)CP_IMU_ACC_LSB_G, 0, 0, 0 };
            cp_imu_feat_push(&f, &r, side);
        }
    CHECK(fabs(side[0] - high[0]) < 0.01 && fabs(side[3] - high[3]) < 0.05 && side[4] == high[4]);

    /* restart drops a partial window */
    cp_imu_feat_init(&f);
    cp_imu_raw_t z = { 0, 0, 8192, 0, 0, 0 };
    double o[CP_IMU_NFEAT];
    for (int i = 0; i < 150; i++) cp_imu_feat_push(&f, &z, o);
    cp_imu_feat_restart(&f);
    int got = 0;
    for (int i = 0; i < CP_IMU_WIN - 1; i++) got |= cp_imu_feat_push(&f, &z, o);
    CHECK(!got && cp_imu_feat_push(&f, &z, o));

    /* inference: none without a model; a model gives 0.5 at the decision boundary */
    cp_motion_model_t none = { NULL, {0}, {1, 1, 1, 1, 1}, {0}, 0 };
    CHECK(cp_motion_q15(&none, high) == -1);
    cp_motion_model_t m = { "test", {0}, {1, 1, 1, 1, 1}, {0}, 0 };
    double zero[CP_IMU_NFEAT] = { 0 };
    CHECK(cp_motion_q15(&m, zero) == 16384);
    m.w[0] = 100;
    CHECK(cp_motion_q15(&m, high) == 0);   /* clamped, no overflow */
    m.w[0] = -100;
    CHECK(cp_motion_q15(&m, high) == 32767);

    printf("%d checks, %d failures\n", checks, fails);
    return fails != 0;
}
