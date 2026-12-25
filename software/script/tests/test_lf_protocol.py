#!/usr/bin/env python3
"""Host tests for the thin codec functions in protocols/lf_protocol.c, with a made-up card type."""

import unittest

from lf_host import REGISTRY_SOURCES, compile_and_run

SOURCES = ("protocols/lf_protocol.c", "utils/lf_modulation.c", "utils/lf_wave.c")

ACME = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

// 64 bits: 0xFF80, a 4-byte card number, the sum of its bytes, zero. A first byte of 0xEE isn't valid.
static bool acme_encode(const uint8_t *data, uint8_t *frame) {
    lf_bits_set(frame, 0, 16, 0xFF80);
    memcpy(frame + 2, data, 4);
    frame[6] = (uint8_t)(data[0] + data[1] + data[2] + data[3]);
    return data[0] != 0xEE;
}

static bool acme_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != 0xFF80 || frame[7] != 0 ||
            frame[6] != (uint8_t)(frame[2] + frame[3] + frame[4] + frame[5])) {
        return false;
    }
    memcpy(data, frame + 2, 4);
    return true;
}

static const protocol acme = {
    .data_size = 4,
    .mod = {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 64},
    .encode = acme_encode,
    .decode = acme_decode,
};

static const uint8_t card[4] = {0x00, 0x00, 0x05, 0x39};
static const uint8_t card_frame[8] = {0xFF, 0x80, 0x00, 0x00, 0x05, 0x39, 0x3E, 0x00};
"""

LOAD = (
    ACME
    + r"""
// The first byte picks PSK1 at RF/32 with 224 bits, FSK at RF/50 with 224 bits, or a bad description
static bool acme_describe(const uint8_t *data, lf_modulation_t *mod) {
    if (data[0] == 1) {
        *mod = (lf_modulation_t) {LF_MODULATION_PSK, LF_PSK_1, 128, 2, 0, 0, 224};
    } else if (data[0] == 2) {
        *mod = (lf_modulation_t) {LF_MODULATION_FSK, 0, 128, 8, 10, 0, 224};
    } else if (data[0] == 3) {
        mod->frame_bits = 0xFFFF;
    }
    return data[0] != 4;
}

int main(void) {
    static nrf_pwm_values_wave_form_t before[LF_WAVE_MAX_ENTRIES];
    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&acme, card, &ticks);
    assert(seq != NULL && ticks == 1);
    assert(seq->values.p_wave_form == lf_wave_buffer() && seq->length == 64 * 4 && seq->repeats == 0);
    lf_wave_t w = {.v = seq->values.p_wave_form, .n = seq->length / 4, .ticks_per_cycle = ticks};
    assert(lf_host_wave_matches(&acme.mod, &w, card_frame));

    protocol variable = acme;
    variable.describe = acme_describe;
    assert(lf_protocol_valid(&variable, card));

    // Invalid data leaves the buffer and the sequence alone. The FSK frame needs more entries than the buffer has.
    memcpy(before, lf_wave_buffer(), sizeof(before));
    for (uint8_t first = 2; first <= 5; first++) {
        const uint8_t data[4] = {first == 5 ? 0xEE : first};
        assert(!lf_protocol_valid(&variable, data));
        assert(lf_protocol_load(&variable, data, &ticks) == NULL);
        assert(memcmp(before, lf_wave_buffer(), sizeof(before)) == 0);
        assert(seq->length == 64 * 4 && seq->repeats == 0 && ticks == 1);
    }

    // The largest frame that has to fit: all zeros, so every subcarrier period is the short one
    const lf_modulation_t largest = {LF_MODULATION_FSK, 0, 50, 8, 10, 0, 224};
    const uint8_t zeros[LF_FRAME_MAX_BYTES] = {0};
    lf_wave_t count = {.cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = 1};
    assert(lf_wave_render(&largest, zeros, &count));

    // PSK uses one entry per bit
    const uint8_t psk[4] = {1};
    assert(lf_protocol_valid(&variable, psk));
    seq = lf_protocol_load(&variable, psk, &ticks);
    assert(seq != NULL && ticks == 8 && seq->length == 224 * 4 && seq->repeats == 63);

    // An entry that isn't a thin codec
    const protocol old = {.data_size = 4};
    assert(!lf_protocol_valid(&old, card));
    assert(lf_protocol_load(&old, card, &ticks) == NULL);
    return 0;
}
"""
)

SEARCH = (
    ACME
    + r"""
