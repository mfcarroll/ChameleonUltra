#pragma once

// The Hitag 2 stream cipher, for a tag in crypto mode.
//
// Everything here is in the order bits go over the air: a 32-bit value's most significant bit is sent first, and the
// key is its six bytes as stored in the tag (page 2's last two bytes, then page 1), the first byte's most significant
// bit first.

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint64_t shiftreg;  // the 48-bit state
    uint64_t lfsr;      // the same state, arranged for a one-bit step
} lf_ia_ht2_cipher_t;

// Starts the cipher from the 48-bit key, the tag's UID (page 0) and the reader's nonce, the first 32 bits of its
// authentication.
void lf_ia_ht2_cipher_init(lf_ia_ht2_cipher_t *c, uint64_t key48, uint32_t uid, uint32_t nonce);

// The next n bits of keystream (1 to 32), the first in the most significant of the n.
uint32_t lf_ia_ht2_cipher_bits(lf_ia_ht2_cipher_t *c, unsigned n);
