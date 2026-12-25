#!/usr/bin/env python3
"""Host tests for the Securakey codec and its CLI module, with made-up cards."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import compile_and_run  # noqa: E402
from lf_protocols.securakey import PROTOCOL, from_frame, to_frame  # noqa: E402

SOURCES = (
    "protocols/thin/securakey.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# slot data, frame, and the fields that Proxmark3's `lf securakey demod --raw` prints for the frame.
# The checksum bytes of the long cards are arbitrary, because their formula isn't known.
LONG_CARDS = (
    ("5A0000F60A73A53C00", "7FCB400003D81473528F0000", "26 bit", 123, 1337),
    ("6000A4680A73123400", "7FCC000521A01473090D0000", "32 bit", 4660, 1337),
    ("5A0001FFFFFFFFFFFF", "7FCB40000BFDFEFF7FBFDFE0", "26 bit", 255, 65535),
    ("5A0000000001000000", "7FCB40000000000100000000", "26 bit", 0, 0),
)
# card number and frame. The frames are from Proxmark3's securakey_short_encode().
SHORT_CARDS = (
    (1337, "7FC0000000000A39"),
    (0, "7FC0000000000000"),
    (16777215, "7FC0000003FDFEFF"),
    (1193046, "7FC0000000486856"),
)

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

extern const protocol securakey;

// Prints the T5577 blocks for the slot data in argv[1], or for the factory data without an argument
int main(int argc, char **argv) {
    uint8_t data[9];
    assert(securakey.tag_type == 110 && securakey.data_size == sizeof(data));
    memcpy(data, securakey.factory_data, sizeof(data));
    for (size_t i = 0; argc > 1 && i < sizeof(data); i++) {
        unsigned value;
        assert(sscanf(argv[1] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    const bool is_short = data[0] == 0;
    const uint16_t bits = is_short ? 64 : 96;
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    lf_modulation_t mod = securakey.mod;
    assert(securakey.encode(data, frame));
    assert(securakey.describe(data, &mod));
    assert(mod.modulation == LF_MODULATION_ASK && mod.coding == LF_ASK_MANCHESTER);
    assert(mod.bit_cycles == 40 && mod.frame_bits == bits && mod.flags == 0);

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&securakey, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == bits * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = bits, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(&mod, &w, frame));

    // The card repeats, so a reader's 96 bits of a short card run into its next frame
    uint8_t air[LF_FRAME_MAX_BYTES];
    uint8_t back[9];
    const uint8_t untouched[9] = {1, 2, 3, 4, 5, 6, 7, 8, 9};
    for (uint16_t shift = 0; shift < bits; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            memset(air, 0, sizeof(air));
            memcpy(back, untouched, sizeof(back));
            for (uint16_t i = 0; i < 96; i++) {
                lf_bit_set(air, i, lf_bit_get(frame, (i + shift) % bits) != invert);
            }
            const bool aligned = shift == 0 && !invert;
            assert(securakey.decode(air, back) == aligned);
            assert(memcmp(back, aligned ? data : untouched, sizeof(back)) == 0);
        }
    }

    // One wrong bit in a fixed field, a marker, the length or a half of the Wiegand number
    for (uint16_t i = 0; i < 96; i++) {
        lf_bit_set(air, i, lf_bit_get(frame, i % bits));
    }
    int refused = 0;
    for (uint16_t bit = 0; bit < 96; bit++) {
        lf_bit_set(air, bit, !lf_bit_get(air, bit));
        memcpy(back, untouched, sizeof(back));
        if (!securakey.decode(air, back)) {
            refused++;
            assert(memcmp(back, untouched, sizeof(back)) == 0);
        }
        lf_bit_set(air, bit, !lf_bit_get(air, bit));
    }
    // A long card's unprotected bits: 24 of bytes 6 to 8, and the bits in front of the Wiegand number in bytes 1 to 5.
    // A short card's: the 24 card number bits and the 5 bits in front of them.
    const int unprotected = is_short ? 29 : 24 + 40 - (data[0] & 0x3F);
    assert(refused == 96 - unprotected);

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(&securakey, data, blocks);
    for (uint8_t i = 0; i < count; i++) {
        printf("%08X", (unsigned)blocks[i]);
    }
    return 0;
}
"""

