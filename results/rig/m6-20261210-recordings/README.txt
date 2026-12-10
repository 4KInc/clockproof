IMU training recordings for M6 (rig, 2026-12-10), from `odo-imu record -s 30`.
Columns: i,ax,ay,az,gx,gy,gz (raw MPU-6050 LSB; +-4 g = 8192 LSB/g, +-500 deg/s = 65.5 LSB/deg/s).
  motor-0..5  moving  (TT motor on, wheel spinning)
  still-0,1   still   (motor off, untouched)
  tapped-0,1  still   (motor off, box/table tapped)
  carried-0,1 still   (motor off, rig swayed/rotated)
Train: tools/train_motion.py --moving motor-*.csv --still still-*.csv tapped-*.csv carried-*.csv
       --out include/cp_motion_model_gen.h  -> held-out accuracy 0.957 at P>=0.9, 1/174 still called moving.
