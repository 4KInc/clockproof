/* odo-imu: check, record or watch the MPU-6050 (on the Pi, as root or a member of
 * group i2c). Training recordings for tools/train_motion.py come from here.
 *   odo-imu probe                      configure, read 1 s, print what it sees
 *   odo-imu record -s SECS -o FILE     raw samples (i,ax,ay,az,gx,gy,gz) as CSV
 *   odo-imu live [-s SECS]             features and P(moving) once per second
 * Options: -d /dev/i2c1 (bus), -a 0x68 (address). */
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cp_imu.h"
#include "cp_mpu6050.h"
#include "cp_shm.h"

static struct cp_mpu M;
static FILE *out;
static unsigned long idx;
static cp_imu_feat_t F;
static double sum_mag, sum_g[3];

static void on_record(void *ctx, const cp_imu_raw_t *r)
{
    (void)ctx;
    fprintf(out, "%lu,%d,%d,%d,%d,%d,%d\n", idx++, r->ax, r->ay, r->az, r->gx, r->gy, r->gz);
}

static void on_probe(void *ctx, const cp_imu_raw_t *r)
{
    (void)ctx;
    double ax = r->ax / CP_IMU_ACC_LSB_G, ay = r->ay / CP_IMU_ACC_LSB_G, az = r->az / CP_IMU_ACC_LSB_G;
    sum_mag += sqrt(ax * ax + ay * ay + az * az);
    sum_g[0] += r->gx / CP_IMU_GYR_LSB_DPS;
    sum_g[1] += r->gy / CP_IMU_GYR_LSB_DPS;
    sum_g[2] += r->gz / CP_IMU_GYR_LSB_DPS;
    idx++;
}

static void on_live(void *ctx, const cp_imu_raw_t *r)
{
    (void)ctx;
    double o[CP_IMU_NFEAT];
    if (cp_imu_feat_push(&F, r, o)) {
        int q = cp_motion_q15(&cp_motion_model, o);
        printf("%6lu  acc %7.3f  gyro %7.3f  b5-20 %7.3f  b20-50 %7.3f  zcr %.3f  P(moving) %s%.3f\n",
               idx / CP_IMU_WIN, o[0], o[1], o[2], o[3], o[4], q < 0 ? "n/a " : "", q < 0 ? 0.0 : q / 32767.0);
        fflush(stdout);
    }
    idx++;
}

static int run(double secs, void (*fn)(void *, const cp_imu_raw_t *))
{
    uint64_t end = cp_now_ns() + (uint64_t)(secs * 1e9);
    struct timespec ts = { 0, 50000000 };
    while (cp_now_ns() < end) {
        nanosleep(&ts, NULL);
        int n = cp_mpu_poll(&M, fn, NULL);
        if (n == -2) {
            if (out) fprintf(out, "# reset (FIFO overflow)\n");
            cp_imu_feat_restart(&F);
        } else if (n < 0) {
            fprintf(stderr, "odo-imu: transfer failed (i2c result %d) after %llu samples\n",
                    (int)M.last, (unsigned long long)M.samples);
            return 1;
        }
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) goto usage;
    const char *mode = argv[1], *dev = "/dev/i2c1", *file = NULL;
    unsigned addr = CP_MPU_ADDR;
    double secs = 0;
    int opt;
    optind = 2;
    while ((opt = getopt(argc, argv, "d:a:s:o:")) != -1) {
        switch (opt) {
        case 'd': dev = optarg; break;
        case 'a': addr = (unsigned)strtoul(optarg, NULL, 0); break;
        case 's': secs = atof(optarg); break;
        case 'o': file = optarg; break;
        default: goto usage;
        }
    }
    cp_mpu_init(&M, dev, addr);
    int e = cp_mpu_setup_dev(&M);
    if (e) {
        if (e == CP_MPU_NOT_MPU)
            fprintf(stderr, "odo-imu: the device at 0x%02x on %s says WHO_AM_I 0x%02x, not 0x%02x: not an MPU-6050, "
                            "nothing written\n", addr, dev, M.who, CP_MPU_WHO_VALUE);
        else if (e == CP_MPU_READBACK)
            fprintf(stderr, "odo-imu: MPU-6050 at 0x%02x on %s: a rate or range register read back wrong\n", addr, dev);
        else
            fprintf(stderr, "odo-imu: no MPU-6050 at 0x%02x on %s (i2c result %d: %s)\n", addr, dev, e,
                    e == I2C_NACK ? "nothing answered" : e == I2C_TIMEOUT ? "driver did not answer" : "no bus driver");
        return 1;
    }
    printf("# odo-imu: WHO_AM_I 0x%02x at 0x%02x on %s; %d Hz, +-4 g (%.0f LSB/g), +-500 deg/s (%.1f LSB/deg/s)\n",
           M.who, addr, dev, CP_IMU_HZ, CP_IMU_ACC_LSB_G, CP_IMU_GYR_LSB_DPS);
    cp_imu_feat_init(&F);
    if (!strcmp(mode, "probe")) {
        if (run(1.0, on_probe)) return 1;
        if (!idx) { printf("no samples in 1 s\n"); return 1; }
        printf("samples in 1 s: %lu (expected about %d); FIFO resets %llu\n", idx, CP_IMU_HZ,
               (unsigned long long)M.resets);
        printf("mean |a| %.3f g (about 1.000 at rest); mean gyro %.2f %.2f %.2f deg/s (bias)\n",
               sum_mag / idx, sum_g[0] / idx, sum_g[1] / idx, sum_g[2] / idx);
        return 0;
    }
    if (!strcmp(mode, "record")) {
        if (!file || secs <= 0) goto usage;
        out = fopen(file, "w");
        if (!out) { perror(file); return 1; }
        fprintf(out, "# odo-imu record v1 hz=%d acc_lsb_g=%.0f gyro_lsb_dps=%.1f who=0x%02x secs=%g\n",
                CP_IMU_HZ, CP_IMU_ACC_LSB_G, CP_IMU_GYR_LSB_DPS, M.who, secs);
        e = run(secs, on_record);
        fprintf(out, "# end samples=%lu resets=%llu\n", idx, (unsigned long long)M.resets);
        fclose(out);
        fprintf(stderr, "odo-imu: %lu samples in %g s (%.1f Hz), FIFO resets %llu -> %s\n", idx, secs, idx / secs,
                (unsigned long long)M.resets, file);
        return e;
    }
    if (!strcmp(mode, "live")) {
        printf("# model: %s\n", cp_motion_model.source ? cp_motion_model.source : "none (P(moving) n/a)");
        return run(secs > 0 ? secs : 1e9, on_live);
    }
usage:
    fprintf(stderr, "usage: odo-imu probe | record -s SECS -o FILE | live [-s SECS]  [-d /dev/i2c1] [-a 0x68]\n");
    return 2;
}
