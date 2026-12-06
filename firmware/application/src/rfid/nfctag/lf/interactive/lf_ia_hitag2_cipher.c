// The Hitag 2 stream cipher.
//
// The filter function, the initialisation and the one-bit step are those of the Proxmark3's
// common/hitag2/hitag2_crypto.c (GPL-3.0, Proxmark3 contributors), which modifies I.C. Wiener's public-domain
// implementation (cryptolib.com/ciphers/hitag2/). What differs here is only the interface: values in air order, as
// lf_ia_hitag2_cipher.h says, where the Proxmark3 reverses the bits of each byte. tests/test_lf_ia_hitag2.c checks the
// two against each other when given a Proxmark3 checkout.

#include "lf_ia_hitag2_cipher.h"

#define I4(x, a, b, c, d) \
    ((uint32_t)((((x) >> (a)) & 1u) | (((x) >> (b)) & 1u) << 1 | (((x) >> (c)) & 1u) << 2 | (((x) >> (d)) & 1u) << 3))

static const uint32_t F4A = 0x2C79u;
static const uint32_t F4B = 0x6671u;
static const uint32_t F5C = 0x7907287Bu;

// The nonlinear filter: one keystream bit from the 48-bit state.
static uint32_t f20(uint64_t s) {
    const uint32_t i5 = ((F4A >> I4(s, 1, 2, 4, 5)) & 1u) | ((F4B >> I4(s, 7, 11, 13, 14)) & 1u) << 1 |
                        ((F4B >> I4(s, 16, 20, 22, 25)) & 1u) << 2 | ((F4B >> I4(s, 27, 28, 30, 32)) & 1u) << 3 |
                        ((F4A >> I4(s, 33, 42, 43, 45)) & 1u) << 4;
    return (F5C >> i5) & 1u;
}

// Reverses the low n bits of v: air order to the cipher's, where bit 0 is the first bit sent.
static uint64_t reverse(uint64_t v, unsigned n) {
    uint64_t r = 0;
    for (unsigned i = 0; i < n; i++) {
        r = r << 1 | ((v >> i) & 1u);
    }
    return r;
}

void lf_ia_ht2_cipher_init(lf_ia_ht2_cipher_t *c, uint64_t key48, uint32_t uid, uint32_t nonce) {
    const uint64_t key = reverse(key48, 48);
    const uint32_t serial = (uint32_t)reverse(uid, 32), iv = (uint32_t)reverse(nonce, 32);
    uint64_t x = (key & 0xFFFFu) << 32 | serial;
    for (unsigned i = 0; i < 32; i++) {
        x >>= 1;
        x += (uint64_t)(f20(x) ^ (((iv >> i) ^ (uint32_t)(key >> (i + 16))) & 1u)) << 47;
    }
    c->shiftreg = x;
    // The feedback taps (0, 2, 3, 6, 7, 8, 16, 22, 23, 26, 30, 41, 42, 43, 46, 47) folded into a Galois form, so a step
    // tests one bit
    const uint64_t t = x ^ (x >> 1);
    c->lfsr = x ^ (x >> 6) ^ (x >> 16) ^ (x >> 26) ^ (x >> 30) ^ (x >> 41) ^ (t >> 2) ^ (t >> 7) ^ (t >> 22) ^
              (t >> 42) ^ (t >> 46);
}

uint32_t lf_ia_ht2_cipher_bits(lf_ia_ht2_cipher_t *c, unsigned n) {
    uint64_t s = c->shiftreg, l = c->lfsr;
    uint32_t out = 0;
    for (unsigned i = 0; i < n; i++) {
        if (l & 1u) {
            s = (s >> 1) | 0x800000000000ull;
            l = (l >> 1) ^ 0xB38083220073ull;
        } else {
            s >>= 1;
            l >>= 1;
        }
        out = out << 1 | f20(s);
    }
    c->shiftreg = s;
    c->lfsr = l;
    return out;
}
