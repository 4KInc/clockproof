/* Registry receipt and head-statement encodings. See include/cp_receipt.h. */
#include "cp_receipt.h"

#include <string.h>

#include "monocypher.h"
#include "monocypher-ed25519.h"

static const uint8_t RECEIPT_CTX[]   = "clockproof-receipt-v1"; /* sizeof includes the NUL */
static const uint8_t STATEMENT_CTX[] = "clockproof-headstmt-v1";
static const uint8_t KEYID_CTX[]     = "clockproof-regkey";

#define MAX_MSG (sizeof(STATEMENT_CTX) + CP_STATEMENT_SIZE)

static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static void put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint32_t get32(const uint8_t *p) { uint32_t v = 0; for (int i = 3; i >= 0; i--) v = v << 8 | p[i]; return v; }
static uint64_t get64(const uint8_t *p) { uint64_t v = 0; for (int i = 7; i >= 0; i--) v = v << 8 | p[i]; return v; }

/* msg = ctx (with its NUL) || data, into buf; returns length. */
static size_t with_ctx(uint8_t *buf, const uint8_t *ctx, size_t ctx_len, const uint8_t *data, size_t n)
{
    memcpy(buf, ctx, ctx_len);
    memcpy(buf + ctx_len, data, n);
    return ctx_len + n;
}

static void hash16(const uint8_t *ctx, size_t ctx_len, const uint8_t *data, size_t n, uint8_t out[16])
{
    uint8_t buf[MAX_MSG];
    size_t len = with_ctx(buf, ctx, ctx_len, data, n);
    crypto_blake2b(out, 16, buf, len);
}

static int check(const uint8_t *ctx, size_t ctx_len, const uint8_t *data, size_t n,
                 const uint8_t sig[64], const uint8_t pub[32])
{
    uint8_t buf[MAX_MSG];
    size_t len = with_ctx(buf, ctx, ctx_len, data, n);
    return crypto_ed25519_check(sig, pub, buf, len);
}

void cp_receipt_pack(const cp_receipt_t *r, uint8_t out[CP_RECEIPT_SIZE])
{
    memset(out, 0, CP_RECEIPT_SIZE);
    memcpy(out, "CPRC", 4);
    out[4] = 1;
    out[5] = r->status;
    put64(out + 8, r->anchored_seq);
    put64(out + 16, r->recv_time);
    put64(out + 24, r->km_a_mm);
    put64(out + 32, r->km_b_mm);
    memcpy(out + 40, r->device_id, 16);
    memcpy(out + 56, r->head_hash, 32);
    memcpy(out + 88, r->key_id, 16);
}

int cp_receipt_unpack(const uint8_t in[CP_RECEIPT_SIZE], cp_receipt_t *r)
{
    if (memcmp(in, "CPRC", 4) != 0 || in[4] != 1 || in[6] != 0 || in[7] != 0) return -1;
    r->status = in[5];
    r->anchored_seq = get64(in + 8);
    r->recv_time = get64(in + 16);
    r->km_a_mm = get64(in + 24);
    r->km_b_mm = get64(in + 32);
    memcpy(r->device_id, in + 40, 16);
    memcpy(r->head_hash, in + 56, 32);
    memcpy(r->key_id, in + 88, 16);
    return 0;
}

void cp_receipt_commit(const uint8_t R[CP_RECEIPT_SIZE], uint8_t out[CP_COMMIT_SIZE])
{
    hash16(RECEIPT_CTX, sizeof RECEIPT_CTX, R, CP_RECEIPT_SIZE, out);
}

void cp_regkey_id(const uint8_t pub[32], uint8_t out[CP_KEYID_SIZE])
{
    hash16(KEYID_CTX, sizeof KEYID_CTX, pub, 32, out);
}

int cp_receipt_check_sig(const uint8_t R[CP_RECEIPT_SIZE], const uint8_t sig[64], const uint8_t pub[32])
{
    return check(RECEIPT_CTX, sizeof RECEIPT_CTX, R, CP_RECEIPT_SIZE, sig, pub);
}

void cp_statement_pack(const cp_statement_t *s, uint8_t out[CP_STATEMENT_SIZE])
{
    memset(out, 0, CP_STATEMENT_SIZE);
    memcpy(out, "CPHS", 4);
    out[4] = 1;
    out[5] = s->enroll_method; /* 0 = VIN presented, 1 = VIN hash only; bytes 6-7 reserved */
    memcpy(out + 8, s->device_id, 16);
    put64(out + 24, s->anchored_seq);
    memcpy(out + 32, s->head_hash, 32);
    put64(out + 64, s->km_a_mm);
    put64(out + 72, s->km_b_mm);
    put64(out + 80, s->issued_time);
    put32(out + 88, s->rollback_count);
    put32(out + 92, s->fork_count);
    put64(out + 96, s->latest_incident_time);
    memcpy(out + 104, s->key_id, 16);
}

int cp_statement_unpack(const uint8_t in[CP_STATEMENT_SIZE], cp_statement_t *s)
{
    if (memcmp(in, "CPHS", 4) != 0 || in[4] != 1 || in[6] || in[7]) return -1;
    s->enroll_method = in[5];
    memcpy(s->device_id, in + 8, 16);
    s->anchored_seq = get64(in + 24);
    memcpy(s->head_hash, in + 32, 32);
    s->km_a_mm = get64(in + 64);
    s->km_b_mm = get64(in + 72);
    s->issued_time = get64(in + 80);
    s->rollback_count = get32(in + 88);
    s->fork_count = get32(in + 92);
    s->latest_incident_time = get64(in + 96);
    memcpy(s->key_id, in + 104, 16);
    return 0;
}

int cp_statement_check_sig(const uint8_t S[CP_STATEMENT_SIZE], const uint8_t sig[64], const uint8_t pub[32])
{
    return check(STATEMENT_CTX, sizeof STATEMENT_CTX, S, CP_STATEMENT_SIZE, sig, pub);
}
