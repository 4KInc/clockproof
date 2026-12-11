/* /dev/odo interface shared by odo-notary and its clients.
 *
 *   /dev/odo/km       read: odometer in km, e.g. "1234.567\n"
 *   /dev/odo/status   read: one line of JSON
 *   /dev/odo/chain    read: the export stream ("CLKPRF01" + public key + records),
 *                     seekable: record seq starts at CP_EXPORT_HDR + seq * CP_REC_SIZE
 *   /dev/odo/receipts read: the receipt sidecar, a flat file of 200-byte entries
 *                     (R || registry sig || registry pubkey), seekable; read-only like the rest
 *
 * Every write path (open for write, write, chmod, chown, utime, truncate,
 * unlink, rename, unknown devctl) is refused, and the refusal is signed into
 * the chain as TAMPER_ATTEMPT with the errno the client was given.
 */
#ifndef ODO_DCMD_H
#define ODO_DCMD_H

#include <stdint.h>

#define ODO_DIR      "/dev/odo"
#define ODO_KM       ODO_DIR "/km"
#define ODO_STATUS   ODO_DIR "/status"
#define ODO_CHAIN    ODO_DIR "/chain"
#define ODO_RECEIPTS ODO_DIR "/receipts"

/* A registry receipt is exactly this many bytes (CP_RECEIPT_ENTRY_SIZE). */
#define ODO_RECEIPT_LEN 200u

/* Errno returned for every refused write path, and stored in TAMPER_ATTEMPT. */
#define ODO_REFUSE_ERRNO EPERM

struct odo_anchor {
    uint64_t seq;        /* the registry acknowledged up to this seq */
    uint32_t recv_time;  /* registry receive time, Unix seconds, as it reported it */
    uint32_t reserved;
    uint32_t receipt_len; /* 0 = the registry sent no receipt, else exactly ODO_RECEIPT_LEN */
    uint8_t  receipt[ODO_RECEIPT_LEN]; /* the registry's receipt entry, relayed verbatim */
    uint32_t reserved2;
};

#ifdef __QNXNTO__
#include <devctl.h>
/* Force a checkpoint. Any client. */
#define DCMD_ODO_CHECKPOINT  __DION(_DCMD_MISC, 0xd1)
/* Record an anchor acknowledgement. Only the uplink's uid (odo-notary -A). */
#define DCMD_ODO_ANCHOR      __DIOT(_DCMD_MISC, 0xd2, struct odo_anchor)
#endif

#endif