static uint8_t record_frames[32][LF_FRAME_MAX_BYTES];
static uint16_t recorded;
static bool record(const uint8_t *frame, uint8_t *data) {
    (void)data;
    assert(recorded < 32);
    memcpy(record_frames[recorded++], frame, LF_FRAME_MAX_BYTES);
    return false;
}

int main(void) {
    uint8_t data[4];
    for (uint16_t shift = 0; shift < 64; shift++) {
        for (int inverted = 0; inverted < 2; inverted++) {
            // Two frames' worth of a repeating card, starting anywhere in the frame
            uint8_t window[16] = {0};
            for (uint16_t i = 0; i < 128; i++) {
                lf_bit_set(window, i, lf_bit_get(card_frame, (i + shift) % 64) != inverted);
            }
            memset(data, 0, sizeof(data));
            assert(lf_protocol_search(&acme, window, 128, data));
            assert(memcmp(data, card, sizeof(card)) == 0);
            // One bit short of a whole frame
            memset(data, 0x5A, sizeof(data));
            assert(!lf_protocol_search(&acme, window, 63, data));
            assert(data[0] == 0x5A);
            // A window that only just holds the frame
            const uint16_t start = (64 - shift) % 64;
            assert(lf_protocol_search(&acme, window, start + 64, data));
            assert(start == 0 || !lf_protocol_search(&acme, window, start + 63, data));
        }
    }
    // Biphase bits have one polarity
    protocol biphase = acme;
    biphase.mod.coding = LF_ASK_BIPHASE;
    uint8_t inverted[8];
    for (uint8_t i = 0; i < sizeof(inverted); i++) {
        inverted[i] = (uint8_t)~card_frame[i];
    }
    assert(lf_protocol_search(&biphase, card_frame, 64, data));
    assert(lf_protocol_search(&acme, inverted, 64, data));
    assert(!lf_protocol_search(&biphase, inverted, 64, data));

    const uint8_t noise[16] = {0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE, 0xF0, 0x12, 0x34};
    assert(!lf_protocol_search(&acme, noise, 128, data));
    protocol no_decode = acme;
    no_decode.decode = NULL;
    assert(!lf_protocol_search(&no_decode, noise, 128, data));

    // Every frame length and start position: decode() gets the window's bits, then the same bits inverted, and zeros
    // after the frame. The window is a heap block of its exact size, so the sanitizer sees a read past it.
    protocol recorder = acme;
    recorder.decode = record;
    for (uint16_t frame_bits = 1; frame_bits <= LF_FRAME_MAX_BITS; frame_bits++) {
        recorder.mod.frame_bits = frame_bits;
        const uint16_t nbits = frame_bits + 9;
        uint8_t *bits = malloc((nbits + 7) / 8);
        for (uint16_t i = 0; i < (nbits + 7) / 8; i++) {
            bits[i] = (uint8_t)(i * 151 + frame_bits * 29);
        }
        recorded = 0;
        assert(!lf_protocol_search(&recorder, bits, nbits, data));
        assert(recorded == 2 * (nbits - frame_bits + 1));
        for (uint16_t call = 0; call < recorded; call++) {
            for (uint16_t i = 0; i < LF_FRAME_MAX_BITS; i++) {
                const bool expected = i < frame_bits && lf_bit_get(bits, call / 2 + i) != (call % 2);
                assert(lf_bit_get(record_frames[call], i) == expected);
            }
        }
        free(bits);
    }
    return 0;
}
"""
)

T55XX = (
    ACME
    + r"""
static void same(const lf_modulation_t *a, const lf_modulation_t *b) {
    assert(memcmp(a, b, sizeof(*a)) == 0);
}

