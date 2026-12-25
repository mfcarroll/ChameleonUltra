#!/usr/bin/env python3
"""Host tests for the InstaFob codec and its CLI module, with made-up cards."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import compile_and_run  # noqa: E402
from lf_protocols.instafob import PROTOCOL  # noqa: E402

SOURCES = (
    "protocols/thin/instafob.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# Made-up cards
CARDS = ("00000539", "00000000", "FFFFFFFF", "12345678", "00107060")
BLOCK_0 = "000880E8"


def frame_of(card):
    # Momentum's protocol_insta_fob.c: block 1 is fixed, block 2 is the card and blocks 3 to 7 are zero
    return "00107060" + card + "00000000" * 5


CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

extern const protocol instafob;

// Prints the T5577 blocks for the slot data in argv[1], or for the factory data without an argument
int main(int argc, char **argv) {
    uint8_t data[4];
    assert(instafob.tag_type == 140 && instafob.data_size == sizeof(data));
    memcpy(data, instafob.factory_data, sizeof(data));
    for (size_t i = 0; argc > 1 && i < sizeof(data); i++) {
        unsigned value;
        assert(sscanf(argv[1] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    const lf_modulation_t *mod = &instafob.mod;
    assert(mod->modulation == LF_MODULATION_ASK && mod->coding == LF_ASK_MANCHESTER);
    assert(mod->bit_cycles == 32 && mod->frame_bits == 224 && mod->flags == LF_MODF_TERMINATOR);
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(instafob.encode(data, frame));

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&instafob, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == (224 + 4) * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = 228, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(mod, &w, frame));

    // Every start position in both polarities. Only the true one may pass.
    const uint8_t untouched[4] = {1, 2, 3, 4};
    uint8_t back[4];
    for (uint16_t shift = 0; shift < 224; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
            memcpy(back, untouched, sizeof(back));
            for (uint16_t i = 0; i < 224; i++) {
                lf_bit_set(turned, i, lf_bit_get(frame, (i + shift) % 224) != invert);
            }
            const bool aligned = shift == 0 && !invert;
            assert(instafob.decode(turned, back) == aligned);
            assert(memcmp(back, aligned ? data : untouched, sizeof(back)) == 0);
        }
    }

    // One wrong bit in a fixed bit. The card data has no check.
    memcpy(back, untouched, sizeof(back));
    for (uint16_t bit = 0; bit < 224; bit++) {
        if (bit >= 32 && bit < 64) {
            continue;
        }
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        assert(!instafob.decode(frame, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(&instafob, data, blocks);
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


class TestInstaFob(unittest.TestCase):
    def test_codec(self):
        for card in CARDS:
            with self.subTest(card=card):
                data = card_from_command("--id", card)
                out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
                self.assertEqual(out, BLOCK_0 + frame_of(card))

    def test_factory_card(self):
        out = compile_and_run(CODEC, sources=SOURCES)
        self.assertEqual(out, BLOCK_0 + frame_of(CARDS[0]))

    def test_cli(self):
        self.assertEqual(PROTOCOL.tag_type, 140)
        self.assertEqual(PROTOCOL.name, "instafob")
        for card in CARDS:
            data = card_from_command("--id", card.lower())
            self.assertEqual(PROTOCOL.describe_card(data), [("ID", card)])
        self.assertIsNone(parse_card())
        for card in ("539", "000005390", "0000053G"):
            with self.subTest(card=card), self.assertRaises(ArgsParserError):
                parse_card("--id", card)


if __name__ == "__main__":
    unittest.main()