REFUSED = r"""
#include <assert.h>
#include "protocols/protocols.h"

extern const protocol securakey;

int main(void) {
    const uint8_t bad[][9] = {
        {0x40 | 17},                  // Wiegand number too short
        {0x40 | 41},                  // too long
        {26},                         // the 0x40 bit is missing
        {0x80 | 26},                  // another flag
        {0, 1},                       // short, with a bit in the fixed part
        {0, 0, 0x20},
        {0, 0, 0, 0, 0, 1, 1},        // short, with a bit after the card number
        {0, 0, 0, 0, 0, 1, 0, 1},
        {0, 0, 0, 0, 0, 1, 0, 0, 1},
    };
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        assert(!lf_protocol_valid(&securakey, bad[i]));
    }
    const uint8_t edges[][9] = {{0x40 | 18}, {0x40 | 40}, {0, 0, 0x1F, 0xFF, 0xFF, 0xFF}};
    for (unsigned i = 0; i < sizeof(edges) / sizeof(edges[0]); i++) {
        assert(lf_protocol_valid(&securakey, edges[i]));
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


class TestSecurakey(unittest.TestCase):
    def test_long_card(self):
        for data, frame, *_ in LONG_CARDS:
            with self.subTest(frame=frame):
                out = compile_and_run(CODEC, sources=SOURCES, args=[data])
                self.assertEqual(out, "000C8060" + frame)

    def test_short_card(self):
        for card, frame in SHORT_CARDS:
            with self.subTest(card=card):
                data = card_from_command("--cn", str(card))
                out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
                self.assertEqual(out, "000C8040" + frame)

    def test_factory_card(self):
        out = compile_and_run(CODEC, sources=SOURCES)
        self.assertEqual(out, "000C8040" + SHORT_CARDS[0][1])

    def test_refused_data(self):
        compile_and_run(REFUSED, sources=SOURCES)

    def test_cli_fields(self):
        for data, frame, length, facility, card in LONG_CARDS:
            card_data = card_from_command("--raw", frame)
            self.assertEqual(card_data.hex().upper(), data)
            self.assertEqual(
                PROTOCOL.describe_card(card_data),
                [
                    ("Format", length),
                    ("FC", str(facility)),
                    ("Card", str(card)),
                    ("Raw", frame),
                ],
            )
        for card, frame in SHORT_CARDS:
            card_data = card_from_command("--raw", frame.lower())
            self.assertEqual(card_data, card_from_command("--cn", str(card)))
            self.assertEqual(
                PROTOCOL.describe_card(card_data),
                [("Format", "Securakey Short"), ("Card", str(card)), ("Raw", frame)],
            )

    def test_cli_refuses_a_wrong_frame(self):
        frame = bytes.fromhex(LONG_CARDS[0][1])
        # Every preamble, marker, flag and tail bit
        fixed = [*range(13), *range(19, 92, 9), 92, 93, 94, 95]
        for bit in fixed:
            wrong = int.from_bytes(frame, "big") ^ 1 << (95 - bit)
            with self.assertRaises(ValueError, msg=bit):
                from_frame(wrong.to_bytes(12, "big"))
        frame = bytes.fromhex(SHORT_CARDS[0][1])
        for bit in [*range(32), 37, 46, 55]:
            wrong = int.from_bytes(frame, "big") ^ 1 << (63 - bit)
            with self.assertRaises(ValueError, msg=bit):
                from_frame(wrong.to_bytes(8, "big"))

    def test_cli_arguments(self):
        self.assertEqual(PROTOCOL.tag_type, 110)
        self.assertIsNone(parse_card())
        for argv in (
            ("--cn", "16777216"),
            ("--cn", "-1"),
            ("--raw", "7FC0"),
            ("--raw", "7FCB400003D81473528F000G"),
            ("--raw", "00" * 12),
            ("--raw", SHORT_CARDS[0][1] + "7FC00000"),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                card_from_command(*argv)

    def test_cli_shows_bits_above_a_short_card_number(self):
        card_data = card_from_command("--raw", "7FC0000008000A39")
        self.assertEqual(
            PROTOCOL.describe_card(card_data),
            [
                ("Format", "Securakey Short"),
                ("Card", "1337"),
                ("Bits above card", "0x01"),
                ("Raw", "7FC0000008000A39"),
            ],
        )

    def test_cli_shows_invalid_slot_data_as_bytes(self):
        for data in (
            "",
            "510000000000000000",
            "690000000000000000",
            "000100000005390000",
            "000020000005390000",
            "000000000005390001",
        ):
            with self.subTest(data=data):
                self.assertEqual(
                    PROTOCOL.card_fields(bytes.fromhex(data)),
                    [("Not a valid Securakey card", data or "no data")],
                )

    def test_cli_other_lengths(self):
        # 37 bits: 19 facility bits. The bits in front of the Wiegand number don't belong to a field.
        number = 0b111 << 37 | 1 << 36 | 0x4ABCD << 17 | 1337 << 1
        card_data = bytes([0x40 | 37]) + number.to_bytes(5, "big") + bytes(3)
        self.assertEqual(
            PROTOCOL.describe_card(card_data)[:3],
            [("Format", "37 bit"), ("FC", str(0x4ABCD)), ("Card", "1337")],
        )
        for length in (17, 41, 63):
            frame = to_frame(bytes([0x40 | length]) + bytes(8))
            with self.subTest(length=length), self.assertRaises(ValueError):
                from_frame(frame)

    def test_frame_round_trip(self):
        for length in range(18, 41):
            card_data = bytes([0x40 | length, 1, 2, 3, 4, 5, 6, 7, 8])
            self.assertEqual(from_frame(to_frame(card_data)), card_data)


if __name__ == "__main__":
    unittest.main()
