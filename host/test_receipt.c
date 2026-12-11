/* Host test for cp_receipt. `test_receipt emit SEEDFILE` prints, one per line as hex:
 * pubkey, key_id, R, commitment, sig(R), S, sig(S) for the fixed vector inputs in
 * tools/test_receipt.py; the Python test checks them against committed literals. */
#include <stdio.h>
#include <string.h>

#include "cp_receipt.h"
#include "monocypher.h"
#include "monocypher-ed25519.h"

static void hex(const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; i++) printf("%02x", p[i]);
    printf("\n");
}

static int load_seed(const char *path, uint8_t seed[32])
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    size_t n = fread(seed, 1, 32, f);
    fclose(f);
    return n == 32 ? 0 : -1;
}

static void fixed(const uint8_t kid[16], cp_receipt_t *r, cp_statement_t *s)
{
    memset(r, 0, sizeof *r);
    memset(s, 0, sizeof *s);
    r->status = 1;
    r->anchored_seq = s->anchored_seq = 0x0102030405ull;
    r->recv_time = 1790000000ull;
    r->km_a_mm = s->km_a_mm = 123456789ull;
    r->km_b_mm = s->km_b_mm = 123450000ull;
    for (int i = 0; i < 16; i++) r->device_id[i] = s->device_id[i] = (uint8_t)(0x10 + i);
    for (int i = 0; i < 32; i++) r->head_hash[i] = s->head_hash[i] = (uint8_t)(0x40 + i);
    memcpy(r->key_id, kid, 16);
    memcpy(s->key_id, kid, 16);
    s->issued_time = 1790000100ull;
    s->rollback_count = 2;
    s->fork_count = 1;
    s->latest_incident_time = 1790000050ull;
}

/* Statement signature from the committed Python vector (tools/test_receipt.py SIGS_HEX). */
static const char SIGS_HEX[] =
    "a08ba55b5ebd50479c2ecf57909d9fdfdcb9ffc3ab1f9147d776458fc2f2771b"
    "835f04a79ce622eeb7738ca8c5e0ee581f9ffdd3040d41f82be7e668fd03ea06";

static void unhex(const char *h, uint8_t *out, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        unsigned v;
        sscanf(h + 2 * i, "%2x", &v);
        out[i] = (uint8_t)v;
    }
}

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

static int emit(const char *seed_path)
{
    uint8_t seed[32], sk[64], pk[32], kid[16], R[CP_RECEIPT_SIZE], S[CP_STATEMENT_SIZE];
    uint8_t c[CP_COMMIT_SIZE], sr[64], ss[64];
    cp_receipt_t r;
    cp_statement_t s;

    if (load_seed(seed_path, seed)) { fprintf(stderr, "cannot read seed\n"); return 2; }
    crypto_ed25519_key_pair(sk, pk, seed);
    cp_regkey_id(pk, kid);
    fixed(kid, &r, &s);
    cp_receipt_pack(&r, R);
    cp_receipt_commit(R, c);
    {   /* sign over ctx || R exactly as cp_receipt_check_sig verifies */
        uint8_t m[22 + CP_RECEIPT_SIZE];
        memcpy(m, "clockproof-receipt-v1", 22);
        memcpy(m + 22, R, CP_RECEIPT_SIZE);
        crypto_ed25519_sign(sr, sk, m, sizeof m);
    }
    cp_statement_pack(&s, S);
    {
        uint8_t m[23 + CP_STATEMENT_SIZE];
        memcpy(m, "clockproof-headstmt-v1", 23);
        memcpy(m + 23, S, CP_STATEMENT_SIZE);
        crypto_ed25519_sign(ss, sk, m, sizeof m);
    }
    hex(pk, 32); hex(kid, 16); hex(R, CP_RECEIPT_SIZE); hex(c, 16); hex(sr, 64);
    hex(S, CP_STATEMENT_SIZE); hex(ss, 64);
    return 0;
}

static int selftest(void)
{
    uint8_t seed[32], sk[64], pk[32], kid[16], R[CP_RECEIPT_SIZE], S[CP_STATEMENT_SIZE], sig[64];
    cp_receipt_t r, r2;
    cp_statement_t s, s2;

    for (int i = 0; i < 32; i++) seed[i] = (uint8_t)(i * 7 + 0x41);
    crypto_ed25519_key_pair(sk, pk, seed);
    cp_regkey_id(pk, kid);
    fixed(kid, &r, &s);
    memset(&r2, 0, sizeof r2);
    memset(&s2, 0, sizeof s2);
    cp_receipt_pack(&r, R);
    cp_statement_pack(&s, S);
    CHECK(cp_receipt_unpack(R, &r2) == 0 && memcmp(&r, &r2, sizeof r) == 0);
    CHECK(cp_statement_unpack(S, &s2) == 0 && memcmp(&s, &s2, sizeof s) == 0);
    {   /* enroll_method rides in statement byte 5; method 1 round-trips, 0 is legacy bytes */
        uint8_t Sm[CP_STATEMENT_SIZE];
        cp_statement_t sm = s, sm2;
        CHECK(S[5] == 0);
        sm.enroll_method = 1;
        cp_statement_pack(&sm, Sm);
        CHECK(Sm[5] == 1 && memcmp(Sm + 6, S + 6, CP_STATEMENT_SIZE - 6) == 0 && memcmp(Sm, S, 5) == 0);
        CHECK(cp_statement_unpack(Sm, &sm2) == 0 && sm2.enroll_method == 1);
        Sm[6] = 1; /* reserved byte must stay zero */
        CHECK(cp_statement_unpack(Sm, &sm2) == -1);
    }
    {
        uint8_t m[22 + CP_RECEIPT_SIZE];
        memcpy(m, "clockproof-receipt-v1", 22);
        memcpy(m + 22, R, CP_RECEIPT_SIZE);
        crypto_ed25519_sign(sig, sk, m, sizeof m);
    }
    CHECK(cp_receipt_check_sig(R, sig, pk) == 0);
    CHECK(cp_statement_check_sig(S, sig, pk) != 0); /* wrong context */
    for (size_t b = 0; b < CP_RECEIPT_SIZE * 8; b++) {
        uint8_t m[CP_RECEIPT_SIZE];
        memcpy(m, R, sizeof m);
        m[b / 8] ^= (uint8_t)(1u << (b % 8));
        CHECK(cp_receipt_check_sig(m, sig, pk) != 0);
    }
    {   /* positive statement path: the Python-signed S must verify under the C context */
        uint8_t ssig[64], bad[CP_STATEMENT_SIZE];
        unhex(SIGS_HEX, ssig, 64);
        CHECK(cp_statement_check_sig(S, ssig, pk) == 0);
        CHECK(cp_receipt_check_sig(S, ssig, pk) != 0);
        memcpy(bad, S, sizeof bad);
        bad[50] ^= 1;
        CHECK(cp_statement_check_sig(bad, ssig, pk) != 0);
    }
    R[0] = 'X';
    CHECK(cp_receipt_unpack(R, &r2) == -1);
    return fails;
}

int main(int argc, char **argv)
{
    if (argc == 3 && strcmp(argv[1], "emit") == 0) return emit(argv[2]);
    int f = selftest();
    if (f == 0) printf("test_receipt: ok\n");
    return f != 0;
}
