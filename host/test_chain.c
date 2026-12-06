/* Host tests for the record format and chain storage.
 *
 *   test_chain                 run the unit tests (temp dirs, cleaned up)
 *   test_chain mkdemo <dir> <out.bin>
 *                              write a demo chain in <dir> with a fresh key,
 *                              export it to <out.bin> (pubkey at <dir>/key.pub)
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "cp_chain.h"
#include "cp_record.h"
#include "monocypher-ed25519.h"

static int failures, checks;
#define CHECK(cond) do { checks++; if (!(cond)) { failures++; \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); } } while (0)

static void mkdtemp_or_die(char *tmpl)
{
    if (!mkdtemp(tmpl)) { perror("mkdtemp"); exit(2); }
}

static void rm_dir(const char *dir)
{
    const char *names[] = {"key", "key.pub", "chain.log", "head.A", "head.B"};
    char p[512];
    for (size_t i = 0; i < sizeof names / sizeof *names; i++) {
        snprintf(p, sizeof p, "%s/%s", dir, names[i]);
        unlink(p);
    }
    rmdir(dir);
}

static void flip_byte(const char *dir, const char *name, off_t off)
{
    char p[512];
    uint8_t b;
    snprintf(p, sizeof p, "%s/%s", dir, name);
    int fd = open(p, O_RDWR);
    if (fd < 0 || pread(fd, &b, 1, off) != 1) { perror(p); exit(2); }
    b ^= 0x01;
    if (pwrite(fd, &b, 1, off) != 1) { perror(p); exit(2); }
    close(fd);
}

static off_t file_size(const char *dir, const char *name)
{
    char p[512];
    struct stat st;
    snprintf(p, sizeof p, "%s/%s", dir, name);
    return stat(p, &st) == 0 ? st.st_size : -1;
}

/* Simple driver state, mirroring what the notary will do. */
typedef struct {
    cp_chain_t c;
    uint64_t boot_id, mono, ta, tb, base_mm, base_b_mm, um_per_tick;
} sim_t;

static int emit(sim_t *s, uint16_t type, uint32_t aux, uint64_t aux2, uint16_t flags)
{
    cp_record_t r;
    memset(&r, 0, sizeof r);
    r.type = type;
    r.boot_id = s->boot_id;
    r.mono_ns = s->mono;
    r.ticks_a = s->ta;
    r.ticks_b = s->tb;
    r.dist_mm = s->base_mm + s->ta * s->um_per_tick / 1000;
    r.dist_b_mm = s->base_b_mm + s->tb * s->um_per_tick / 1000;
    r.motion_q15 = -1;
    r.flags = flags | CP_FLAG_NO_IMU;
    r.aux = aux;
    r.aux2 = aux2;
    return cp_chain_append(&s->c, &r);
}

static void drive(sim_t *s, uint64_t ticks_a, uint64_t ticks_b, uint64_t ns)
{
    s->ta += ticks_a;
    s->tb += ticks_b;
    s->mono += ns;
}

static void new_boot(sim_t *s)
{
    s->base_mm = s->c.last.dist_mm;
    s->base_b_mm = s->c.last.dist_b_mm;
    s->ta = s->tb = 0;
    s->mono = 5000000000ull; /* 5 s after power-on */
    s->boot_id++;
}

/* ---- tests ---- */

static void test_record_roundtrip(void)
{
    uint8_t seed[32], sk[64], pk[32], buf[CP_REC_SIZE];
    for (int i = 0; i < 32; i++) seed[i] = (uint8_t)i;
    crypto_ed25519_key_pair(sk, pk, seed);

    cp_record_t r, u;
    memset(&r, 0, sizeof r);
    r.type = CP_CHECKPOINT; r.seq = 7; r.boot_id = 2; r.mono_ns = 123456789;
    r.ticks_a = 1000; r.ticks_b = 1001; r.dist_mm = 0x0102030405060708ull; r.dist_b_mm = 99;
    r.motion_q15 = -1; r.flags = 3; r.aux = 0xdeadbeef; r.aux2 = 0xfeedfacecafebeefull;
    memset(r.prev_hash, 0xab, sizeof r.prev_hash);
    cp_record_sign(&r, sk);
    cp_record_pack(&r, buf);

    CHECK(buf[0] == 'C' && buf[1] == 'P' && buf[2] == 'R' && buf[3] == 'F');
    CHECK(buf[48] == 0x08 && buf[55] == 0x01); /* little-endian dist_mm */
    CHECK(cp_record_unpack(buf, &u) == 0);
    CHECK(memcmp(&r, &u, sizeof r) == 0);
    CHECK(cp_record_check(&u, pk) == 0);

    u.dist_mm++;
    CHECK(cp_record_check(&u, pk) != 0);

    buf[120] = 1; /* reserved */
    CHECK(cp_record_unpack(buf, &u) != 0);

    CHECK(cp_crc32((const uint8_t *)"123456789", 9) == 0xCBF43926u);
}

