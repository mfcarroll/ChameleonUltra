#!/usr/bin/env python3
"""Host tests for the EM410x types at RF/16 and RF/32 and their CLI modules, with made-up cards."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import LF, compile_and_run  # noqa: E402
from lf_protocols import em410x_16, em410x_32  # noqa: E402

SOURCES = (
    "protocols/em410x.c",
    "protocols/lf_protocol.c",
    "protocols/lf_protocol_registry.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
    "utils/manchester.c",
    "../../hex_utils.c",
    "../../parity.c",
    # The registry names every type in lf_protocol_list.h
    *(f"protocols/thin/{path.name}" for path in LF.glob("protocols/thin/*.c")),
)

# Made-up IDs. The frames are from Proxmark3's CmdEM410xClone() in cmdlfem410x.c.
VECTORS = (
    ("0000000539", "FF80000000051A5E"),
    ("0000000000", "FF80000000000000"),
    ("FFFFFFFFFF", "FFFBDEF7BDEF7BC0"),
    ("0123456789", "FF80653254C7C642"),
    ("DEADBEEF88", "FFEFB4DDFBDF4620"),
)
# Rate, tag type, and block 0 from Proxmark3's copy_em410x_to_t55xx() in lfops.c
RATES = ((16, 101, "00048040"), (32, 102, "00088040"))
MODULES = {16: em410x_16.PROTOCOL, 32: em410x_32.PROTOCOL}

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/em410x.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

// argv: the rate, then the slot data. Prints the T5577 blocks for the slot data, or for the factory data without it.
int main(int argc, char **argv) {
    const int rate = atoi(argv[1]);
    const protocol *p = rate == 16 ? &em410x_16 : &em410x_32;
    uint8_t data[5];
    assert(lf_protocol_find(rate == 16 ? 101 : 102) == p);
    assert(p->tag_type == (rate == 16 ? 101 : 102) && p->data_size == sizeof(data));
    memcpy(data, p->factory_data, sizeof(data));
    for (size_t i = 0; argc > 2 && i < sizeof(data); i++) {
        unsigned value;
        assert(sscanf(argv[2] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    const lf_modulation_t *mod = &p->mod;
    assert(mod->modulation == LF_MODULATION_ASK && mod->coding == LF_ASK_MANCHESTER);
    assert(mod->bit_cycles == rate && mod->frame_bits == 64 && mod->flags == 0);
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(p->encode(data, frame));

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(p, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == 64 * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = 64, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(mod, &w, frame));

    // Every start position in both polarities. Only the true one may pass, and never the ID 0.
    const uint8_t untouched[5] = {1, 2, 3, 4, 5};
    const uint8_t zeros[5] = {0};
    const bool valid = memcmp(data, zeros, sizeof(data)) != 0;
    uint8_t back[5];
    for (uint16_t shift = 0; shift < 64; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
            memcpy(back, untouched, sizeof(back));
            for (uint16_t i = 0; i < 64; i++) {
                lf_bit_set(turned, i, lf_bit_get(frame, (i + shift) % 64) != invert);
            }
            const bool aligned = shift == 0 && !invert && valid;
            assert(p->decode(turned, back) == aligned);
            assert(memcmp(back, aligned ? data : untouched, sizeof(back)) == 0);
        }
    }

    // One wrong bit anywhere
    memcpy(back, untouched, sizeof(back));
    for (uint16_t bit = 0; bit < 64; bit++) {
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        assert(!p->decode(frame, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(p, data, blocks);
    for (uint8_t i = 0; i < count; i++) {
        printf("%08X", (unsigned)blocks[i]);
    }

    return 0;
}
"""


def parse_card(rate, *argv):
    parser = argparse.ArgumentParser()
    MODULES[rate].add_card_args(parser)
    return MODULES[rate].card_from_args(parser.parse_args(argv))


def card_from_command(rate, *argv):
    card_data = parse_card(rate, *argv)
    assert card_data is not None
    return card_data


def run_codec(*args):
    # em410x.c has unused parameters
    cflags = ("-Wno-unused-parameter",)
    return compile_and_run(CODEC, sources=SOURCES, args=args, cflags=cflags)


class TestEm410xRates(unittest.TestCase):
    def test_codec_matches_proxmark(self):
        for rate, _, block_0 in RATES:
            for card, frame in VECTORS:
                with self.subTest(rate=rate, card=card):
                    data = card_from_command(rate, "--id", card)
                    self.assertEqual(run_codec(str(rate), data.hex()), block_0 + frame)

    def test_factory_card(self):
        # The same ID as in a new slot at RF/64
        card, frame = VECTORS[-1]
        self.assertEqual(card, "DEADBEEF88")
        for rate, _, block_0 in RATES:
            self.assertEqual(run_codec(str(rate)), block_0 + frame)

    def test_cli(self):
        for rate, tag_type, _ in RATES:
            module = MODULES[rate]
            self.assertEqual(module.tag_type, tag_type)
            self.assertEqual(module.name, f"em410x_{rate}")
            for card, _ in VECTORS:
                data = card_from_command(rate, "--id", card.lower())
                self.assertEqual(module.describe_card(data), [("ID", card)])
            self.assertIsNone(parse_card(rate))
            for card in ("0539", "00000005390", "000000053G"):
                with self.subTest(card=card), self.assertRaises(ArgsParserError):
                    parse_card(rate, "--id", card)


if __name__ == "__main__":
    unittest.main()
