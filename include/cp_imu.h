/* IMU motion witness: MPU-6050 setup and decoding, features over 1 s windows,
 * and the logistic-regression classifier that turns them into P(moving).
 *
 * Pure C, no I/O: the same code runs in odo-notary and odo-imu on the Pi and in
 * build/host/imu-features on the Mac, which computes the training features, so the
 * model is trained on exactly the features the car computes.
 *
 * The IMU senses vibration, not constant-speed motion. It is supporting evidence for
 * one rule (both tick feeds silent while the car is moving), never the odometer.
 *
 * tools/train_motion.py writes include/cp_motion_model_gen.h. Without that file there
 * is no model: cp_motion_q15() returns -1 (no IMU verdict) and status says so.
 */
#ifndef CP_IMU_H
#define CP_IMU_H

#include <stdint.h>

/* MPU-6050 configuration (register, value), written in order and read back. */
#define CP_MPU_ADDR        0x68
#define CP_MPU_WHO_AM_I    0x75
#define CP_MPU_INT_STATUS  0x3A
#define CP_MPU_USER_CTRL   0x6A
#define CP_MPU_FIFO_COUNTH 0x72
#define CP_MPU_FIFO_R_W    0x74
#define CP_MPU_FIFO_OFLOW  0x10   /* INT_STATUS bit */
#define CP_MPU_FIFO_RESET  0x04   /* USER_CTRL bit */
#define CP_MPU_FIFO_ON     0x40   /* USER_CTRL bit */
#define CP_MPU_FIFO_BYTES  1024

#define CP_IMU_HZ          200    /* 1 kHz gyro rate / (1 + SMPLRT_DIV 4) */
#define CP_IMU_WIN         200    /* samples per feature window: 1 s */
#define CP_IMU_FRAME       12     /* FIFO bytes per sample: accel xyz, gyro xyz, big-endian */
#define CP_IMU_ACC_LSB_G   8192.0 /* +-4 g */
#define CP_IMU_GYR_LSB_DPS 65.5   /* +-500 deg/s */

typedef struct { uint8_t reg, val; } cp_mpu_reg_t;
extern const cp_mpu_reg_t cp_mpu_setup[];
extern const unsigned cp_mpu_setup_n;

typedef struct { int16_t ax, ay, az, gx, gy, gz; } cp_imu_raw_t;

/* One FIFO frame (12 bytes) -> raw sample. */
void cp_imu_decode(const uint8_t b[CP_IMU_FRAME], cp_imu_raw_t *r);

/* Features of one window. Gravity is removed per axis (each axis minus its window
 * mean), not from the magnitude: vibration across the gravity vector hardly changes
 * the magnitude (|g + v| ~ 1 + v^2/2), and the sensor's mounting is not known.
 *   0 log10 RMS of the acceleration about its per-axis window means, all axes (g)
 *   1 log10 RMS of the angular rate about its per-axis window means, all axes (deg/s)
 *   2 log10 mean power in a 5-20 Hz band-pass, summed over the three axes (g^2)
 *   3 log10 mean power in a 20-50 Hz band-pass, summed over the three axes (g^2)
 *   4 zero crossings about its mean, per sample, of the axis with most variance  */
#define CP_IMU_NFEAT 5

typedef struct {
    double bq[2][5];        /* band-pass coefficients b0 b1 b2 a1 a2 */
    double z[2][3][2];      /* their state per axis (carried across windows) */
    double acc[3][CP_IMU_WIN];
    double band[2];
    double g_sum[3], g_sq[3];
    unsigned n;
    int primed;             /* filter state set from the first sample after init/restart */
} cp_imu_feat_t;

void cp_imu_feat_init(cp_imu_feat_t *f);
/* Start a new window (after a FIFO reset: the samples are no longer consecutive). */
void cp_imu_feat_restart(cp_imu_feat_t *f);
/* Add one sample. Returns 1 and fills out[] when it completes a window. */
int cp_imu_feat_push(cp_imu_feat_t *f, const cp_imu_raw_t *r, double out[CP_IMU_NFEAT]);

typedef struct {
    const char *source;     /* NULL: no trained model */
    double mean[CP_IMU_NFEAT], scale[CP_IMU_NFEAT], w[CP_IMU_NFEAT], b;
} cp_motion_model_t;

extern const cp_motion_model_t cp_motion_model;

/* P(moving) in Q15 (0..32767), or -1 when the model is absent. Constant time. */
int16_t cp_motion_q15(const cp_motion_model_t *m, const double f[CP_IMU_NFEAT]);

#endif
