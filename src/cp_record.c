/* Clockproof record format. See docs/FORMAT.md. */
#include "cp_record.h"

#include <string.h>

#include "monocypher.h"
#include "monocypher-ed25519.h"

static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static void put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static uint32_t get32(const uint8_t *p) { uint32_t v = 0; for (int i = 3; i >= 0; i--) v = (v << 8) | p[i]; return v; }
static uint64_t get64(const uint8_t *p) { uint64_t v = 0; for (int i = 7; i >= 0; i--) v = (v << 8) | p[i]; return v; }

void cp_record_pack_body(const cp_record_t *r, uint8_t b[CP_BODY_SIZE])
{
    memset(b, 0, CP_BODY_SIZE);
    put32(b + 0, CP_REC_MAGIC);
    uint16_t version = r->version ? r->version : CP_REC_VERSION;
    put16(b + 4, version);
    put16(b + 6, r->type);
    put64(b + 8, r->seq);
    put64(b + 16, r->boot_id);
    put64(b + 24, r->mono_ns);
    put64(b + 32, r->ticks_a);
    put64(b + 40, r->ticks_b);
    put64(b + 48, r->dist_mm);
    put64(b + 56, r->dist_b_mm);
    put16(b + 64, (uint16_t)r->motion_q15);
    put16(b + 66, r->flags);
    put32(b + 68, r->aux);
    put64(b + 72, r->aux2);
    memcpy(b + 80, r->prev_hash, CP_HASH_SIZE);
    if (version >= 2)
        memcpy(b + 112, r->device_id, CP_DEVICE_ID_SIZE); /* v1: reserved, zero */
}

void cp_record_pack(const cp_record_t *r, uint8_t out[CP_REC_SIZE])
{
    cp_record_pack_body(r, out);
    memcpy(out + CP_BODY_SIZE, r->sig, CP_SIG_SIZE);
}

int cp_record_unpack(const uint8_t b[CP_REC_SIZE], cp_record_t *r)
{
    memset(r, 0, sizeof *r);
    uint16_t version = get16(b + 4);
    if (get32(b + 0) != CP_REC_MAGIC || version < 1 || version > CP_REC_VERSION)
        return -1;
    if (version == 1)
        for (int i = 112; i < 128; i++)
            if (b[i] != 0)
                return -1;
    r->version = version;
    r->type = get16(b + 6);
    r->seq = get64(b + 8);
    r->boot_id = get64(b + 16);
    r->mono_ns = get64(b + 24);
    r->ticks_a = get64(b + 32);
    r->ticks_b = get64(b + 40);
    r->dist_mm = get64(b + 48);
    r->dist_b_mm = get64(b + 56);
    r->motion_q15 = (int16_t)get16(b + 64);
    r->flags = get16(b + 66);
    r->aux = get32(b + 68);
    r->aux2 = get64(b + 72);
    memcpy(r->prev_hash, b + 80, CP_HASH_SIZE);
    if (version >= 2)
        memcpy(r->device_id, b + 112, CP_DEVICE_ID_SIZE);
    memcpy(r->sig, b + CP_BODY_SIZE, CP_SIG_SIZE);
    return 0;
}

void cp_record_hash(const cp_record_t *r, uint8_t hash[CP_HASH_SIZE])
{
    uint8_t body[CP_BODY_SIZE];
    cp_record_pack_body(r, body);
    crypto_blake2b(hash, CP_HASH_SIZE, body, CP_BODY_SIZE);
}

void cp_record_sign(cp_record_t *r, const uint8_t sk[CP_SK_SIZE])
{
    uint8_t body[CP_BODY_SIZE];
    cp_record_pack_body(r, body);
    crypto_ed25519_sign(r->sig, sk, body, CP_BODY_SIZE);
}

int cp_record_check(const cp_record_t *r, const uint8_t pk[CP_PK_SIZE])
{
    uint8_t body[CP_BODY_SIZE];
    cp_record_pack_body(r, body);
    return crypto_ed25519_check(r->sig, pk, body, CP_BODY_SIZE) == 0 ? 0 : -1;
}

const char *cp_type_name(uint16_t t)
{
    static const char *names[] = {
        "?", "GENESIS", "CHECKPOINT", "GAP", "RESUME", "POWERLOSS", "SHUTDOWN",
        "TAMPER_ATTEMPT", "BLOCKER_SUSPECT", "SENSOR_MISMATCH", "CONFIG", "BOOT",
        "BLOCKER_CLEAR", "ANCHORED", "COUNTER_RESET", "SCALED_FEED", "SCALED_FEED_CLEAR",
        "TAMPER_SUMMARY", "RECEIPT_REJECTED",
    };
    return t <= CP_TYPE_MAX ? names[t] : "?";
}

uint32_t cp_crc32(const uint8_t *p, size_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return c ^ 0xFFFFFFFFu;
}

void cp_device_id(const char *vin, uint8_t id[CP_DEVICE_ID_SIZE])
{
    crypto_blake2b_ctx ctx;
    crypto_blake2b_init(&ctx, CP_DEVICE_ID_SIZE);
    crypto_blake2b_update(&ctx, (const uint8_t *)"CPDEV1:", 7);
    crypto_blake2b_update(&ctx, (const uint8_t *)vin, strlen(vin));
    crypto_blake2b_final(&ctx, id);
}