int main(void) {
    // Block 0 as the firmware and Proxmark write it for known types
    static const struct {
        lf_modulation_t mod;
        uint32_t block0;
    } known[] = {
        {{LF_MODULATION_ASK, LF_ASK_MANCHESTER, 64, 0, 0, 0, 64}, T5577_EM410X_64_CONFIG},
        {{LF_MODULATION_ASK, LF_ASK_MANCHESTER, 64, 0, 0, 0, 128}, T5577_EM410X_ELECTRA_CONFIG},
        {{LF_MODULATION_ASK, LF_ASK_MANCHESTER, 32, 0, 0, 0, 64}, T5577_VIKING_CONFIG},
        {{LF_MODULATION_ASK, LF_ASK_NRZ, 32, 0, 0, LF_MODF_INVERT, 128}, T5577_PAC_CONFIG},
        {{LF_MODULATION_ASK, LF_ASK_BIPHASE, 64, 0, 0, LF_MODF_INVERT | LF_MODF_TWICE, 64}, T5577_JABLOTRON_CONFIG},
        {{LF_MODULATION_FSK, 0, 50, 8, 10, 0, 96}, T5577_HIDPROX_CONFIG},
        {{LF_MODULATION_FSK, 0, 64, 8, 10, 0, 64}, T5577_IOPROX_CONFIG},
        {{LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 64}, T5577_INDALA_64_CONFIG},
        {{LF_MODULATION_FSK, 0, 50, 5, 8, 0, 96}, T5577_BITRATE_RF_50 | T5577_MODULATION_FSK1 | 3 << T5577_MAXBLOCK_SHIFT},
    };
    for (size_t i = 0; i < sizeof(known) / sizeof(known[0]); i++) {
        lf_modulation_t back;
        assert(lf_modulation_to_t55xx(&known[i].mod) == known[i].block0);
        assert(lf_modulation_from_t55xx(known[i].block0, &back));
        same(&back, &known[i].mod);
        assert(lf_modulation_from_t55xx(known[i].block0 | T5577_PWD, &back));
        same(&back, &known[i].mod);
    }

    // Every block 0 that converts to a description converts back
    uint32_t converted = 0;
    for (uint32_t word = 0; word < (1u << 21); word += 8) {
        // Maxblock 0 and extended mode come below
        const uint32_t block0 = word & ~(uint32_t)(T5577_PWD | T5577_AOR | 0x100u | T5577_X_MODE);
        lf_modulation_t m;
        if (block0 != word || !(word & 0xE0u) || !lf_modulation_from_t55xx(block0, &m)) {
            continue;
        }
        const bool psk = m.modulation == LF_MODULATION_PSK;
        assert(lf_modulation_to_t55xx(&m) == (psk ? block0 : block0 & ~0xC00u));
        converted++;
    }
    assert(converted > 0);
    printf("%u\n", converted);

    lf_modulation_t m = known[0].mod;
    assert(!lf_modulation_from_t55xx(T5577_INDALA_64_CONFIG | 0xC00, &m));  // reserved subcarrier
    same(&m, &known[0].mod);
    // The entry of PAC has no LF_MODF_INVERT
    m = known[3].mod, m.flags = 0;
    assert(lf_modulation_to_t55xx(&m) == T5577_PAC_CONFIG);

    // Maxblock 0 sends block 0
    assert(lf_modulation_from_t55xx(T5577_BITRATE_RF_64 | T5577_MODULATION_MANCHESTER, &m) && m.frame_bits == 32);

    // Extended mode needs a master key of 6 or 9. With another key the chip stays in basic mode.
    for (uint32_t key = 0; key < 16; key++) {
        const uint32_t block0 = key << 28 | T5577_X_MODE | 24u << 18 | T5577_MODULATION_MANCHESTER | 2 << T5577_MAXBLOCK_SHIFT;
        assert(lf_modulation_from_t55xx(block0, &m));
        assert(m.bit_cycles == (key == 6 || key == 9 ? 50 : 8) && m.frame_bits == 64 && m.flags == 0);
    }
    const uint32_t extended = 0x60000000 | T5577_X_MODE;
    for (uint32_t n = 0; n < 64; n++) {
        assert(lf_modulation_from_t55xx(extended | n << 18 | T5577_MODULATION_PSK1 | 1 << T5577_MAXBLOCK_SHIFT, &m));
        assert(m.bit_cycles == 2 * n + 2);
    }
    // FDX-B, as Proxmark writes it: RF/32, biphase with inverse data, which is diphase
    assert(lf_modulation_from_t55xx(0x903F0082, &m));
    same(&m, &(lf_modulation_t) {LF_MODULATION_ASK, LF_ASK_BIPHASE, 32, 0, 0, LF_MODF_INVERT | LF_MODF_TWICE, 128});
    // Inverse data turns FSK2 into FSK2a and doesn't change PSK1. The description can't express it for the rest.
    const uint32_t inverse = extended | T5577_X_INVERSE_DATA | 24u << 18 | 3 << T5577_MAXBLOCK_SHIFT;
    assert(lf_modulation_from_t55xx(inverse | T5577_MODULATION_FSK2, &m));
    same(&m, &(lf_modulation_t) {LF_MODULATION_FSK, 0, 50, 8, 10, 0, 96});
    assert(lf_modulation_from_t55xx(inverse | T5577_MODULATION_PSK1, &m) && m.coding == LF_PSK_1);
    assert(!lf_modulation_from_t55xx(inverse | T5577_MODULATION_DIRECT, &m));
    assert(!lf_modulation_from_t55xx(inverse | T5577_MODULATION_MANCHESTER, &m));
    assert(!lf_modulation_from_t55xx(inverse | T5577_MODULATION_PSK2, &m));
    assert(!lf_modulation_from_t55xx(inverse | T5577_MODULATION_PSK3, &m));
    // The sequence start marker: two loops of two more bits each, and no terminator
    for (uint32_t blocks = 0; blocks < 8; blocks++) {
        const uint32_t block0 = extended | T5577_X_SEQUENCE_START_MARKER | T5577_MODULATION_MANCHESTER | 15u << 18;
        const bool ok = lf_modulation_from_t55xx(block0 | blocks << T5577_MAXBLOCK_SHIFT, &m);
        assert(ok == (blocks <= 3));
        assert(!ok || (m.frame_bits == 2 * ((blocks ? blocks : 1) * 32 + 2) && m.flags == 0));
    }

    // What a T5577 can't send
    m = known[0].mod, m.bit_cycles = 62;
    assert(lf_modulation_to_t55xx(&m) == 0);
    m = known[0].mod, m.flags = LF_MODF_INVERT;
    assert(lf_modulation_to_t55xx(&m) == 0);
    m = known[0].mod, m.frame_bits = 60;
    assert(lf_modulation_to_t55xx(&m) == 0);
    m = known[0].mod, m.frame_bits = 256;
    assert(lf_modulation_to_t55xx(&m) == 0);
    m = known[5].mod, m.sub_div_1 = 11;
    assert(lf_modulation_to_t55xx(&m) == 0);
    // Inverted FSK2a is FSK2
    m = known[5].mod, m.flags = LF_MODF_INVERT;
    assert(lf_modulation_to_t55xx(&m) == ((T5577_HIDPROX_CONFIG & ~T5577_MODULATION_FSK2a) | T5577_MODULATION_FSK2));

    uint32_t blks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&acme, card, blks) == 3);
    assert(blks[0] == T5577_VIKING_CONFIG && blks[3] == 0);
    assert(blks[1] == lf_bits_get(card_frame, 0, 32) && blks[2] == lf_bits_get(card_frame, 32, 32));
    protocol own_block0 = acme;
    own_block0.t55xx_block0 = T5577_VIKING_CONFIG | T5577_ST_TERMINATOR;
    assert(lf_protocol_t55xx_blocks(&own_block0, card, blks) == 3);
    assert(blks[0] == (T5577_VIKING_CONFIG | T5577_ST_TERMINATOR));
    const uint8_t invalid[4] = {0xEE};
    assert(lf_protocol_t55xx_blocks(&acme, invalid, blks) == 0);
    return 0;
}
"""
)

# Checks every type that lf_protocol_list.h turns on
REGISTRY = r"""
#include <assert.h>
#include <stdio.h>

