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

// The waveform that a slot plays: exactly 64 bits of 64 cycles, and the type's own reader reads it
static void check_wave(const uint8_t *card, const uint8_t *frame) {
    uint8_t ticks_per_cycle = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&ioprox, card, &ticks_per_cycle);
    assert(seq != NULL && ticks_per_cycle == 1 && seq->repeats == 0);
    lf_wave_t w = {.v = seq->values.p_wave_form, .n = seq->length / 4, .ticks_per_cycle = ticks_per_cycle};
    assert(lf_host_wave_ticks(&w) == 64 * 64);
    uint16_t entry = 0;
    uint32_t cycles = 0;
    for (uint16_t bit = 0; bit < 64; bit++) {
        // Each bit ends within half a period of its boundary. Only the last two bits may have periods of 11 cycles.
        const uint16_t top = lf_bit_get(frame, bit) ? 10 : 8;
        const uint32_t boundary = (bit + 1) * 64;
        while (entry < w.n && 2 * cycles + top < 2 * boundary) {
            const uint16_t length = w.v[entry].counter_top;
            assert(length == top || (bit >= 62 && length == 11));
            assert(w.v[entry].channel_0 == length / 2);
            cycles += length;
            entry++;
        }
        assert(2 * cycles + top >= 2 * boundary);
    }
    assert(entry == w.n);

    uint8_t *levels = lf_host_wave_levels(&w);
    void *codec = ioprox.alloc();
    ioprox.decoder.start(codec, 0);
    uint32_t t = 0;
    while (!ioprox.decoder.feed(codec, levels[t % cycles] ? 3000 : 1000)) {
        t++;
        assert(t < 3 * cycles);
    }
    assert(memcmp(ioprox.get_data(codec), card, ioprox.data_size) == 0);
    ioprox.free(codec);
    free(levels);

    // In time with a reader's carrier, 1000 ppm fast. The frame is still 64 bits of 64 cycles, now of that carrier.
    seq = lf_protocol_render(10000, &ticks_per_cycle);
    assert(seq != NULL && ticks_per_cycle == LF_TICKS_PER_CYCLE_TRIM && seq->length / 4 == w.n);
    w.ticks_per_cycle = ticks_per_cycle;
    const uint32_t ticks = 64 * 64 * LF_TICKS_PER_CYCLE_TRIM;
    assert(lf_host_wave_ticks(&w) == (ticks * 1000 + 500) / 1001);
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
        check_wave(card, frame);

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
