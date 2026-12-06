// Hitag 2 in password mode and crypto mode, as an interactive engine module.
//
// The reader codes its bits by pulse length (a 0 is 20 carrier periods from gap to gap, a 1 is 30) and ends each
// command with a stop gap, so a command of n bits is n + 1 gaps and the engine's standard decode gives the n bits. The
// tag answers in Manchester at RF/32, behind five start-of-frame ones.
//
// The exchange: START_AUTH (5 bits, 11000) gets the UID. In password mode the reader then sends its 32-bit password.
// If it matches page 1, the tag answers with page 3 (the configuration byte and the tag password) and then serves READ
// PAGE commands (10 bits) and WRITE PAGE: the tag echoes the 10-bit command, the reader sends the page's 32 bits, and
// the tag stores them without answering. Page 0, the UID, is read-only, as on a genuine tag. The lock bits in the
// configuration byte are not enforced, as the Proxmark3's simulated tag doesn't. A written page goes into the slot's
// data, which is saved to flash with the slot (on sleep or a slot change).
//
// Bit 3 of the configuration byte (page 3's first byte) selects crypto mode, as on a genuine tag: 0x06 is password
// mode, 0x0E crypto. In crypto mode the reader answers the UID with 64 bits: a nonce, then the first 32 bits of the
// keystream inverted. The keystream is the Hitag 2 cipher's (lf_ia_hitag2_cipher.h) from the key (page 2's last two
// bytes, then page 1), the UID and the nonce. If the 32 bits match, the tag answers with page 3 and serves READ PAGE,
// and from then on every command and every answer is XORed with the keystream, bit by bit, in the order sent. A crypto
// tag ignores a 32-bit password, and a password tag ignores 64 bits, as the Proxmark3's simulated tag does.
//
// The HT2 datasheet (rev 2.1, 4.2.2) says a second START_AUTH resets the tag's state machine, so a genuine tag
// answers only every second one. With LF_IA_MODE_ALT_PROTOCOL the module does the same: a START_AUTH that arrives
// while the tag is idle gets the UID, and one that arrives in any other state resets the tag to idle, unanswered.
// Without the mode it answers every START_AUTH, which is what most emulators do.

#include "lf_ia_hitag2.h"

#include <string.h>

#include "lf_ia_hitag2_cipher.h"

#define HT2_EOF_US    (300u)   // longer than a 1 bit's field-on time (30 - 6 periods, 192 µs)
// Carrier periods from the end of the reader's stop gap to the start of the answer. Shorter than the datasheet's
// 199 to 206 (counted from the start of the gap). A Paxton Net2 accepted up to 195, and two other readers from 192 and
// 193. A genuine tag answers START_AUTH at 193 to 195.
#define HT2_DELAY_FC      (194u)
#define HT2_BIT_FC    (32u)
#define HT2_SOF_BITS  (5u)

typedef enum {
    HT2_IDLE,           // waiting for START_AUTH
    HT2_UID_SENT,       // waiting for the password
    HT2_AUTHENTICATED,  // serving page reads
    HT2_WRITING,        // WRITE PAGE echoed, waiting for the page's 32 bits
} ht2_state_t;

static uint8_t *m_pages;  // the slot's data (tag_emulation's LF buffer), so a write is saved with the slot
static ht2_state_t m_state;
static uint8_t m_write_page;
static bool m_crypto;  // authenticated in crypto mode: commands and answers go through m_cipher
static lf_ia_ht2_cipher_t m_cipher;

#define HT2_CONFIG_CRYPTO (0x08u)  // in page 3's first byte

static uint32_t bits_value(const uint8_t *bits, size_t first, size_t n) {
    uint32_t v = 0;
    for (size_t i = 0; i < n; i++) {
        v = (v << 1) | (lf_ia_bit_get(bits, first + i) ? 1u : 0u);
    }
    return v;
}