static void test_key(void)
{
    char dir[] = "/tmp/cptest.XXXXXX";
    mkdtemp_or_die(dir);
    uint8_t sk[64], pk[32], sk2[64], pk2[32];
    CHECK(cp_key_load(dir, 0, sk, pk) == CP_ERR_IO);       /* no key, no create */
    CHECK(cp_key_load(dir, 1, sk, pk) == CP_OK);           /* created */
    CHECK(cp_key_load(dir, 0, sk2, pk2) == CP_OK);         /* same key reloads */
    CHECK(memcmp(pk, pk2, 32) == 0 && memcmp(sk, sk2, 64) == 0);

    char p[512];
    struct stat st;
    snprintf(p, sizeof p, "%s/key", dir);
    CHECK(stat(p, &st) == 0 && (st.st_mode & 0777) == 0400);
    snprintf(p, sizeof p, "%s/key.pub", dir);
    CHECK(stat(p, &st) == 0 && (st.st_mode & 0777) == 0444);

    /* Swapped public key is detected. */
    chmod(p, 0644);
    flip_byte(dir, "key.pub", 0);
    CHECK(cp_key_load(dir, 0, sk2, pk2) == CP_ERR_KEY);
    rm_dir(dir);
}

static void test_chain_recovery(void)
{
    char dir[] = "/tmp/cptest.XXXXXX";
    mkdtemp_or_die(dir);
    uint8_t sk[64], pk[32];
    CHECK(cp_key_load(dir, 1, sk, pk) == CP_OK);

    sim_t s = {.boot_id = 1, .um_per_tick = 400000};
    cp_open_info_t info;
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    CHECK(info.records == 0 && !info.head_valid);
    CHECK(emit(&s, CP_GENESIS, 0, s.um_per_tick, 0) == CP_OK);
    for (int i = 0; i < 20; i++) { drive(&s, 250, 250, 10000000000ull); CHECK(emit(&s, CP_CHECKPOINT, 0, 0, 0) == CP_OK); }
    CHECK(s.c.n == 21);
    CHECK(s.c.last.dist_mm == 20 * 250 * 400);
    cp_chain_close(&s.c);
    CHECK(file_size(dir, "chain.log") == 21 * CP_REC_SIZE);

    /* Clean reopen. */
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    CHECK(info.records == 21 && info.head_valid && info.head_seq == 20 && info.dropped_bytes == 0);
    cp_chain_close(&s.c);

    /* Torn trailing write is truncated. */
    {
        char p[512];
        snprintf(p, sizeof p, "%s/chain.log", dir);
        int fd = open(p, O_WRONLY | O_APPEND);
        uint8_t junk[77] = {1};
        CHECK(fd >= 0 && write(fd, junk, sizeof junk) == (ssize_t)sizeof junk);
        close(fd);
    }
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    CHECK(info.records == 21 && info.dropped_bytes == 77);
    CHECK(file_size(dir, "chain.log") == 21 * CP_REC_SIZE);

    /* A record written but whose head write was lost is kept: simulate by
     * appending and then corrupting the newest head. */
    s.boot_id = 1;
    drive(&s, 10, 10, 1000);
    CHECK(emit(&s, CP_CHECKPOINT, 0, 0, 0) == CP_OK);
    uint64_t newest = s.c.head_counter - 1;
    cp_chain_close(&s.c);
    flip_byte(dir, (newest & 1) ? "head.B" : "head.A", 20);
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    CHECK(info.records == 22 && info.head_valid && info.head_seq == 20);
    cp_chain_close(&s.c);

    /* Mid-chain edit (rollback attempt on disk) is refused and nothing is changed. */
    flip_byte(dir, "chain.log", 5 * CP_REC_SIZE + 48);
    off_t before = file_size(dir, "chain.log");
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_ERR_CORRUPT);
    CHECK(file_size(dir, "chain.log") == before);
    flip_byte(dir, "chain.log", 5 * CP_REC_SIZE + 48); /* undo */
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    cp_chain_close(&s.c);

    /* Truncating the chain below the head (deleting history) is refused. */
    {
        char p[512];
        snprintf(p, sizeof p, "%s/chain.log", dir);
        CHECK(truncate(p, 10 * CP_REC_SIZE) == 0);
    }
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_ERR_CORRUPT);

    /* A different key cannot extend the chain. */
    uint8_t seed[32] = {9}, sk2[64], pk2[32];
    crypto_ed25519_key_pair(sk2, pk2, seed);
    rm_dir(dir);
    mkdtemp_or_die(dir);
    CHECK(cp_key_load(dir, 1, sk, pk) == CP_OK);
    CHECK(cp_chain_open(&s.c, dir, sk, pk, &info) == CP_OK);
    CHECK(emit(&s, CP_GENESIS, 0, s.um_per_tick, 0) == CP_OK);
    cp_chain_close(&s.c);
    CHECK(cp_chain_open(&s.c, dir, sk2, pk2, &info) == CP_ERR_CORRUPT);
    rm_dir(dir);
}

