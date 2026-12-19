// Host test for the Hitag 2 module: reader commands go in as gap intervals, through the engine's standard decode.

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "../lf_ia_hitag2.h"
#include "../lf_ia_hitag2_cipher.h"

static int m_failed = 0;
static int m_checks = 0;
static uint8_t m_mode = 0;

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

static const uint8_t PAGES[LF_HITAG2_DATA_SIZE] = {
    0x01, 0x02, 0x03, 0x04, 0x0A, 0x0B, 0x0C, 0x0D, 0x02, 0x02, 0x02, 0x02, 0x06, 0x0E, 0x0F, 0x10,
    0x04, 0x04, 0x04, 0x04, 0x05, 0x05, 0x05, 0x05, 0x06, 0x06, 0x06, 0x06, 0x07, 0x07, 0x07, 0x07,
};

// The module writes into the pages it's given, so each test loads a copy.
static uint8_t m_buf[LF_HITAG2_DATA_SIZE];
static const lf_ia_module_t *load(const uint8_t *pages) {
    memcpy(m_buf, pages, sizeof(m_buf));
    return lf_ia_hitag2_load(m_buf);
}

// Sends a command of n bits (MSB first in v) the way the engine would: the reader's 160/240 µs intervals, decoded.
static lf_ia_verdict_t send(const lf_ia_module_t *m, uint64_t v, size_t n, lf_ia_response_t *rsp) {
    uint8_t sent[8] = {0}, bits[16] = {0};
    for (size_t i = 0; i < n; i++) {
        lf_ia_bit_put(sent, i, (v >> (n - 1 - i)) & 1u);
    }
    uint32_t iv[64];
    lf_ia_encode_intervals(sent, n, 160, 240, iv, 64);
    lf_ia_command_t cmd = {.n_gaps = n + 1, .bits = bits, .mode = m_mode};
    cmd.decode_status = lf_ia_decode_intervals(iv, n, &m->decode, bits, 128, &cmd.n_bits, NULL);
    memset(rsp, 0, sizeof(*rsp));
    return m->on_command(m->ctx, &cmd, rsp);
}

// The page a response carries, after checking its framing.
static uint32_t payload(const lf_ia_response_t *rsp) {
    if (rsp->n_bits != 37 || rsp->coding != LF_IA_CODING_MANCHESTER || rsp->bit_fc != 32) {
        return 0xDEADDEADu;
    }
    for (size_t i = 0; i < 5; i++) {
        if (!lf_ia_bit_get(rsp->bits, i)) {
            return 0xDEADDEADu;
        }
    }
    uint32_t p = 0;
    for (size_t i = 5; i < 37; i++) {
        p = p << 1 | lf_ia_bit_get(rsp->bits, i);
    }
    return p;
}

// The 10 bits of an answer that echoes a command, after checking its framing.
static uint32_t payload10(const lf_ia_response_t *rsp) {
    if (rsp->n_bits != 15 || rsp->coding != LF_IA_CODING_MANCHESTER || rsp->bit_fc != 32) {
        return 0xDEADu;
    }
    uint32_t p = 0;
    for (size_t i = 5; i < 15; i++) {
        p = p << 1 | lf_ia_bit_get(rsp->bits, i);
    }
    return p;
}

static uint32_t write_cmd(uint32_t n) {
    return 2u << 8 | n << 5 | 1u << 3 | (~n & 7u);
}

static uint32_t read_cmd(uint32_t n, int inverted) {
    const uint32_t a = inverted ? 1u : 3u, b = inverted ? 2u : 0u;
    return a << 8 | n << 5 | b << 3 | (~n & 7u);
}

