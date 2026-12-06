/* Clockproof chain storage: chain.log + alternating head files. See docs/FORMAT.md. */
#ifndef CP_CHAIN_H
#define CP_CHAIN_H

#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#include "cp_record.h"

#define CP_HEAD_MAGIC 0x44485043u /* "CPHD" */
#define CP_HEAD_SIZE  64u

enum {
    CP_OK = 0,
    CP_ERR_IO = -1,       /* errno is set */
    CP_ERR_CORRUPT = -2,  /* chain does not match its head: refuse, keep the evidence */
    CP_ERR_KEY = -3,      /* key file missing, wrong size, or doesn't match key.pub */
    CP_ERR_ARG = -4,
    CP_ERR_VERSION = -5,  /* chain on disk is an older format: never extended */
};

typedef struct {
    int      fd;
    char     dir[256];
    uint8_t  sk[CP_SK_SIZE];
    uint8_t  pk[CP_PK_SIZE];
    uint8_t  device_id[CP_DEVICE_ID_SIZE]; /* from GENESIS; set by the caller before writing GENESIS */
    uint64_t n;                /* records in the chain = next seq */
    uint64_t head_counter;     /* counter for the next head write */
    cp_record_t last;          /* valid when n > 0 */
    uint8_t  last_hash[CP_HASH_SIZE];
} cp_chain_t;

typedef struct {
    uint64_t records;          /* valid records found */
    uint64_t dropped_bytes;    /* unconfirmed tail removed on open */
    int      head_valid;       /* a valid head file was found */
    uint64_t head_seq;
} cp_open_info_t;

/* Load the signing key from <dir>/key (32-byte seed, mode 0400). If create is
 * non-zero and no key exists, make one from /dev/urandom and also write
 * <dir>/key.pub (mode 0444). */
int cp_key_load(const char *dir, int create, uint8_t sk[CP_SK_SIZE], uint8_t pk[CP_PK_SIZE]);

/* Open (creating if needed) <dir>/chain.log and recover it. The key is copied
 * in. Every record is re-verified; a chain that disagrees with its newest valid
 * head returns CP_ERR_CORRUPT and nothing on disk is changed. */
int cp_chain_open(cp_chain_t *c, const char *dir,
                  const uint8_t sk[CP_SK_SIZE], const uint8_t pk[CP_PK_SIZE],
                  cp_open_info_t *info);

/* Fill in version, seq, prev_hash and device_id, sign, append, fsync, then
 * write the next head and fsync. The caller fills the content fields. For
 * GENESIS (n == 0) prev_hash is the public key and c->device_id must be set.
 * On success *r holds the signed record as written. */
int cp_chain_append(cp_chain_t *c, cp_record_t *r);

/* Size of the export stream: "CLKPRF01" + public key + all records. */
uint64_t cp_chain_export_size(const cp_chain_t *c);
/* Copy up to len bytes of the export stream from offset off. Returns bytes
 * copied (0 at end) or -1. */
ssize_t cp_chain_export_read(const cp_chain_t *c, uint64_t off, void *buf, size_t len);

/* Read back record seq (< c->n). Records were verified by cp_chain_open or
 * written by this process. */
int cp_chain_read(const cp_chain_t *c, uint64_t seq, cp_record_t *r);

void cp_chain_close(cp_chain_t *c);

#endif
