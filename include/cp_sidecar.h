/* Receipt sidecar: <dir>/receipts, a flat file of 200-byte entries (R || sig || registry pubkey).
 * Portable C; no OS calls beyond this one file and its directory.
 *
 * Ordering rule: cp_sidecar_append returns only after the entry is on disk (fsync of the
 * file, and of the directory when the call created the file). The notary appends here
 * BEFORE it signs the ANCHORED that commits to the entry: a crash in between leaves an
 * orphan receipt, never an anchor whose receipt is missing. */
#ifndef CP_SIDECAR_H
#define CP_SIDECAR_H

#include <stdint.h>

#define CP_SIDECAR_ENTRY 200u

/* 0, or -1 with errno set. A torn tail (size not a multiple of 200) is cut off first. */
int cp_sidecar_append(const char *dir, const uint8_t entry[CP_SIDECAR_ENTRY]);
/* Entry number `index` (from 0). 0, or -1 (errno ENOENT past the end). */
int cp_sidecar_read(const char *dir, uint64_t index, uint8_t entry[CP_SIDECAR_ENTRY]);

#endif
