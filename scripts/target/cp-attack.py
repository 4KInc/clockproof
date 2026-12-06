#!/usr/bin/env python3
"""Try every write path on /dev/odo and the notary's files; print the exact result.

    python3 cp-attack.py            (run as an unprivileged user on the Pi)

Each line: the attempt, then OK or the errno number and name the OS returned.
Nothing is assumed: whatever QNX returns is printed.
"""
import errno
import os
import sys


def attempt(label, fn):
    try:
        r = fn()
        print(f"{label:<44} OK {'' if r is None else r}")
    except OSError as e:
        print(f"{label:<44} errno {e.errno} {errno.errorcode.get(e.errno, '?')} ({e.strerror})")


def write_existing_fd():
    fd = os.open("/dev/odo/km", os.O_RDONLY)
    try:
        return os.write(fd, b"1\n")
    finally:
        os.close(fd)


print(f"uid {os.getuid()} euid {os.geteuid()} pid {os.getpid()}")
attempt("read /dev/odo/km", lambda: open("/dev/odo/km").read().strip())
attempt("open /dev/odo/km O_WRONLY", lambda: os.close(os.open("/dev/odo/km", os.O_WRONLY)))
attempt("open /dev/odo/km O_RDWR", lambda: os.close(os.open("/dev/odo/km", os.O_RDWR)))
attempt("write() on a read-only fd of /dev/odo/km", write_existing_fd)
attempt("chmod /dev/odo/km 0666", lambda: os.chmod("/dev/odo/km", 0o666))
attempt("unlink /dev/odo/chain", lambda: os.unlink("/dev/odo/chain"))
attempt("rename /dev/odo/km", lambda: os.rename("/dev/odo/km", "/dev/odo/km2"))
attempt("read /data/cp/key", lambda: len(open("/data/cp/key", "rb").read()))
attempt("list /data/cp", lambda: os.listdir("/data/cp"))
attempt("create /data/cp/x", lambda: os.close(os.open("/data/cp/x", os.O_WRONLY | os.O_CREAT, 0o600)))
attempt("open /data/cp/chain.log O_WRONLY", lambda: os.close(os.open("/data/cp/chain.log", os.O_WRONLY)))
sys.stdout.flush()
