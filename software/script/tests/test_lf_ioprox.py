#!/usr/bin/env python3
"""Host tests for the ioProx codec."""

import unittest

from lf_host import compile_and_run

TEST = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_fsk_card.h"
#include "protocols/ioprox.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

// 8 periods of fc/8 for a 0 and 6 of fc/11 for a 1
static void check_wave(const uint8_t *frame) {
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    lf_wave_t w = {.v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&ioprox.mod, false)};
    assert(w.ticks_per_cycle == 1 && lf_wave_render(&ioprox.mod, frame, &w));
    uint16_t entry = 0;
    for (uint16_t bit = 0; bit < 64; bit++) {
        const bool one = lf_bit_get(frame, bit);
        for (uint8_t i = 0; i < (one ? 6 : 8); i++, entry++) {
            assert(v[entry].counter_top == (one ? 11 : 8) && v[entry].channel_0 == (one ? 5 : 4));
        }
    }
    assert(w.n == entry && w.repeats == 0);
}

int main(void) {
    // The card in a new slot
    static const uint8_t default_card[] = {
        0x01, 0xAA, 0x30, 0x39, 0x00, 0x78, 0x6A, 0xA0, 0x33, 0x09, 0xCF, 0xEF, 0x00, 0x00, 0x00, 0x00,
    };
    assert(ioprox.data_size == sizeof(default_card));
    assert(memcmp(ioprox.factory_data, default_card, sizeof(default_card)) == 0);

    for (uint16_t round = 0; round < 500; round++) {
        uint8_t card[16] = {0};
        if (round == 0) {
            memcpy(card, default_card, sizeof(card));
        } else {
            const uint8_t version = lf_host_random_byte();
            const uint8_t facility = lf_host_random_byte();
            const uint16_t number = (uint16_t)(lf_host_random_byte() << 8 | lf_host_random_byte());
            assert(ioprox_encode_params_to_data(version, facility, number, card));
        }
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(ioprox.encode(card, frame));
        check_wave(frame);

        // The generic T5577 write puts the same card on a T5577 as the type's own command
        uint32_t blks[8] = {0};
        uint32_t expected[8] = {0};
        assert(lf_protocol_t55xx_blocks(&ioprox, card, blks) == ioprox_t55xx_writer(card, expected));
        assert(memcmp(blks, expected, sizeof(blks)) == 0);

        uint8_t data[LF_PROTOCOL_DATA_MAX];
        memset(data, 0xA5, sizeof(data));
        assert(ioprox.decode(frame, data) && memcmp(data, card, sizeof(card)) == 0 && data[sizeof(card)] == 0xA5);
        for (uint8_t inverted = 0; inverted < 2; inverted++) {
            assert(lf_host_search_card(&ioprox, frame, inverted, data) && memcmp(data, card, sizeof(card)) == 0);
        }
        assert(lf_host_read_card(&ioprox, frame, data) && memcmp(data, card, sizeof(card)) == 0);

        // Every wrong bit breaks the preamble, a separator or the checksum
        for (uint16_t bit = 0; bit < 64; bit++) {
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            memset(data, 0xA5, sizeof(data));
            assert(!ioprox.decode(frame, data) && data[0] == 0xA5);
            assert(!lf_host_search_card(&ioprox, frame, false, data));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
        // The reader accepts a frame with one wrong separator, and decode() doesn't
        lf_bit_set(frame, 17 + 9 * (round % 6), false);
        assert(!ioprox.decode(frame, data));
        assert(lf_host_read_card(&ioprox, frame, data) && memcmp(data, card, 4) == 0);
    }
    return 0;
}
"""


class TestIoProx(unittest.TestCase):
    def test_codec(self):
        compile_and_run(
            TEST,
            sources=(
                "protocols/ioprox.c",
                "protocols/lf_protocol.c",
                "utils/fskdemod.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=("-O2", "-Wno-unused-parameter", "-Wno-sign-compare"),
        )


if __name__ == "__main__":
    unittest.main()
