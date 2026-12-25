#!/usr/bin/env python3
"""Host tests for emulating Indala 64-bit cards."""

import unittest

from lf_host import compile_and_run

TEST = r"""
#include <assert.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/indala.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

int main(void) {
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    // The card in a new slot
    static const uint8_t default_card[] = {0xA0, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1};
    assert(indala.data_size == sizeof(default_card));
    assert(memcmp(indala.factory_data, default_card, sizeof(default_card)) == 0);

    uint32_t seed = 1;
    for (int round = 0; round < 500; round++) {
        uint8_t data[8];
        for (size_t i = 0; i < sizeof(data); i++) {
            seed = seed * 1103515245u + 12345u;
            data[i] = (uint8_t)(seed >> 16);
        }
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(indala.data_size == sizeof(data) && indala.encode(data, frame));

        // The waveform carries the frame, also where it wraps
        lf_wave_t w = {
            .v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&indala.mod), .allow_repeats = true,
        };
        assert(lf_wave_render(&indala.mod, frame, &w));
        assert(lf_host_wave_matches(&indala.mod, &w, frame));
        // One entry per bit, each played 16 times
        assert(w.n == 64 && w.repeats == 15);

        // The generic T5577 write puts the same card on a T5577 as the type's own command
        uint32_t blks[8] = {0};
        uint32_t expected[8] = {0};
        assert(lf_protocol_t55xx_blocks(&indala, data, blks) == indala_t55xx_writer(data, expected));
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
                "protocols/indala.c",
                "protocols/lf_protocol.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
            ),
            cflags=("-Wno-unused-parameter", "-Wno-sign-compare"),
        )


if __name__ == "__main__":
    unittest.main()
