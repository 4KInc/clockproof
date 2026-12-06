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
echo "cp-setup: $(id cpnotary); $(id cpuplink); $(id cpsampler)"
ls -ld /data/cp "$BIN"
