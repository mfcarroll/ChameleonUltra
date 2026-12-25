#!/usr/bin/env python3
"""Host tests for the HID Prox codec."""

import unittest

from lf_host import compile_and_run

TEST = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_fsk_card.h"
#include "protocols/hidprox.h"
#include "protocols/t55xx.h"
#include "utils/lf_wave.h"

static wiegand_card_t to_card(const uint8_t *data) {
    return (wiegand_card_t) {
        .format = data[0],
        .facility_code = lf_bits_get(data, 8, 32),
        .card_number = (uint64_t)data[5] << 32 | lf_bits_get(data, 48, 32),
        .issue_level = data[10],
        .oem = lf_bits_get(data, 88, 16),
    };
}

static void encode(const uint8_t *data, uint8_t *frame) {
    memset(frame, 0, LF_FRAME_MAX_BYTES);
    assert(hidprox.encode(data, frame));
}

// 6 periods of fc/8 for a 0 and 5 of fc/10 for a 1
static void check_wave(const uint8_t *frame) {
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    lf_wave_t w = {.v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&hidprox.mod, false)};
    assert(w.ticks_per_cycle == 1 && lf_wave_render(&hidprox.mod, frame, &w));
    uint16_t entry = 0;
    for (uint16_t bit = 0; bit < 96; bit++) {
        const bool one = lf_bit_get(frame, bit);
        for (uint8_t i = 0; i < (one ? 5 : 6); i++, entry++) {
            assert(v[entry].counter_top == (one ? 10 : 8) && v[entry].channel_0 == (one ? 5 : 4));
        }
    }
    assert(w.n == entry && w.repeats == 0);
}

int main(void) {
    // The card in a new slot
    static const uint8_t default_card[] = {
        0x01, 0x00, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x51, 0x45, 0x00, 0x00, 0x00,
    };
    assert(hidprox.data_size == sizeof(default_card));
    assert(memcmp(hidprox.factory_data, default_card, sizeof(default_card)) == 0);

    for (uint8_t format = H10301; format <= ACTPHID; format++) {
        uint16_t cards = 0;
        uint16_t reader_differs = 0;
        for (uint8_t round = 0; round < 100; round++) {
            uint8_t data[13] = {format};
            for (uint8_t i = 1; i < sizeof(data); i++) {
                data[i] = lf_host_random_byte();
            }
            uint8_t frame[LF_FRAME_MAX_BYTES];
            encode(data, frame);
            check_wave(frame);

            // The generic T5577 write puts the same card on a T5577 as the type's own command
            uint32_t blks[8] = {0};
            uint32_t expected[8] = {0};
            wiegand_card_t card = to_card(data);
            assert(lf_protocol_t55xx_blocks(&hidprox, data, blks) == hidprox_t55xx_writer(&card, expected));
            assert(memcmp(blks, expected, sizeof(blks)) == 0);

            uint8_t found[LF_PROTOCOL_DATA_MAX];
            uint8_t again[LF_FRAME_MAX_BYTES];
            memset(found, 0xA5, sizeof(found));
            if (pack(&card) == 0) {
                // The frame of a format that doesn't exist
                assert(lf_bits_get(frame, 0, 32) == 0 && !hidprox.decode(frame, found) && found[0] == 0xA5);
                continue;
            }
            cards++;

            // decode() may name another format, but always the same bits
            assert(hidprox.decode(frame, found) && found[hidprox.data_size] == 0xA5);
            encode(found, again);
            assert(memcmp(again, frame, sizeof(frame)) == 0);
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t searched[LF_PROTOCOL_DATA_MAX];
                assert(lf_host_search_card(&hidprox, frame, inverted, searched));
                assert(memcmp(searched, found, hidprox.data_size) == 0);
            }

            // The reader takes the first format whose checks pass. If that isn't decode()'s, its fields lost some bits.
            uint8_t read[13];
            assert(lf_host_read_card(&hidprox, frame, read));
            if (memcmp(read, found, sizeof(read)) != 0) {
                encode(read, again);
                assert(memcmp(again, frame, sizeof(frame)) != 0);
                reader_differs++;
            }

            // One wrong bit breaks the start of the frame or a Manchester pair
            memset(found, 0xA5, sizeof(found));
            for (uint16_t bit = 0; bit < 96; bit++) {
                lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
                assert(!hidprox.decode(frame, found) && found[0] == 0xA5);
                lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            }
            // One wrong card bit, which swaps a pair. H10301's parity bits cover its 26 bits. The 18 bits in front of
            // them hold the card's length.
            for (uint16_t bit = 8; bit < 96; bit += 2) {
                const uint32_t pair = lf_bits_get(frame, bit, 2);
                lf_bits_set(frame, bit, 2, pair ^ 3);
                if (hidprox.decode(frame, found)) {
                    assert(format != H10301 || bit < 8 + 18 * 2);
                    encode(found, again);
                    assert(memcmp(again, frame, sizeof(frame)) == 0);
                }
                lf_bits_set(frame, bit, 2, pair);
            }
        }
        printf("%u %u %u\n", format, cards, reader_differs);
    }

    // 44 zero card bits. pack() returns 0 for an invalid card, so no slot data can play this frame.
    uint8_t zero[LF_FRAME_MAX_BYTES] = {0x1D, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55, 0x55};
    uint8_t found[LF_PROTOCOL_DATA_MAX];
    assert(!hidprox.decode(zero, found));
    return 0;
}
"""


class TestHIDProx(unittest.TestCase):
    def test_codec(self):
        output = compile_and_run(
            TEST,
            sources=(
                "protocols/hidprox.c",
                "protocols/wiegand.c",
                "protocols/lf_protocol.c",
                "utils/circular_buffer.c",
                "utils/fskdemod.c",
                "utils/lf_modulation.c",
                "utils/lf_wave.c",
                "../../hex_utils.c",
                "../../parity.c",
            ),
            cflags=("-O2", "-Wno-unused-parameter", "-Wno-sign-compare"),
        )
        rows = [tuple(map(int, line.split())) for line in output.splitlines()]
        # Formats 31 to 41 have a name but no bit layout
        self.assertEqual(
            [*range(1, 31), 42], [name for name, cards, _ in rows if cards]
        )
        # The formats of cards that the reader can report as another format, which holds fewer of the card's bits:
        # HPP32, KASTLE, KANTECH, WIE32, SMP34, HGEN37 and ACTPHID
        self.assertEqual(
            [11, 12, 13, 14, 19, 29, 42],
            [name for name, _, differs in rows if differs],
        )


if __name__ == "__main__":
    unittest.main()
