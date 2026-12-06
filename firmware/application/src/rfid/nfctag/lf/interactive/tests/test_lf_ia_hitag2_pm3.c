// Crypto mode against the Proxmark3's Hitag 2 cipher (common/hitag2/hitag2_crypto.c), built from a Proxmark3
// checkout: make PM3=<checkout> test_pm3. Random keys, UIDs, nonces and pages:
// - the keystream, word for word, against ht2_hitag2_byte();
// - the module as a tag, with the Proxmark3's reader doing what armsrc/hitag2.c's reader does (nonce 0 and an
//   enciphered FFFFFFFF, then enciphered READ PAGE commands) through its own cipher;
// - the module's answers against the Proxmark3's simulated tag's (ht2_hitag2_cipher_reset(), _authenticate() and
//   _transcrypt() on a hitag2_t), for a random nonce and the authenticator from the Proxmark3's cipher.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../lf_ia_hitag2.h"
#include "../lf_ia_hitag2_cipher.h"
#include "hitag2_crypto.h"
#include "commonutil.h"

static int m_failed = 0;
static int m_checks = 0;

#define CHECK(cond, ...)                                \
    do {                                                \
        m_checks++;                                     \
        if (!(cond)) {                                  \
            m_failed++;                                 \
            printf("FAIL %s:%d: ", __FILE__, __LINE__); \
            printf(__VA_ARGS__);                        \
            printf("\n");                               \
        }                                               \
    } while (0)

uint32_t MemLeToUint4byte(const uint8_t *data) {
    return (uint32_t)data[3] << 24 | (uint32_t)data[2] << 16 | (uint32_t)data[1] << 8 | data[0];
}

