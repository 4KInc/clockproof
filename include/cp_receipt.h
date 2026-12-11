/* Registry receipt and head-statement: canonical encodings, commitment, signature
 * check. Byte-identical to tools/cpreceipt.py (see tools/test_receipt.py).
 * Domain separation is by NUL-terminated context prefix. All integers little-endian. */
#ifndef CP_RECEIPT_H
#define CP_RECEIPT_H

#include <stdint.h>

#define CP_RECEIPT_SIZE       104u
#define CP_STATEMENT_SIZE     120u
#define CP_RECEIPT_ENTRY_SIZE 200u /* R || sig(64) || registry pubkey(32) */
#define CP_COMMIT_SIZE        16u
#define CP_KEYID_SIZE         16u

typedef struct {
    uint8_t  status; /* 1=OK 2=ROLLBACK 3=FORK */
    uint64_t anchored_seq, recv_time, km_a_mm, km_b_mm;
    uint8_t  device_id[16];
    uint8_t  head_hash[32];
    uint8_t  key_id[16];
} cp_receipt_t;

typedef struct {
    uint8_t  device_id[16];
    uint64_t anchored_seq;
    uint8_t  head_hash[32];
    uint64_t km_a_mm, km_b_mm, issued_time;
    uint32_t rollback_count, fork_count;
    uint64_t latest_incident_time;
    uint8_t  key_id[16];
    uint8_t  enroll_method; /* statement byte 5: 0 = VIN presented, 1 = VIN hash only */
} cp_statement_t;

void cp_receipt_pack(const cp_receipt_t *r, uint8_t out[CP_RECEIPT_SIZE]);
/* 0 on success, -1 on bad magic/version/reserved. */
int  cp_receipt_unpack(const uint8_t in[CP_RECEIPT_SIZE], cp_receipt_t *r);
/* BLAKE2b("clockproof-receipt-v1\0" || R) truncated to 16 bytes. */
void cp_receipt_commit(const uint8_t R[CP_RECEIPT_SIZE], uint8_t out[CP_COMMIT_SIZE]);
/* BLAKE2b("clockproof-regkey\0" || pub) truncated to 16 bytes. */
void cp_regkey_id(const uint8_t pub[32], uint8_t out[CP_KEYID_SIZE]);
/* ed25519 over "clockproof-receipt-v1\0" || R. 0 if valid. */
int  cp_receipt_check_sig(const uint8_t R[CP_RECEIPT_SIZE], const uint8_t sig[64],
                          const uint8_t pub[32]);

void cp_statement_pack(const cp_statement_t *s, uint8_t out[CP_STATEMENT_SIZE]);
int  cp_statement_unpack(const uint8_t in[CP_STATEMENT_SIZE], cp_statement_t *s);
/* ed25519 over "clockproof-headstmt-v1\0" || S. 0 if valid. */
int  cp_statement_check_sig(const uint8_t S[CP_STATEMENT_SIZE], const uint8_t sig[64],
                            const uint8_t pub[32]);

#endif
