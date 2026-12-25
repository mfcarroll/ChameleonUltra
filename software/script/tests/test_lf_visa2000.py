#!/usr/bin/env python3
"""Host tests for the Visa2000 codec and its CLI module, with made-up cards."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import compile_and_run  # noqa: E402
from lf_protocols.visa2000 import PROTOCOL  # noqa: E402

SOURCES = (
    "protocols/thin/visa2000.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# Made-up cards. The check bits are from Proxmark3's visa_parity() and visa_chksum() in cmdlfvisa2000.c.
VECTORS = (
    (1337, "56495332000005390000000F"),
    (0, "564953320000000000000000"),
    (4294967295, "56495332FFFFFFFF00000000"),
    (305419896, "564953321234567800000D38"),
    (2596069104, "564953329ABCDEF0000002C8"),
)
BLOCK_0 = "00148068"

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

extern const protocol visa2000;

// Prints the T5577 blocks for the slot data in argv[1], or for the factory data without an argument
int main(int argc, char **argv) {
    uint8_t data[4];
    assert(visa2000.tag_type == 165 && visa2000.data_size == sizeof(data));
    memcpy(data, visa2000.factory_data, sizeof(data));
    for (size_t i = 0; argc > 1 && i < sizeof(data); i++) {
        unsigned value;
        assert(sscanf(argv[1] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    const lf_modulation_t *mod = &visa2000.mod;
    assert(mod->modulation == LF_MODULATION_ASK && mod->coding == LF_ASK_MANCHESTER);
    assert(mod->bit_cycles == 64 && mod->frame_bits == 96 && mod->flags == LF_MODF_TERMINATOR);
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(visa2000.encode(data, frame));

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&visa2000, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == (96 + 4) * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = 100, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(mod, &w, frame));

    // Every start position in both polarities. Only the true one may pass.
    const uint8_t untouched[4] = {1, 2, 3, 4};
    uint8_t back[4];
    for (uint16_t shift = 0; shift < 96; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
            memcpy(back, untouched, sizeof(back));
            for (uint16_t i = 0; i < 96; i++) {
                lf_bit_set(turned, i, lf_bit_get(frame, (i + shift) % 96) != invert);
            }
            const bool aligned = shift == 0 && !invert;
            assert(visa2000.decode(turned, back) == aligned);
            assert(memcmp(back, aligned ? data : untouched, sizeof(back)) == 0);
        }
    }

    // One wrong bit anywhere
    memcpy(back, untouched, sizeof(back));
    for (uint16_t bit = 0; bit < 96; bit++) {
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        assert(!visa2000.decode(frame, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }

    // Two wrong bits in one digit keep its parity, and the same bit wrong in two digits keeps the XOR
    const uint16_t pairs[2][2] = {{32, 33}, {32, 36}};
    for (uint8_t i = 0; i < 2; i++) {
        uint8_t wrong[LF_FRAME_MAX_BYTES];
        memcpy(wrong, frame, sizeof(wrong));
        lf_bit_set(wrong, pairs[i][0], !lf_bit_get(wrong, pairs[i][0]));
        lf_bit_set(wrong, pairs[i][1], !lf_bit_get(wrong, pairs[i][1]));
        assert(!visa2000.decode(wrong, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
    }

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(&visa2000, data, blocks);
    for (uint8_t i = 0; i < count; i++) {
        printf("%08X", (unsigned)blocks[i]);
    }

    return 0;
}
"""


def parse_card(*argv):
    parser = argparse.ArgumentParser()
    PROTOCOL.add_card_args(parser)
    return PROTOCOL.card_from_args(parser.parse_args(argv))


def card_from_command(*argv):
    card_data = parse_card(*argv)
    assert card_data is not None
    return card_data


class TestVisa2000(unittest.TestCase):
    def test_codec_matches_proxmark(self):
        for card, frame in VECTORS:
            with self.subTest(card=card):
                data = card_from_command("--cn", str(card))
                out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
                self.assertEqual(out, BLOCK_0 + frame)

    def test_factory_card(self):
        out = compile_and_run(CODEC, sources=SOURCES)
        self.assertEqual(out, BLOCK_0 + VECTORS[0][1])

    def test_cli(self):
        for card, frame in VECTORS:
            self.assertEqual(
                PROTOCOL.describe_card(card_from_command("--cn", str(card))),
                [("Card", str(card)), ("Raw", frame)],
            )
        self.assertEqual(PROTOCOL.tag_type, 165)
        self.assertEqual(PROTOCOL.name, "visa2000")
        self.assertIsNone(parse_card())
        for card in ("-1", "4294967296"):
            with self.subTest(card=card), self.assertRaises(ArgsParserError):
                card_from_command("--cn", card)


if __name__ == "__main__":
    unittest.main()