static void test_export(void)
{
    char dir[] = "/tmp/cptest.XXXXXX";
    mkdtemp_or_die(dir);
    uint8_t sk[64], pk[32], buf[4096], whole[CP_EXPORT_HDR + 3 * CP_REC_SIZE];
    CHECK(cp_key_load(dir, 1, sk, pk) == CP_OK);
    sim_t s = {.boot_id = 1, .um_per_tick = 1000};
    CHECK(cp_chain_open(&s.c, dir, sk, pk, NULL) == CP_OK);
    CHECK(emit(&s, CP_GENESIS, 0, 1000, 0) == CP_OK);
    CHECK(emit(&s, CP_CHECKPOINT, 0, 0, 0) == CP_OK);
    CHECK(emit(&s, CP_CHECKPOINT, 0, 0, 0) == CP_OK);
    CHECK(cp_chain_export_size(&s.c) == sizeof whole);

    /* Read in odd-sized pieces across the header/record boundary. */
    uint64_t off = 0;
    ssize_t k;
    while ((k = cp_chain_export_read(&s.c, off, buf, 33)) > 0) {
        memcpy(whole + off, buf, (size_t)k);
        off += (uint64_t)k;
    }
    CHECK(k == 0 && off == sizeof whole);
    CHECK(memcmp(whole, "CLKPRF01", 8) == 0 && memcmp(whole + 8, pk, 32) == 0);
    cp_record_t r;
    CHECK(cp_record_unpack(whole + CP_EXPORT_HDR + 2 * CP_REC_SIZE, &r) == 0 && r.seq == 2);
    cp_chain_close(&s.c);
    rm_dir(dir);
}

/* ---- demo chain ---- */

static int mkdemo(const char *dir, const char *out)
{
    uint8_t sk[64], pk[32];
    if (mkdir(dir, 0700) != 0 && errno != EEXIST) { perror(dir); return 2; }
    if (cp_key_load(dir, 1, sk, pk) != CP_OK) { fprintf(stderr, "key\n"); return 2; }

    /* 4 magnets on a 2.0 m rim: 500 mm per tick. */
    sim_t s = {.boot_id = 1, .um_per_tick = 500000, .mono = 5000000000ull};
    cp_open_info_t info;
    if (cp_chain_open(&s.c, dir, sk, pk, &info) != CP_OK || info.records) {
        fprintf(stderr, "mkdemo: %s must be empty\n", dir);
        return 2;
    }
    const uint64_t T = 10000000000ull; /* 10 s */
    emit(&s, CP_GENESIS, 0, s.um_per_tick, 0);
    for (int i = 0; i < 6; i++) { drive(&s, 200, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, 0); }
    /* Rollback attempt over the diagnostic port. */
    emit(&s, CP_TAMPER_ATTEMPT, 4242, (2ull << 32) | 1001, 0);
    for (int i = 0; i < 3; i++) { drive(&s, 200, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, 0); }
    /* Blocker: A stops, B keeps going. */
    drive(&s, 0, 8, 2000000000ull);
    emit(&s, CP_BLOCKER_SUSPECT, 1, 8 * 500, CP_FLAG_BLOCKER_ACTIVE);
    for (int i = 0; i < 3; i++) { drive(&s, 0, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, CP_FLAG_BLOCKER_ACTIVE); }
    emit(&s, CP_BLOCKER_CLEAR, 1, 608 * 500, 0);
    for (int i = 0; i < 2; i++) { drive(&s, 200, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, 0); }
    emit(&s, CP_SHUTDOWN, 0, 0, 0);
    /* Clean boot, drive, then power is pulled. */
    new_boot(&s);
    emit(&s, CP_BOOT, 0, s.c.last.seq, 0);
    for (int i = 0; i < 4; i++) { drive(&s, 200, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, 0); }
    new_boot(&s);
    emit(&s, CP_POWERLOSS, 0, s.c.last.seq, 0);
    /* Notary restarted under SLM. */
    drive(&s, 100, 100, T);
    emit(&s, CP_GAP, 2, 350000000ull, 0);
    emit(&s, CP_RESUME, 2, 0, 0);
    for (int i = 0; i < 3; i++) { drive(&s, 200, 200, T); emit(&s, CP_CHECKPOINT, 0, 0, 0); }

    FILE *f = fopen(out, "wb");
    if (!f) { perror(out); return 2; }
    uint8_t buf[4096];
    uint64_t off = 0;
    ssize_t k;
    while ((k = cp_chain_export_read(&s.c, off, buf, sizeof buf)) > 0) {
        fwrite(buf, 1, (size_t)k, f);
        off += (uint64_t)k;
    }
    fclose(f);
    printf("mkdemo: %llu records -> %s (public key %s/key.pub)\n",
           (unsigned long long)s.c.n, out, dir);
    cp_chain_close(&s.c);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 4 && strcmp(argv[1], "mkdemo") == 0)
        return mkdemo(argv[2], argv[3]);
    test_record_roundtrip();
    test_key();
    test_chain_recovery();
    test_export();
    printf("%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