#include "protocols/protocols.h"

#define LF_PROTOCOL(name) extern const protocol name;
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL

static void check(const char *name, const protocol *p) {
    printf("%s\n", name);
    fflush(stdout);
    // Another type with the same number would come first
    assert(lf_protocol_find(p->tag_type) == p);
    assert(p->encode != NULL && p->factory_data != NULL);
    assert(p->data_size > 0 && p->data_size <= LF_PROTOCOL_DATA_MAX);
    assert(lf_protocol_valid(p, p->factory_data));
}

int main(void) {
#define LF_PROTOCOL(name) check(#name, &name);
#include "protocols/lf_protocol_list.h"
#undef LF_PROTOCOL
    assert(lf_protocol_find(TAG_TYPE_UNDEFINED) == NULL);
    assert(lf_protocol_find(TAG_TYPE_MIFARE_1024) == NULL);
    return 0;
}
"""


class TestLfProtocol(unittest.TestCase):
    def test_load(self):
        compile_and_run(LOAD, sources=SOURCES)

    def test_registry(self):
        names = compile_and_run(
            REGISTRY,
            sources=REGISTRY_SOURCES,
            cflags=("-Wno-unused-parameter", "-Wno-sign-compare"),
        ).split()
        self.assertIn("em410x", names)

    def test_search(self):
        compile_and_run(
            SEARCH,
            sources=SOURCES,
            cflags=("-fsanitize=address,undefined", "-fno-sanitize-recover=all"),
        )

    def test_t55xx(self):
        # 8 rates, 7 lengths, with and without the terminator. ASK and FSK ignore the 4 subcarrier values, and PSK
        # accepts 3 of them.
        expected = 8 * 7 * 2 * (8 * 4 + 3 * 3)
        self.assertEqual(expected, int(compile_and_run(T55XX, sources=SOURCES)))


if __name__ == "__main__":
    unittest.main()
