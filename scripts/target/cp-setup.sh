#!/bin/sh
# One-time setup ON THE PI, as root:  sudo sh ~qnxuser/cp/cp-setup.sh
# Service users, the notary's private directory, and a root-owned copy of the
# programs that the service users can run (they cannot enter ~qnxuser).
set -eu
CP=/data/home/qnxuser/cp
BIN=/data/opt/clockproof

user() { # name uid
    grep -q "^$1:" /etc/group || addgroup -S -g "$2" "$1"
    id "$1" >/dev/null 2>&1 || adduser -S -D -H -h /nonexistent -s /bin/false -u "$2" -G "$1" "$1"
}
user cpnotary 2101
user cpuplink 2102
user cpsampler 2103

mkdir -p /data/cp "$BIN"
chown cpnotary:cpnotary /data/cp
chmod 700 /data/cp
chmod 755 /data/opt "$BIN"

# The registry's PUBLIC key, pinned: root-owned and read-only, so the notary (cpnotary)
# can read it but never change what it trusts. Public key only; no secret is involved.
if [ -f "$CP/registry.pub" ]; then
    cp "$CP/registry.pub" /data/cp/registry.pub
    chown 0:0 /data/cp/registry.pub
    chmod 0444 /data/cp/registry.pub
else
    echo "cp-setup: no $CP/registry.pub (copy examples/registry.pub there): notary stays unprovisioned"
fi
echo "cp-setup: $(id cpnotary); $(id cpuplink); $(id cpsampler)"
ls -ld /data/cp "$BIN"
ls -l /data/cp/registry.pub 2>/dev/null || true
