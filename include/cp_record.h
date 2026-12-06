/* Clockproof record format. See docs/FORMAT.md. */
#ifndef CP_RECORD_H
#define CP_RECORD_H

#include <stddef.h>
#include <stdint.h>

#define CP_REC_MAGIC     0x46525043u /* "CPRF" */
#define CP_REC_VERSION   1u
#define CP_BODY_SIZE     128u
#define CP_SIG_SIZE      64u
#define CP_REC_SIZE      (CP_BODY_SIZE + CP_SIG_SIZE)
#define CP_HASH_SIZE     32u
#define CP_PK_SIZE       32u
#define CP_SK_SIZE       64u

#define CP_EXPORT_MAGIC  "CLKPRF01"
#define CP_EXPORT_HDR    (8u + CP_PK_SIZE)

enum cp_type {
    CP_GENESIS = 1,
    CP_CHECKPOINT = 2,
    CP_GAP = 3,
    CP_RESUME = 4,
    CP_POWERLOSS = 5,
    CP_SHUTDOWN = 6,
    CP_TAMPER_ATTEMPT = 7,
    CP_BLOCKER_SUSPECT = 8,
    CP_SENSOR_MISMATCH = 9,
    CP_CONFIG = 10,
    CP_BOOT = 11,
    CP_BLOCKER_CLEAR = 12,
};
#define CP_TYPE_MAX 12

#define CP_FLAG_BLOCKER_ACTIVE 0x0001u
#define CP_FLAG_NO_IMU         0x0002u
#define CP_FLAGS_KNOWN         0x0003u

typedef struct {
    uint16_t type;
    uint64_t seq;
    uint64_t boot_id;
    uint64_t mono_ns;
    uint64_t ticks_a;
    uint64_t ticks_b;
    uint64_t dist_mm;
    uint64_t dist_b_mm;
    int16_t  motion_q15;
    uint16_t flags;
    uint32_t aux;
    uint64_t aux2;
    uint8_t  prev_hash[CP_HASH_SIZE];
    uint8_t  sig[CP_SIG_SIZE];
} cp_record_t;

/* Serialise the 128-byte body (magic, version and reserved are filled in). */
void cp_record_pack_body(const cp_record_t *r, uint8_t body[CP_BODY_SIZE]);
/* Body + signature. */
void cp_record_pack(const cp_record_t *r, uint8_t out[CP_REC_SIZE]);
/* Returns 0, or -1 if magic, version or reserved bytes are wrong. */
int  cp_record_unpack(const uint8_t in[CP_REC_SIZE], cp_record_t *r);

void cp_record_hash(const cp_record_t *r, uint8_t hash[CP_HASH_SIZE]);
void cp_record_sign(cp_record_t *r, const uint8_t sk[CP_SK_SIZE]);
/* Returns 0 if the signature is valid. */
int  cp_record_check(const cp_record_t *r, const uint8_t pk[CP_PK_SIZE]);

const char *cp_type_name(uint16_t type);

uint32_t cp_crc32(const uint8_t *p, size_t n);

#endif
