/* Features of a raw IMU recording (odo-imu record), computed by the car's own code.
 *   imu-features raw.csv > features.csv
 * Input lines: i,ax,ay,az,gx,gy,gz (raw counts); lines starting with '#' are comments,
 * "# reset" marks a FIFO reset (samples before and after are not consecutive).
 * Output: one line per 1 s window: window,first_sample,f0,f1,f2,f3,f4,q15
 * (q15 = P(moving) from the compiled-in model, -1 without one). */
#include <stdio.h>
#include <string.h>

#include "cp_imu.h"

int main(int argc, char **argv)
{
    FILE *in = argc > 1 && strcmp(argv[1], "-") ? fopen(argv[1], "r") : stdin;
    if (!in) { perror(argv[1]); return 1; }
    cp_imu_feat_t f;
    cp_imu_feat_init(&f);
    char line[256];
    unsigned long win = 0, first = 0, bad = 0;
    int have_first = 0;
    printf("# model: %s\n", cp_motion_model.source ? cp_motion_model.source : "none");
    printf("window,first_sample,acc_rms,gyro_rms,band_5_20,band_20_50,zcr,q15\n");
    while (fgets(line, sizeof line, in)) {
        if (line[0] == '#') {
            if (!strncmp(line, "# reset", 7)) { cp_imu_feat_restart(&f); have_first = 0; }
            continue;
        }
        unsigned long i;
        int v[6];
        if (sscanf(line, "%lu,%d,%d,%d,%d,%d,%d", &i, &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 7) {
            bad++;
            continue;
        }
        if (!have_first) { first = i; have_first = 1; }
        cp_imu_raw_t r = { (int16_t)v[0], (int16_t)v[1], (int16_t)v[2], (int16_t)v[3], (int16_t)v[4], (int16_t)v[5] };
        double o[CP_IMU_NFEAT];
        if (cp_imu_feat_push(&f, &r, o)) {
            printf("%lu,%lu,%.9g,%.9g,%.9g,%.9g,%.9g,%d\n", win++, first, o[0], o[1], o[2], o[3], o[4],
                   cp_motion_q15(&cp_motion_model, o));
            have_first = 0;
        }
    }
    if (bad) fprintf(stderr, "imu-features: %lu unreadable lines skipped\n", bad);
    return 0;
}