// Crypto mode, with the reader's side from this cipher. tests/test_lf_ia_hitag2_pm3.c runs the reader's side from the
// Proxmark3's own.
static void test_crypto(void) {
    // The cipher's published vector (hitag2_crypto.c in the Proxmark3, from I.C. Wiener's): key "ONMIKR", serial
    // 49435769, nonce 656E4572, and the first 16 bytes of keystream.
    static const uint32_t KS[4] = {0xD7237FCEu, 0x8CD037A9u, 0x5749C1E6u, 0x48008AB6u};
    lf_ia_ht2_cipher_t c;
    lf_ia_ht2_cipher_init(&c, 0x4F4E4D494B52ull, 0x49435769u, 0x656E4572u);
    for (size_t i = 0; i < 4; i++) {
        const uint32_t k = lf_ia_ht2_cipher_bits(&c, 32);
        CHECK(k == KS[i], "keystream word %zu: %08X, want %08X", i, k, KS[i]);
    }
    lf_ia_ht2_cipher_init(&c, 0x4F4E4D494B52ull, 0x49435769u, 0x656E4572u);
    uint32_t a = lf_ia_ht2_cipher_bits(&c, 10) << 22;
    a |= lf_ia_ht2_cipher_bits(&c, 22);
    CHECK(a == KS[0], "10 bits then 22 give the same keystream");

    // A crypto tag: configuration 0x0E, the key "ONMIKR" in page 1 and page 2's last two bytes, the UID of the vector
    static const uint8_t CPAGES[LF_HITAG2_DATA_SIZE] = {
        0x49, 0x43, 0x57, 0x69, 0x4D, 0x49, 0x4B, 0x52, 0x00, 0x00, 0x4F, 0x4E, 0x0E, 0x0E, 0x0F, 0x10,
        0x04, 0x04, 0x04, 0x04, 0x05, 0x05, 0x05, 0x05, 0x06, 0x06, 0x06, 0x06, 0x07, 0x07, 0x07, 0x07,
    };
    const lf_ia_module_t *m = load(CPAGES);
    lf_ia_response_t rsp;
    m->field_on(m->ctx);
    const uint32_t nonce = 0x656E4572u;
    const uint64_t auth = (uint64_t)nonce << 32 | (uint32_t)~KS[0];
    CHECK(send(m, auth, 64, &rsp) == LF_IA_IGNORE, "crypto: authentication before START_AUTH");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x49435769u, "crypto: START_AUTH gives the UID");
    CHECK(send(m, 0x4D494B52u, 32, &rsp) == LF_IA_IGNORE, "crypto: a 32-bit password is ignored");
    CHECK(send(m, auth ^ 1u, 64, &rsp) == LF_IA_IGNORE, "crypto: a wrong authenticator");
    CHECK(send(m, auth, 64, &rsp) == LF_IA_IGNORE, "crypto: the right one after a wrong one needs START_AUTH");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "crypto: START_AUTH");
    CHECK(send(m, auth, 64, &rsp) == LF_IA_RESPOND && payload(&rsp) == (0x0E0E0F10u ^ KS[1]),
          "crypto: authentication gives page 3, enciphered");
    // The reader's cipher, in step with the tag's: past the authenticator and page 3
    lf_ia_ht2_cipher_t r;
    lf_ia_ht2_cipher_init(&r, 0x4F4E4D494B52ull, 0x49435769u, nonce);
    lf_ia_ht2_cipher_bits(&r, 32);
    lf_ia_ht2_cipher_bits(&r, 32);
    for (uint32_t n = 0; n < 8; n++) {
        const uint32_t want = (uint32_t)CPAGES[4 * n] << 24 | CPAGES[4 * n + 1] << 16 | CPAGES[4 * n + 2] << 8 |
                              CPAGES[4 * n + 3];
        const int inv = n & 1u;
        const uint32_t cmd = read_cmd(n, inv) ^ lf_ia_ht2_cipher_bits(&r, 10);
        const lf_ia_verdict_t v = send(m, cmd, 10, &rsp);
        const uint32_t got = payload(&rsp) ^ lf_ia_ht2_cipher_bits(&r, 32);
        CHECK(v == LF_IA_RESPOND && got == (inv ? ~want : want), "crypto: read page %u%s", n, inv ? " inverted" : "");
    }
    // WRITE PAGE in crypto mode: the command, its echo and the data each take their keystream
    {
        const uint32_t cmd = write_cmd(6) ^ lf_ia_ht2_cipher_bits(&r, 10);
        CHECK(send(m, cmd, 10, &rsp) == LF_IA_RESPOND &&
              (payload10(&rsp) ^ lf_ia_ht2_cipher_bits(&r, 10)) == write_cmd(6), "crypto: write echoed");
        CHECK(send(m, 0xCAFEF00Du ^ lf_ia_ht2_cipher_bits(&r, 32), 32, &rsp) == LF_IA_IGNORE, "crypto: data unanswered");
        CHECK(send(m, read_cmd(6, 0) ^ lf_ia_ht2_cipher_bits(&r, 10), 10, &rsp) == LF_IA_RESPOND &&
              (payload(&rsp) ^ lf_ia_ht2_cipher_bits(&r, 32)) == 0xCAFEF00Du, "crypto: page 6 reads back");
    }
    // A command in the clear deciphers to something else, but still takes its keystream (and an answer's, if the
    // result happens to be a read)
    lf_ia_ht2_cipher_t peek = r;
    const uint32_t d = read_cmd(4, 0) ^ lf_ia_ht2_cipher_bits(&peek, 10);
    const uint32_t dn = (d >> 5) & 7u, dop = (d >> 8) << 2 | ((d >> 3) & 3u);
    const bool reads = (d & 7u) == (~dn & 7u) && (dop == 0xCu || dop == 0x6u);
    const lf_ia_verdict_t v = send(m, read_cmd(4, 0), 10, &rsp);
    CHECK(v == (reads ? LF_IA_RESPOND : LF_IA_IGNORE), "crypto: a read in the clear deciphers as the reader's would");
    lf_ia_ht2_cipher_bits(&r, 10);
    if (reads) {
        lf_ia_ht2_cipher_bits(&r, 32);
    }
    CHECK(send(m, read_cmd(5, 0) ^ lf_ia_ht2_cipher_bits(&r, 10), 10, &rsp) == LF_IA_RESPOND &&
          (payload(&rsp) ^ lf_ia_ht2_cipher_bits(&r, 32)) == 0x05050505u, "crypto: in step after it");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x49435769u,
          "crypto: START_AUTH in the clear ends the session");
    CHECK(send(m, read_cmd(4, 0) ^ 0x155u, 10, &rsp) == LF_IA_IGNORE, "crypto: no reads after START_AUTH");

    // A password tag ignores a crypto authentication
    m = load(PAGES);
    m->field_on(m->ctx);
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "password tag: START_AUTH");
    CHECK(send(m, auth, 64, &rsp) == LF_IA_IGNORE, "password tag: 64 bits are ignored");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x060E0F10, "password tag: password");
    m->field_off(m->ctx);
}

