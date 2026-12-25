#!/usr/bin/env python3
"""Host tests for the Gallagher codec and its client fields."""

import argparse
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import compile_and_run  # noqa: E402
from lf_protocols import gallagher  # noqa: E402

SOURCES = (
    "protocols/thin/gallagher.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# Made-up cards. The frames are blocks 1 to 3 from Proxmark3's createBlocks() in cmdlfgallagher.c.
# region, facility, card, issue level, frame
VECTORS = (
    (0, 9876, 1234, 1, "7FEAA34BA4CB5A34068C922B"),
    (0, 0, 0, 0, "7FEAA351A8D46A351A8D469D"),
    (15, 65535, 16777215, 15, "7FEA90C8643C62E82A8D2190"),
    (1, 123, 1337, 0, "7FEAA33660D09A351A8C0DAF"),
    (7, 4660, 1193046, 9, "7FEA617562B3E5CD868C6602"),
    (10, 32768, 8388608, 8, "7FEA4551A8C45A340A8D0274"),
)

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

extern const protocol gallagher;

// Prints the T5577 blocks for the slot data in argv[1], or for the factory data without an argument
int main(int argc, char **argv) {
    uint8_t data[8];
    uint8_t back[8];
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};

    assert(gallagher.tag_type == 120);
    assert(gallagher.data_size == sizeof(data));
    assert(gallagher.mod.modulation == LF_MODULATION_ASK && gallagher.mod.coding == LF_ASK_MANCHESTER);
    assert(gallagher.mod.bit_cycles == 32 && gallagher.mod.frame_bits == 96 && gallagher.mod.flags == 0);
    memcpy(data, gallagher.factory_data, sizeof(data));
    for (int i = 0; argc > 1 && i < 8; i++) {
        unsigned value;
        assert(sscanf(argv[1] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    assert(gallagher.encode(data, frame));
    assert(gallagher.decode(frame, back));
    assert(memcmp(back, data, sizeof(data)) == 0);

    // Every bit is the preamble, a data byte, a marker or the CRC, so one wrong bit is always an error
    const uint8_t untouched[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    memcpy(back, untouched, sizeof(back));
    for (uint16_t bit = 0; bit < gallagher.mod.frame_bits; bit++) {
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        assert(!gallagher.decode(frame, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }

    // lf_protocol_search() tries every start position and both polarities. Only the true one may pass.
    const uint16_t bits = gallagher.mod.frame_bits;
    for (uint16_t shift = 0; shift < bits; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
            for (uint16_t i = 0; i < bits; i++) {
                lf_bit_set(turned, i, lf_bit_get(frame, (i + shift) % bits) != invert);
            }
            assert(gallagher.decode(turned, back) == (shift == 0 && !invert));
            if (shift || invert) {
                assert(memcmp(back, untouched, sizeof(back)) == 0);
            }
            memcpy(back, untouched, sizeof(back));
        }
    }

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&gallagher, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == 96 * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = 96, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(&gallagher.mod, &w, frame));

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(&gallagher, data, blocks);
    for (uint8_t i = 0; i < count; i++) {
        printf("%08X", (unsigned)blocks[i]);
    }
    return 0;
}
"""


def parse_card(*argv):
    parser = argparse.ArgumentParser()
    gallagher.PROTOCOL.add_card_args(parser)
    return gallagher.PROTOCOL.card_from_args(parser.parse_args(argv))


def card_from_command(*argv):
    card_data = parse_card(*argv)
    assert card_data is not None
    return card_data


class TestGallagher(unittest.TestCase):
    def test_codec_matches_proxmark(self):
        for region, facility, card, issue, frame in VECTORS:
            with self.subTest(facility=facility, card=card):
                data = gallagher.pack(region, facility, card, issue)
                out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
                self.assertEqual(out, "00088060" + frame)

    def test_factory_card(self):
        out = compile_and_run(CODEC, sources=SOURCES)
        self.assertEqual(out, "00088060" + VECTORS[3][4])

    def test_client_fields(self):
        for region, facility, card, issue, _ in VECTORS:
            data = gallagher.pack(region, facility, card, issue)
            self.assertEqual(
                gallagher.unpack(data),
                {"region": region, "facility": facility, "card": card, "issue": issue},
            )

    def test_commands(self):
        for region, facility, card, issue, frame in VECTORS:
            fields = f"--rc {region} --fc {facility} --cn {card} --il {issue}".split()
            card_data = card_from_command(*fields)
            self.assertEqual(card_data, card_from_command("--raw", frame.lower()))
            self.assertEqual(
                gallagher.PROTOCOL.describe_card(card_data)[-1], ("Raw", frame)
            )
        self.assertEqual(
            gallagher.PROTOCOL.describe_card(gallagher.pack(1, 123, 1337, 5))[:4],
            [
                ("Region", "1"),
                ("FC", "123 (B123)"),
                ("Card", "1337"),
                ("Issue level", "5"),
            ],
        )

    def test_commands_refuse(self):
        self.assertEqual(gallagher.PROTOCOL.tag_type, 120)
        self.assertEqual(gallagher.PROTOCOL.name, "gallagher")
        self.assertIsNone(parse_card())
        for argv in (
            "--rc 0 --fc 1 --cn 1",
            "--rc 0 --fc 1 --il 1",
            "--rc 16 --fc 1 --cn 1 --il 1",
            f"--rc 0 --raw {VECTORS[0][4]}",
            "--raw 7FEA",
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                card_from_command(*argv.split())
        frame = int(VECTORS[0][4], 16)
        for bit in range(96):
            with self.subTest(bit=bit), self.assertRaises(ArgsParserError):
                card_from_command("--raw", f"{frame ^ 1 << bit:024X}")

    def test_client_table(self):
        # The hash of the table in Proxmark3's gallaghercore.c
        self.assertEqual(
            hashlib.sha256(gallagher.SCRAMBLE).hexdigest(),
            "73485d2b1f60cde110c5cb81ab029a6c00057c4d29d816a4e86c8f9520d969a6",
        )

    def test_client_ignores_spare_bits(self):
        plain = bytes((0, 0, 0, 0x01, 0xE0, 0xF0, 0xFF, 0))
        self.assertEqual(
            gallagher.unpack(plain.translate(gallagher.SCRAMBLE)),
            {"region": 0, "facility": 0, "card": 0, "issue": 0},
        )

    def test_client_refuses_values_out_of_range(self):
        for fields in (
            (16, 0, 0, 0),
            (0, 65536, 0, 0),
            (0, 0, 1 << 24, 0),
            (0, 0, 0, 16),
            (-1, 0, 0, 0),
        ):
            with self.assertRaises(ValueError):
                gallagher.pack(*fields)
        with self.assertRaises(ValueError):
            gallagher.unpack(bytes(7))


if __name__ == "__main__":
    unittest.main()
