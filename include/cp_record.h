/* Clockproof record format. See docs/FORMAT.md. */
#ifndef CP_RECORD_H
#define CP_RECORD_H

#include <stddef.h>
#include <stdint.h>

#define CP_REC_MAGIC     0x46525043u /* "CPRF" */
#define CP_REC_VERSION   2u  /* written by this code; version 1 is still read */
#define CP_DEVICE_ID_SIZE 16u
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
    /* format version 2 */
    CP_ANCHORED = 13,
    CP_COUNTER_RESET = 14,
    CP_SCALED_FEED = 15,
    CP_SCALED_FEED_CLEAR = 16,
    CP_TAMPER_SUMMARY = 17,
    CP_RECEIPT_REJECTED = 18,
};
#define CP_TYPE_MAX    18
#define CP_TYPE_MAX_V1 12

#define CP_FLAG_BLOCKER_ACTIVE 0x0001u
#define CP_FLAG_NO_IMU         0x0002u
#define CP_FLAG_SCALED_ACTIVE  0x0004u  /* v2 */
#define CP_FLAG_RECEIPT        0x0008u  /* v2: ANCHORED carries a registry receipt commitment in ticks_a/ticks_b */
#define CP_FLAGS_KNOWN_V1      0x0003u
#define CP_FLAGS_KNOWN         0x000fu

/* TAMPER_ATTEMPT aux2 (v2): uid | path << 32 | errno returned << 48 */
#define CP_TAMPER_AUX2(uid, path, err) \
    ((uint64_t)(uint32_t)(uid) | ((uint64_t)((path) & 0xffffu) << 32) | ((uint64_t)((err) & 0xffffu) << 48))

typedef struct {
    uint16_t version;          /* 0 when building a record = CP_REC_VERSION */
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
    uint8_t  prev_hash[CP_HASH_SIZE]; /* v2 GENESIS: the device public key */
    uint8_t  device_id[CP_DEVICE_ID_SIZE]; /* v2; zero in v1 */
    uint8_t  sig[CP_SIG_SIZE];
} cp_record_t;

/* Serialise the 128-byte body. version 0 is written as CP_REC_VERSION. */
void cp_record_pack_body(const cp_record_t *r, uint8_t body[CP_BODY_SIZE]);
/* Body + signature. */
void cp_record_pack(const cp_record_t *r, uint8_t out[CP_REC_SIZE]);
/* Returns 0, or -1 if magic or version is wrong, or v1 reserved bytes are not zero. */
int  cp_record_unpack(const uint8_t in[CP_REC_SIZE], cp_record_t *r);

void cp_record_hash(const cp_record_t *r, uint8_t hash[CP_HASH_SIZE]);
void cp_record_sign(cp_record_t *r, const uint8_t sk[CP_SK_SIZE]);
/* Returns 0 if the signature is valid. */
int  cp_record_check(const cp_record_t *r, const uint8_t pk[CP_PK_SIZE]);

const char *cp_type_name(uint16_t type);

uint32_t cp_crc32(const uint8_t *p, size_t n);

/* Device ID = BLAKE2b-128("CPDEV1:" || vin). See docs/FORMAT.md. */
void cp_device_id(const char *vin, uint8_t id[CP_DEVICE_ID_SIZE]);

#endif
