# Host (Mac) build: unit tests and the demo chain. QNX targets are built by
# scripts/build.sh inside the qnx800 Docker image.

CC      ?= cc
CFLAGS  ?= -O2 -g
CFLAGS  += -std=c11 -D_DEFAULT_SOURCE -D_DARWIN_C_SOURCE -Wall -Wextra -Werror \
           -Iinclude -Ithird_party/monocypher
MONO    := third_party/monocypher/monocypher.c third_party/monocypher/monocypher-ed25519.c
CORE    := src/cp_record.c src/cp_chain.c src/cp_receipt.c src/cp_sidecar.c
NOTARY  := src/cp_notary.c src/cp_ratio.c
PY      ?= .venv/bin/python

QCC      = qcc -Vgcc_ntoaarch64le
QCFLAGS  = -O2 -g -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter \
           -Iinclude -Ithird_party/monocypher
QOUT     = build/aarch64le
QTARGETS = $(QOUT)/hello $(QOUT)/odo-sampler $(QOUT)/odo-ticks $(QOUT)/odo-load \
           $(QOUT)/odo-notary $(QOUT)/odo-uplink $(QOUT)/odo-ctl $(QOUT)/odo-imu \
           $(QOUT)/cp-typed build/secpol.bin

.DEFAULT_GOAL := host-test
.PHONY: host-test qnx demo clean

# ---- QNX (run through scripts/build.sh) ----
qnx: $(QTARGETS)

$(QOUT)/hello: src/hello.c src/rp1_gpio.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/hello.c src/rp1_gpio.c

$(QOUT)/odo-sampler: src/odo_sampler.c src/rp1_gpio.c src/cp_rt.c src/cp_shm.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_sampler.c src/rp1_gpio.c src/cp_rt.c src/cp_shm.c

$(QOUT)/odo-ticks: src/odo_ticks.c src/cp_shm.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_ticks.c src/cp_shm.c

$(QOUT)/odo-load: src/odo_load.c src/cp_rt.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_load.c src/cp_rt.c

IMU     := src/cp_imu.c src/cp_mpu6050.c src/i2c_bus.c

$(QOUT)/odo-notary: src/odo_notary.c $(NOTARY) $(CORE) $(MONO) $(IMU) src/cp_rt.c src/cp_shm.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_notary.c $(NOTARY) $(CORE) $(MONO) $(IMU) src/cp_rt.c src/cp_shm.c -lm

# TEST/DEMO ONLY: notary that holds 30 s in the fsync->ANCHORED gap (-DCP_FAULT_PULL) for the
# Step 4 power-pull demo. Deliberately NOT in QTARGETS, so `make qnx` never builds it. Build
# explicitly: scripts/build.sh build/aarch64le/odo-notary-faultpull
$(QOUT)/odo-notary-faultpull: src/odo_notary.c $(NOTARY) $(CORE) $(MONO) $(IMU) src/cp_rt.c src/cp_shm.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -DCP_FAULT_PULL -o $@ src/odo_notary.c $(NOTARY) $(CORE) $(MONO) $(IMU) src/cp_rt.c src/cp_shm.c -lm

$(QOUT)/odo-imu: src/odo_imu.c $(IMU) src/cp_shm.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_imu.c $(IMU) src/cp_shm.c -lm

$(QOUT)/odo-ctl: src/odo_ctl.c include/odo_dcmd.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_ctl.c

$(QOUT)/odo-uplink: src/odo_uplink.c src/cp_record.c $(MONO) include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/odo_uplink.c src/cp_record.c $(MONO) -lsocket

$(QOUT)/cp-typed: src/cp_typed.c
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/cp_typed.c

# D6: the security policy, compiled by the SDP's host tool. -m (mutable): while the
# policy is being tuned, a new version can be pushed without a reboot.
build/secpol.bin: policy/clockproof.pol
	@mkdir -p $(@D)
	secpolcompile -m -o $@ policy/clockproof.pol

# ---- host ----

build/host/test_chain: host/test_chain.c $(CORE) $(MONO) include/*.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -Wno-unused-parameter -o $@ host/test_chain.c $(CORE) $(MONO)

build/host/test_notary: host/test_notary.c $(NOTARY) $(CORE) $(MONO) include/*.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -Wno-unused-parameter -o $@ host/test_notary.c $(NOTARY) $(CORE) $(MONO) -lm

build/host/test_receipt: host/test_receipt.c $(CORE) $(MONO) include/*.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -Wno-unused-parameter -o $@ host/test_receipt.c $(CORE) $(MONO)

build/host/odo-uplink: src/odo_uplink.c src/cp_record.c $(MONO) include/*.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ src/odo_uplink.c src/cp_record.c $(MONO)

build/host/test_imu: host/test_imu.c src/cp_imu.c include/cp_imu.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ host/test_imu.c src/cp_imu.c -lm

build/host/imu-features: host/imu_features.c src/cp_imu.c include/cp_imu.h $(wildcard include/cp_motion_model_gen.h)
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ host/imu_features.c src/cp_imu.c -lm

build/host/test_tick: host/test_tick.c include/cp_tick.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -o $@ host/test_tick.c

host-test: build/host/test_chain build/host/test_tick build/host/test_notary build/host/odo-uplink \
           build/host/test_imu build/host/imu-features build/host/test_receipt
	./build/host/test_tick
	./build/host/test_imu
	./build/host/test_chain
	./build/host/test_notary
	./build/host/test_receipt
	rm -rf build/host/notary-demo && ./build/host/test_notary mkdemo build/host/notary-demo build/host/notary-demo.bin
	$(PY) tools/cp-verify.py build/host/notary-demo.bin build/host/notary-demo/key.pub --no-colour
	rm -rf build/host/demo && ./build/host/test_chain mkdemo build/host/demo build/host/demo.bin
	$(PY) tools/cp-verify.py build/host/demo.bin build/host/demo/key.pub --no-colour
	! $(PY) tools/cp-verify.py build/host/demo.bin build/host/demo/key.pub --tamper-demo --no-colour
	$(PY) -m unittest discover -s tools -p 'test_*.py' -v
	$(PY) tools/cp-claims.py

clean:
	rm -rf build