static uint32_t be32(const uint8_t *b) {
    return (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
}

static uint32_t rnd32(void) {
    return (uint32_t)rand() << 16 ^ (uint32_t)rand();
}

// Sends n bits from bytes (the first bit sent is the first byte's most significant), as the engine would.
static lf_ia_verdict_t send(const lf_ia_module_t *m, const uint8_t *frame, size_t n, lf_ia_response_t *rsp) {
    uint8_t bits[16] = {0};
    uint32_t iv[64];
    lf_ia_encode_intervals(frame, n, 160, 240, iv, 64);
    lf_ia_command_t cmd = {.n_gaps = n + 1, .bits = bits, .mode = 0};
    cmd.decode_status = lf_ia_decode_intervals(iv, n, &m->decode, bits, 128, &cmd.n_bits, NULL);
    memset(rsp, 0, sizeof(*rsp));
    return m->on_command(m->ctx, &cmd, rsp);
}

// The answer's 32 bits as 4 bytes in the order sent, after its five start bits.
static bool answer_bytes(const lf_ia_response_t *rsp, uint8_t out[4]) {
    if (rsp->n_bits != 37) {
        return false;
    }
    memset(out, 0, 4);
    for (size_t i = 0; i < 32; i++) {
        if (lf_ia_bit_get(rsp->bits, 5 + i)) {
            out[i / 8] |= (uint8_t)(0x80u >> (i % 8));
        }
    }
    return true;
}

// An answer's 10 bits (an echoed command) as 2 bytes in the order sent, after its five start bits.
static bool answer10(const lf_ia_response_t *rsp, uint8_t out[2]) {
    if (rsp->n_bits != 15) {
        return false;
    }
    memset(out, 0, 2);
    for (size_t i = 0; i < 10; i++) {
        if (lf_ia_bit_get(rsp->bits, 5 + i)) {
            out[i / 8] |= (uint8_t)(0x80u >> (i % 8));
        }
    }
    return true;
}

// The Proxmark3 reader's READ PAGE, 11 nnn 00 ~nnn, in its two bytes, as armsrc/hitag2.c forms it.
static void read_cmd(uint8_t blocknr, uint8_t tx[2]) {
    tx[0] = (uint8_t)(0xC0 | (blocknr << 3) | ((blocknr ^ 7) >> 2));
    tx[1] = (uint8_t)((blocknr ^ 7) << 6);
}

int main(void) {
    srand(20261206);
    for (int t = 0; t < 2000; t++) {
        uint8_t pages[LF_HITAG2_DATA_SIZE];
        for (size_t i = 0; i < sizeof(pages); i++) {
            pages[i] = (uint8_t)rand();
        }
        pages[12] = 0x0E;  // crypto mode
        const uint8_t key[6] = {pages[10], pages[11], pages[4], pages[5], pages[6], pages[7]};
        const uint64_t key48 = (uint64_t)key[0] << 40 | (uint64_t)key[1] << 32 | be32(key + 2);
        uint8_t nonce[4];
        const uint32_t nr = rnd32();
        memcpy(nonce, (const uint8_t[4]){(uint8_t)(nr >> 24), (uint8_t)(nr >> 16), (uint8_t)(nr >> 8), (uint8_t)nr}, 4);

        // The keystream
        const uint64_t k64 = key[0] | (uint64_t)key[1] << 8 | (uint64_t)key[2] << 16 | (uint64_t)key[3] << 24 |
                             (uint64_t)key[4] << 32 | (uint64_t)key[5] << 40;
        uint64_t pm3 = ht2_hitag2_init(REV64(k64), REV32(MemLeToUint4byte(pages)), REV32(MemLeToUint4byte(nonce)));
        lf_ia_ht2_cipher_t c;
        lf_ia_ht2_cipher_init(&c, key48, be32(pages), nr);
        for (int w = 0; w < 4; w++) {
            uint8_t b[4];
            for (int i = 0; i < 4; i++) {
                b[i] = (uint8_t)ht2_hitag2_byte(&pm3);
            }
            const uint32_t ours = lf_ia_ht2_cipher_bits(&c, 32);
            CHECK(ours == be32(b), "trial %d word %d: %08X, the Proxmark3 %08X", t, w, ours, be32(b));
        }

        // The Proxmark3's reader against the module
        const lf_ia_module_t *m = lf_ia_hitag2_load(pages);
        lf_ia_response_t rsp;
        uint8_t got[4];
        m->field_on(m->ctx);
        CHECK(send(m, (const uint8_t[1]){0xC0}, 5, &rsp) == LF_IA_RESPOND && answer_bytes(&rsp, got) &&
              memcmp(got, pages, 4) == 0, "trial %d: START_AUTH", t);
        uint64_t rs = ht2_hitag2_init(REV64(k64), REV32(MemLeToUint4byte(pages)), 0);
        uint8_t tx[8] = {0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF};
        ht2_hitag2_cipher_transcrypt(&rs, tx + 4, 4, 0);
        CHECK(send(m, tx, 64, &rsp) == LF_IA_RESPOND && answer_bytes(&rsp, got), "trial %d: authentication", t);
        ht2_hitag2_cipher_transcrypt(&rs, got, 4, 0);
        CHECK(memcmp(got, pages + 12, 4) == 0, "trial %d: page 3", t);
        for (uint8_t p = 0; p < 8; p++) {
            uint8_t cmd[2];
            read_cmd(p, cmd);
            ht2_hitag2_cipher_transcrypt(&rs, cmd, 1, 2);
            const bool ok = send(m, cmd, 10, &rsp) == LF_IA_RESPOND && answer_bytes(&rsp, got);
            ht2_hitag2_cipher_transcrypt(&rs, got, 4, 0);
            CHECK(ok && memcmp(got, pages + 4 * p, 4) == 0, "trial %d: page %u", t, p);
        }
        // WRITE PAGE as hitag2_write_page() does it: the command, the echo it checks, then the data
        {
            const uint8_t blocknr = (uint8_t)(4 + rand() % 4);  // user pages: 1 to 3 hold the key and the mode
            uint8_t data[4];
            const uint32_t d = rnd32();
            memcpy(data, (const uint8_t[4]){(uint8_t)(d >> 24), (uint8_t)(d >> 16), (uint8_t)(d >> 8), (uint8_t)d}, 4);
            uint8_t cmd[2] = {(uint8_t)(0x82 | (blocknr << 3) | ((blocknr ^ 7) >> 2)), (uint8_t)((blocknr ^ 7) << 6)};
            ht2_hitag2_cipher_transcrypt(&rs, cmd, 1, 2);
            uint8_t echo[2];
            const bool echoed = send(m, cmd, 10, &rsp) == LF_IA_RESPOND && answer10(&rsp, echo);
            ht2_hitag2_cipher_transcrypt(&rs, echo, 1, 2);
            CHECK(echoed && echo[0] == (0x82 | (blocknr << 3) | ((blocknr ^ 7) >> 2)) &&
                  echo[1] == (((blocknr & 0x3) ^ 0x3) << 6), "trial %d: write page %u echoed", t, blocknr);
            uint8_t tx4[4];
            memcpy(tx4, data, 4);
            ht2_hitag2_cipher_transcrypt(&rs, tx4, 4, 0);
            CHECK(send(m, tx4, 32, &rsp) == LF_IA_IGNORE, "trial %d: write data unanswered", t);
            CHECK(memcmp(pages + 4 * blocknr, data, 4) == 0, "trial %d: page %u written", t, blocknr);
            uint8_t rc[2];
            read_cmd(blocknr, rc);
            ht2_hitag2_cipher_transcrypt(&rs, rc, 1, 2);
            const bool ok = send(m, rc, 10, &rsp) == LF_IA_RESPOND && answer_bytes(&rsp, got);
            ht2_hitag2_cipher_transcrypt(&rs, got, 4, 0);
            CHECK(ok && memcmp(got, data, 4) == 0, "trial %d: page %u reads back", t, blocknr);
        }
        m->field_off(m->ctx);

        // The module's answers against the Proxmark3's simulated tag, for a random nonce
        hitag2_t tag;
        memset(&tag, 0, sizeof(tag));
        memcpy(tag.sectors, pages, sizeof(pages));
        uint8_t auth[8];
        memcpy(auth, nonce, 4);
        uint64_t as = ht2_hitag2_init(REV64(k64), REV32(MemLeToUint4byte(pages)), REV32(MemLeToUint4byte(nonce)));
        for (int i = 0; i < 4; i++) {
            auth[4 + i] = (uint8_t)~ht2_hitag2_byte(&as);
        }
        ht2_hitag2_cipher_reset(&tag, auth);
        CHECK(ht2_hitag2_cipher_authenticate(&tag.cs, auth + 4), "trial %d: the Proxmark3's tag accepts", t);
        uint8_t want[4];
        memcpy(want, pages + 12, 4);
        ht2_hitag2_cipher_transcrypt(&tag.cs, want, 4, 0);
        m->field_on(m->ctx);
        send(m, (const uint8_t[1]){0xC0}, 5, &rsp);
        CHECK(send(m, auth, 64, &rsp) == LF_IA_RESPOND && answer_bytes(&rsp, got) && memcmp(got, want, 4) == 0,
              "trial %d: page 3 as the Proxmark3's tag sends it", t);
        auth[7] ^= 0x01;
        send(m, (const uint8_t[1]){0xC0}, 5, &rsp);
        CHECK(send(m, auth, 64, &rsp) == LF_IA_IGNORE, "trial %d: a wrong authenticator", t);
        m->field_off(m->ctx);
    }
    printf("%d checks against the Proxmark3, %d failed\n", m_checks, m_failed);
    return m_failed ? 1 : 0;
}
