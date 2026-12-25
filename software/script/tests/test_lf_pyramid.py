#!/usr/bin/env python3
"""Host tests for emulating Farpointe / Pyramid cards."""

import unittest

from lf_host import compile_and_run

TEST = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/pyramid.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

int main(void) {
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    // The card in a new slot
    static const uint8_t default_card[] = {
        0x00, 0x01, 0x01, 0x4A, 0x3E, 0x01, 0x01, 0x01, 0x01, 0x01, 0x01, 0x4A, 0xE3, 0x5E, 0x7F, 0x4F,
    };
    assert(pyramid.data_size == sizeof(default_card));
    assert(memcmp(pyramid.factory_data, default_card, sizeof(default_card)) == 0);

    uint32_t seed = 1;
    for (int round = 0; round < 500; round++) {
        uint8_t data[16];
        for (size_t i = 0; i < sizeof(data); i++) {
            seed = seed * 1103515245u + 12345u;
            data[i] = (uint8_t)(seed >> 16);
        }
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(pyramid.data_size == sizeof(data) && pyramid.encode(data, frame));

        // The waveform carries the frame, also where it wraps
        lf_wave_t w = {
            .v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&pyramid.mod), .allow_repeats = true,
        };
        assert(lf_wave_render(&pyramid.mod, frame, &w));
        assert(lf_host_wave_matches(&pyramid.mod, &w, frame));

        // The generic T5577 write puts the frame behind an FSK2a block 0 at RF/50
        uint32_t blks[8] = {0};
        uint32_t expected[8] = {0};
        assert(lf_protocol_t55xx_blocks(&pyramid, data, blks) == 5);
        expected[0] = T5577_BITRATE_RF_50 | T5577_MODULATION_FSK2a | (4 << T5577_MAXBLOCK_SHIFT);
        for (uint8_t i = 0; i < 4; i++) {
            expected[1 + i] = lf_bits_get(data, i * 32, 32);
        }
        assert(memcmp(blks, expected, sizeof(blks)) == 0);
    }
    return 0;
}
"""


class TestEmulation(unittest.TestCase):
    def test_emulation(self):
        compile_and_run(
            TEST,
            sources=(
                "protocols/pyramid.c",
                "utils/circular_buffer.c",
                "utils/fskdemod.c",
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=("-Wno-unused-parameter", "-Wno-sign-compare"),
        )


if __name__ == "__main__":
    unittest.main()