int main(void) {
    const lf_ia_module_t *m = load(PAGES);
    lf_ia_response_t rsp;
    m->field_on(m->ctx);

    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_IGNORE, "password before START_AUTH");
    CHECK(send(m, read_cmd(4, 0), 10, &rsp) == LF_IA_IGNORE, "read before authentication");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x01020304, "START_AUTH gives the UID");
    CHECK(rsp.delay_fc == 194 && rsp.delay_us == 0, "delay %u fc", rsp.delay_fc);
    CHECK(send(m, 0x1F, 5, &rsp) == LF_IA_IGNORE, "other 5-bit frame");
    m_mode = 1u << 1;  // a bit with no meaning: the answer keeps its delay
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND && rsp.delay_fc == 194, "unused mode bit: delay %u fc", rsp.delay_fc);
    m_mode = 0;
    CHECK(send(m, 0x2AB, 11, &rsp) == LF_IA_IGNORE, "an 11-bit frame is noise");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x060E0F10, "password gives page 3");
    for (uint32_t n = 0; n < 8; n++) {
        const uint32_t want = (uint32_t)PAGES[4 * n] << 24 | PAGES[4 * n + 1] << 16 | PAGES[4 * n + 2] << 8 |
                              PAGES[4 * n + 3];
        CHECK(send(m, read_cmd(n, 0), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == want, "read page %u", n);
        CHECK(send(m, read_cmd(n, 1), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == ~want, "inverted page %u", n);
    }
    CHECK(send(m, (read_cmd(4, 0) & ~1u), 10, &rsp) == LF_IA_IGNORE, "read with a bad complement");

    // WRITE PAGE: the echo, then the data, unanswered; the page reads back and is in the slot's data
    CHECK(send(m, write_cmd(4), 10, &rsp) == LF_IA_RESPOND && payload10(&rsp) == write_cmd(4), "write: page 4 echoed");
    CHECK(send(m, 0x11223344u, 32, &rsp) == LF_IA_IGNORE, "write: the data is unanswered");
    CHECK(send(m, read_cmd(4, 0), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x11223344u, "write: page 4 reads back");
    CHECK(m_buf[16] == 0x11 && m_buf[19] == 0x44, "write: the slot's data holds it");
    CHECK(send(m, write_cmd(0), 10, &rsp) == LF_IA_IGNORE, "write: page 0 (the UID) is read-only");
    CHECK(send(m, 0x55667788u, 32, &rsp) == LF_IA_IGNORE, "write: data without an echoed command is ignored");
    CHECK(send(m, read_cmd(0, 0), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x01020304u, "write: page 0 unchanged");
    CHECK(send(m, write_cmd(5) ^ 1u, 10, &rsp) == LF_IA_IGNORE, "write: a bad complement is ignored");
    CHECK(send(m, write_cmd(5), 10, &rsp) == LF_IA_RESPOND, "write: page 5 echoed");
    CHECK(send(m, read_cmd(5, 0), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x05050505u,
          "write: a command instead of the data drops the write");
    CHECK(send(m, 0x99999999u, 32, &rsp) == LF_IA_IGNORE, "write: late data is ignored");
    CHECK(send(m, read_cmd(5, 0), 10, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x05050505u, "write: page 5 unchanged");

    m->field_off(m->ctx);
    m->field_on(m->ctx);
    CHECK(send(m, read_cmd(4, 0), 10, &rsp) == LF_IA_IGNORE, "field drop ends the session");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "START_AUTH again");
    CHECK(send(m, 0x0A0B0C0E, 32, &rsp) == LF_IA_IGNORE, "wrong password");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_IGNORE, "the right password after a wrong one needs START_AUTH");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "START_AUTH after the wrong password");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_RESPOND, "then the right password");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "without the mode, START_AUTH after authentication answers");

    // LF_IA_MODE_ALT_PROTOCOL: every second START_AUTH, counted from a fresh field.
    m_mode = LF_IA_MODE_ALT_PROTOCOL;
    m->field_off(m->ctx);
    m->field_on(m->ctx);
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "alt: the first START_AUTH answers");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_IGNORE, "alt: the second resets, unanswered");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_IGNORE, "alt: the reset tag ignores the password");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "alt: the third answers");
    CHECK(send(m, 0x0A0B0C0D, 32, &rsp) == LF_IA_RESPOND, "alt: then the password");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_IGNORE, "alt: START_AUTH after authentication resets");
    CHECK(send(m, read_cmd(4, 0), 10, &rsp) == LF_IA_IGNORE, "alt: and the reads stop");
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "alt: the next START_AUTH answers");
    m->field_off(m->ctx);
    m->field_on(m->ctx);
    CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "alt: a field drop starts the count again");
    m_mode = 0;

    // A password of all ones or all zeros has one interval class.
    static const uint32_t SAME[] = {0xFFFFFFFFu, 0x00000000u};
    for (size_t i = 0; i < 2; i++) {
        uint8_t pages[LF_HITAG2_DATA_SIZE];
        memcpy(pages, PAGES, sizeof(pages));
        memset(&pages[4], SAME[i] ? 0xFF : 0x00, 4);
        m = load(pages);
        m->field_on(m->ctx);
        CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "same-bit password %08X: START_AUTH", SAME[i]);
        CHECK(send(m, ~SAME[i], 32, &rsp) == LF_IA_IGNORE, "same-bit password %08X: the opposite is wrong", SAME[i]);
        CHECK(send(m, 0x18, 5, &rsp) == LF_IA_RESPOND, "same-bit password %08X: START_AUTH again", SAME[i]);
        CHECK(send(m, SAME[i], 32, &rsp) == LF_IA_RESPOND && payload(&rsp) == 0x060E0F10,
              "same-bit password %08X gives page 3", SAME[i]);
        m->field_off(m->ctx);
    }

    test_crypto();

    printf("%d checks, %d failed\n", m_checks, m_failed);
    return m_failed ? 1 : 0;
}