static uint32_t page(size_t n) {
    const uint8_t *p = &m_pages[4u * n];
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static void set_page(size_t n, uint32_t value) {
    uint8_t *p = &m_pages[4u * n];
    p[0] = (uint8_t)(value >> 24);
    p[1] = (uint8_t)(value >> 16);
    p[2] = (uint8_t)(value >> 8);
    p[3] = (uint8_t)value;
}

// Sets rsp to a start-of-frame and n bits of value (the last in bit 0), sent at the module's delay.
static lf_ia_verdict_t answer_bits(lf_ia_response_t *rsp, uint32_t value, size_t n) {
    memset(rsp->bits, 0, sizeof(rsp->bits));
    for (size_t i = 0; i < HT2_SOF_BITS; i++) {
        lf_ia_bit_put(rsp->bits, i, true);
    }
    for (size_t i = 0; i < n; i++) {
        lf_ia_bit_put(rsp->bits, HT2_SOF_BITS + i, (value >> (n - 1u - i)) & 1u);
    }
    rsp->n_bits = HT2_SOF_BITS + n;
    rsp->coding = LF_IA_CODING_MANCHESTER;
    rsp->coding_flags = 0;
    rsp->bit_fc = HT2_BIT_FC;
    rsp->delay_fc = HT2_DELAY_FC;
    return LF_IA_RESPOND;
}

// A 32-bit page
static lf_ia_verdict_t answer(lf_ia_response_t *rsp, uint32_t value) {
    return answer_bits(rsp, value, 32);
}

static void reset(void) {
    m_state = HT2_IDLE;
    m_crypto = false;
}

static void field_on(void *ctx) {
    (void)ctx;
    reset();
}

static void field_off(void *ctx) {
    (void)ctx;
    reset();
}

static bool crypto_tag(void) {
    return (m_pages[12] & HT2_CONFIG_CRYPTO) != 0;
}

// The key, page 2's last two bytes then page 1, as lf_ia_hitag2_cipher.h takes it.
static uint64_t key48(void) {
    return (uint64_t)m_pages[10] << 40 | (uint64_t)m_pages[11] << 32 | page(1);
}

// An answer, enciphered once crypto mode has authenticated.
static lf_ia_verdict_t answer_page(lf_ia_response_t *rsp, uint32_t value) {
    if (m_crypto) {
        value ^= lf_ia_ht2_cipher_bits(&m_cipher, 32);
    }
    return answer(rsp, value);
}

static lf_ia_verdict_t on_command(void *ctx, const lf_ia_command_t *cmd, lf_ia_response_t *rsp) {
    (void)ctx;
    if (cmd->decode_status != LF_IA_DECODE_OK) {
        return LF_IA_IGNORE;
    }

    // A Hitag 2 reader frame is 5, 10, 32 or 64 bits. Other lengths are noise, and must not move the state (nor, in
    // crypto mode, the cipher).
    switch (cmd->n_bits) {
        case 5:
            if (bits_value(cmd->bits, 0, 5) != 0x18u) {  // START_AUTH, 11000
                return LF_IA_IGNORE;
            }
            if ((cmd->mode & LF_IA_MODE_ALT_PROTOCOL) && m_state != HT2_IDLE) {
                reset();
                return LF_IA_IGNORE;
            }
            reset();  // START_AUTH is always in the clear, and ends a crypto session
            m_state = HT2_UID_SENT;
            return answer(rsp, page(0));

        case 64: {
            if (m_state != HT2_UID_SENT || !crypto_tag()) {
                return LF_IA_IGNORE;
            }
            const uint32_t nonce = bits_value(cmd->bits, 0, 32);
            lf_ia_ht2_cipher_init(&m_cipher, key48(), page(0), nonce);
            if (bits_value(cmd->bits, 32, 32) != ~lf_ia_ht2_cipher_bits(&m_cipher, 32)) {
                reset();
                return LF_IA_IGNORE;
            }
            m_state = HT2_AUTHENTICATED;
            m_crypto = true;
            return answer_page(rsp, page(3));
        }

        case 32:
            if (m_state == HT2_WRITING) {
                // The page's 32 bits after WRITE PAGE's echo: stored, unanswered, as a genuine tag programs silently
                uint32_t data = bits_value(cmd->bits, 0, 32);
                if (m_crypto) {
                    data ^= lf_ia_ht2_cipher_bits(&m_cipher, 32);
                }
                set_page(m_write_page, data);
                m_state = HT2_AUTHENTICATED;
                return LF_IA_IGNORE;
            }
            if (m_state != HT2_UID_SENT || crypto_tag()) {
                return LF_IA_IGNORE;
            }
            if (bits_value(cmd->bits, 0, 32) != page(1)) {
                m_state = HT2_IDLE;
                return LF_IA_IGNORE;
            }
            m_state = HT2_AUTHENTICATED;
            return answer(rsp, page(3));

        case 10: {
            if (m_state != HT2_AUTHENTICATED && m_state != HT2_WRITING) {
                return LF_IA_IGNORE;
            }
            m_state = HT2_AUTHENTICATED;  // a command where a write's data was due drops the write
            // READ PAGE is 11 nnn 00 ~nnn, READ PAGE INVERTED 01 nnn 10 ~nnn, WRITE PAGE 10 nnn 01 ~nnn. In crypto mode
            // every command takes its 10 bits of keystream, answered or not, as a genuine tag's cipher clocks on each bit
            // received.
            uint32_t v = bits_value(cmd->bits, 0, 10);
            if (m_crypto) {
                v ^= lf_ia_ht2_cipher_bits(&m_cipher, 10);
            }
            const uint32_t op = (v >> 8) << 2 | ((v >> 3) & 3u);
            const uint32_t n = (v >> 5) & 7u;
            if ((v & 7u) != (~n & 7u)) {
                return LF_IA_IGNORE;
            }
            if (op == 0xCu) {
                return answer_page(rsp, page(n));
            }
            if (op == 0x6u) {
                return answer_page(rsp, ~page(n));
            }
            if (op == 0x9u && n != 0) {  // page 0, the UID, is read-only
                m_state = HT2_WRITING;
                m_write_page = (uint8_t)n;
                // The echo of the command, enciphered in crypto mode like any answer
                return answer_bits(rsp, m_crypto ? v ^ lf_ia_ht2_cipher_bits(&m_cipher, 10) : v, 10);
            }
            return LF_IA_IGNORE;
        }

        default:
            return LF_IA_IGNORE;
    }
}

static const lf_ia_module_t m_hitag2 = {
    .name = "hitag2",
    .eof_us = HT2_EOF_US,
    .want_decode = true,
    // A password of all zeros or all ones is one class. 25 periods is midway between a 0 (20) and a 1 (30). START_AUTH
    // and READ PAGE always carry both values.
    .decode = { .min_ratio_pct = 115, .short_is_one = false, .one_class_split = 25u * LF_IA_US_PER_FC },
    // A reader may send its next command 90 periods after the answer (HT2 datasheet, T_wait2). The rest and the 200 µs
    // settle (25 periods) end at 81. A CU reader takes an answer as over after 48 quiet periods, and sees 56 + about 2.
    .rest_fc = 56u,
    .accept_bits = 10u,  // READ PAGE or WRITE PAGE, answered only after authentication
    .field_on = field_on,
    .on_command = on_command,
    .field_off = field_off,
    .ctx = NULL,
};

const lf_ia_module_t *lf_ia_hitag2_load(uint8_t *pages) {
    m_pages = pages;
    reset();
    return &m_hitag2;
}
