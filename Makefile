# Host (Mac) build: unit tests and the demo chain. QNX targets are built by
# scripts/build.sh inside the qnx800 Docker image.

CC      ?= cc
CFLAGS  ?= -O2 -g
CFLAGS  += -std=c11 -D_DEFAULT_SOURCE -D_DARWIN_C_SOURCE -Wall -Wextra -Werror \
           -Iinclude -Ithird_party/monocypher
MONO    := third_party/monocypher/monocypher.c third_party/monocypher/monocypher-ed25519.c
CORE    := src/cp_record.c src/cp_chain.c
PY      ?= .venv/bin/python

QCC      = qcc -Vgcc_ntoaarch64le
QCFLAGS  = -O2 -g -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter \
           -Iinclude -Ithird_party/monocypher
QOUT     = build/aarch64le
QTARGETS = $(QOUT)/hello

.DEFAULT_GOAL := host-test
.PHONY: host-test qnx demo clean

# ---- QNX (run through scripts/build.sh) ----
qnx: $(QTARGETS)

$(QOUT)/hello: src/hello.c src/rp1_gpio.c include/*.h
	@mkdir -p $(@D)
	$(QCC) $(QCFLAGS) -o $@ src/hello.c src/rp1_gpio.c

# ---- host ----

build/host/test_chain: host/test_chain.c $(CORE) $(MONO) include/*.h
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -Wno-unused-parameter -o $@ host/test_chain.c $(CORE) $(MONO)

host-test: build/host/test_chain
	./build/host/test_chain
	rm -rf build/host/demo && ./build/host/test_chain mkdemo build/host/demo build/host/demo.bin
	$(PY) tools/cp-verify.py build/host/demo.bin build/host/demo/key.pub --no-colour
	! $(PY) tools/cp-verify.py build/host/demo.bin build/host/demo/key.pub --tamper-demo --no-colour
	$(PY) -m unittest discover -s tools -p 'test_*.py' -v

clean:
	rm -rf build
