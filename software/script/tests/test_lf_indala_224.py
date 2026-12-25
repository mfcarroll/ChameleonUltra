#!/usr/bin/env python3
"""Host tests for the Indala 224-bit codec and its client module."""

import argparse
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import indala_224

# The card in the firmware's default data. It is made up.
DEFAULT_CARD = "80000000" + "8F49D2A1" * 6


def frame(card_data):
    """A frame in hex: the preamble and 194 bits of card data"""
    return f"{1 << 223 | card_data:056X}"


# Random card data, with an odd and an even number of ones, and the fewest ones that are accepted.
# Proxmark's clone copies the frame into blocks 1 to 7 as it is, so the frame is also the expected T5577 data.
_random = random.Random(224)
FRAMES = [
    DEFAULT_CARD,
    *(frame(_random.getrandbits(194)) for _ in range(6)),
    frame(0b11111111),
]
VECTORS = [(value, value) for value in FRAMES]

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol indala_224;

int main(int argc, char **argv) {
    const lf_modulation_t *mod = &indala_224.mod;
    uint8_t untouched[28];
    memset(untouched, 0xA5, sizeof(untouched));

    assert(indala_224.tag_type == 301 && indala_224.data_size == 28);
    assert(mod->modulation == LF_MODULATION_PSK && mod->coding == LF_PSK_2 && mod->flags == LF_MODF_TWICE);
    assert(mod->bit_cycles == 32 && mod->sub_div_0 == 2 && mod->frame_bits == 224);

    for (int arg = 1; arg < argc; arg++) {
        uint8_t data[28];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        uint8_t back[28];
        unsigned ones = 0;
        for (size_t i = 0; i < sizeof(data); i++) {
            unsigned value;
            assert(sscanf(argv[arg] + 2 * i, "%2x", &value) == 1);
            data[i] = (uint8_t)value;
        }
        if (arg == 1) {
            assert(memcmp(data, indala_224.factory_data, sizeof(data)) == 0);
        }
        assert(indala_224.encode(data, frame));
        assert(memcmp(frame, data, sizeof(data)) == 0);
        assert(indala_224.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);
        for (uint16_t bit = 0; bit < 224; bit++) {
            ones += lf_bit_get(frame, bit);
        }

        // One flipped bit: the preamble is checked, and a frame with 8 ones counts as noise
        for (uint16_t bit = 0; bit < 224; bit++) {
            const bool ok = bit >= 30 && (ones > 9 || !lf_bit_get(frame, bit));
            uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
            memcpy(back, untouched, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            assert(indala_224.decode(frame, back) == ok);
            assert(memcmp(back, ok ? frame : untouched, sizeof(back)) == 0);
            assert(indala_224.encode(frame, unused) == ok);
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
    }
    return 0;
}
"""

AIR = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol indala_224;

static uint32_t hex_word(const char *hex) {
    unsigned value;
    assert(sscanf(hex, "%8x", &value) == 1);
    return value;
}

int main(int argc, char **argv) {
    const uint16_t bits = indala_224.mod.frame_bits;
    const uint16_t copies = indala_224.mod.flags & LF_MODF_TWICE ? 2 : 1;
    assert(argc > 2);
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[28];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        for (size_t i = 0; i < sizeof(data); i++) {
            unsigned value;
            assert(sscanf(argv[arg] + 2 * i, "%2x", &value) == 1);
            data[i] = (uint8_t)value;
        }

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&indala_224, data, blocks) == bits / 32 + 1);
        assert(blocks[0] == 0x000820E0);
        for (uint16_t i = 0; i < bits / 32; i++) {
            assert(blocks[1 + i] == hex_word(argv[arg + 1] + 8 * i));
            lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&indala_224, data, &ticks);
        assert(seq != NULL && ticks == 8);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // One entry per bit, and 32 carrier cycles per bit at 8 ticks per cycle
        assert(w.n == bits * copies);
        assert(lf_host_wave_ticks(&w) == (uint32_t)bits * copies * 32 * 8);
        assert(lf_host_wave_matches(&indala_224.mod, &w, frame));

        // Two frames' worth of the repeating card, from every start position and in both polarities
        for (uint16_t start = 0; start < bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[28] = {0};
                for (uint16_t i = 0; i < 2 * bits; i++) {
                    lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits) != inverted);
                }
                assert(lf_protocol_search(&indala_224, window, 2 * bits, back));
                assert(memcmp(back, data, sizeof(data)) == 0);
            }
        }
    }
    return 0;
}
"""

# The base's code that the test above links
AIR_SOURCES = (
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)


class TestIndala224(unittest.TestCase):
    def test_codec(self):
        self.assertEqual({bin(int(f, 16)).count("1") % 2 for f in FRAMES}, {0, 1})
        compile_and_run(CODEC, sources=["protocols/thin/indala_224.c"], args=FRAMES)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(
            AIR, sources=[*AIR_SOURCES, "protocols/thin/indala_224.c"], args=args
        )

    def test_client_card(self):
        self.assertEqual(indala_224.PROTOCOL.tag_type, 301)
        self.assertEqual(str(indala_224.PROTOCOL.tag_type), "Indala 224-bit")
        self.assertEqual(indala_224.PROTOCOL.name, "indala224")
        self.assertIsNone(self.card())
        for value in FRAMES:
            card = self.card("--raw", value)
            self.assertEqual(card, bytes.fromhex(value))
            self.assertEqual(indala_224.PROTOCOL.describe_card(card), [("Raw", value)])

    def test_client_proxmark_start(self):
        # Proxmark prints a frame that ends in 10 and has a 1 at bit 30 from two bits before its start
        value = int(frame(1 << 193 | 0x1234567A), 16)
        printed = 0b10 << 222 | value >> 2
        self.assertEqual(
            self.card("--raw", f"{printed:056X}"), value.to_bytes(28, "big")
        )

    def test_client_refuses(self):
        for raw in (
            "",
            DEFAULT_CARD[2:],
            DEFAULT_CARD + "00",
            "zz" + DEFAULT_CARD[2:],
            "00" + DEFAULT_CARD[2:],
            "C0" + DEFAULT_CARD[2:],
            "80000004" + DEFAULT_CARD[8:],
            # Not the start that Proxmark prints: bit 32 is 0
            "A0000000" + "0" + DEFAULT_CARD[9:],
            frame(0b1111111),
        ):
            with self.assertRaises(ArgsParserError, msg=raw):
                self.card("--raw", raw)

    def test_client_invalid_slot_data(self):
        for data in ("00" + DEFAULT_CARD[2:], "", "00" + DEFAULT_CARD):
            with self.assertRaises(ValueError, msg=data):
                indala_224.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        indala_224.PROTOCOL.add_card_args(parser)
        return indala_224.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
