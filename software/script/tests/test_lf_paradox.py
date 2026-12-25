#!/usr/bin/env python3
"""Host tests for emulating Paradox cards and for the codec's decode function."""

import unittest

from lf_host import compile_and_run

TEST = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_fsk_card.h"
#include "protocols/paradox.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

// 6 periods of fc/8 for a 0 and 5 of fc/10 for a 1
static void check_wave(const uint8_t *frame) {
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    lf_wave_t w = {.v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&paradox.mod, false)};
    assert(w.ticks_per_cycle == 1 && lf_wave_render(&paradox.mod, frame, &w));
    uint16_t entry = 0;
    for (uint16_t bit = 0; bit < 96; bit++) {
        const bool one = lf_bit_get(frame, bit);
        for (uint8_t i = 0; i < (one ? 5 : 6); i++, entry++) {
            assert(v[entry].counter_top == (one ? 10 : 8) && v[entry].channel_0 == (one ? 5 : 4));
        }
    }
    assert(w.n == entry && w.repeats == 0);
}

// Data bits 34 to 41 hold a CRC-8/MAXIM of the 68 Manchester bits in front of it, with four zeros first and a final XOR
// of 0x06
static void set_crc(uint8_t *data) {
    uint8_t bits[72] = {0};
    for (uint8_t i = 0; i < 34; i++) {
        bits[4 + 2 * i] = lf_bit_get(data, i);
        bits[5 + 2 * i] = !bits[4 + 2 * i];
    }
    uint8_t crc = 0;
    for (uint8_t i = 0; i < 72; i += 8) {
        for (uint8_t k = 0; k < 8; k++) {
            crc ^= (uint8_t)(bits[i + k] << (7 - k));
        }
        for (uint8_t k = 0; k < 8; k++) {
            crc = (uint8_t)(crc >> 1 ^ (crc & 1 ? 0x8C : 0));
        }
    }
    lf_bits_set(data, 34, 8, crc ^ 0x06);
}

int main(void) {
    // The card in a new slot
    static const uint8_t default_card[] = {0x00, 0x00, 0x40, 0x00, 0x7A, 0xF0};
    assert(paradox.data_size == sizeof(default_card));
    assert(memcmp(paradox.factory_data, default_card, sizeof(default_card)) == 0);

    for (uint16_t round = 0; round < 500; round++) {
        uint8_t card[6];
        for (uint8_t i = 0; i < sizeof(card); i++) {
            card[i] = round == 0 ? default_card[i] : lf_host_random_byte();
        }
        card[5] &= 0xF0;  // 44 bits are sent
        set_crc(card);
        assert(round != 0 || memcmp(card, default_card, sizeof(card)) == 0);
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(paradox.encode(card, frame));
        check_wave(frame);

        // The generic T5577 write puts the same card on a T5577 as the type's own command
        uint32_t blks[8] = {0};
        uint32_t expected[8] = {0};
        assert(lf_protocol_t55xx_blocks(&paradox, card, blks) == paradox_t55xx_writer(card, expected));
        assert(memcmp(blks, expected, sizeof(blks)) == 0);

        uint8_t data[LF_PROTOCOL_DATA_MAX];
        memset(data, 0xA5, sizeof(data));
        assert(paradox.decode(frame, data) && memcmp(data, card, sizeof(card)) == 0 && data[sizeof(card)] == 0xA5);
        for (uint8_t inverted = 0; inverted < 2; inverted++) {
            assert(lf_host_search_card(&paradox, frame, inverted, data) && memcmp(data, card, sizeof(card)) == 0);
        }
        assert(lf_host_read_card(&paradox, frame, data) && memcmp(data, card, sizeof(card)) == 0);

        // One wrong bit breaks the preamble or a Manchester pair
        for (uint16_t bit = 0; bit < 96; bit++) {
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            memset(data, 0xA5, sizeof(data));
            assert(!paradox.decode(frame, data) && data[0] == 0xA5);
            assert(round >= 5 || !lf_host_read_card(&paradox, frame, data));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
        // One wrong data bit, which swaps a pair, breaks the CRC. The last two data bits aren't checked.
        for (uint8_t i = 0; i < 44; i++) {
            const uint32_t pair = lf_bits_get(frame, 8 + 2 * i, 2);
            lf_bits_set(frame, 8 + 2 * i, 2, pair ^ 3);
            assert(paradox.decode(frame, data) == (i >= 42));
            assert(round >= 5 || lf_host_read_card(&paradox, frame, data) == (i >= 42));
            lf_bits_set(frame, 8 + 2 * i, 2, pair);
        }
    }
    return 0;
}
"""


class TestParadox(unittest.TestCase):
    def test_codec(self):
        compile_and_run(
            TEST,
            sources=(
                "protocols/paradox.c",
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=("-O2", "-Wno-unused-parameter", "-Wno-sign-compare"),
        )


if __name__ == "__main__":
    unittest.main()
