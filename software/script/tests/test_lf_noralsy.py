#!/usr/bin/env python3
"""Host tests for the Noralsy codec and its CLI module, with made-up cards."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_host import compile_and_run  # noqa: E402
from lf_protocols.noralsy import PROTOCOL  # noqa: E402

SOURCES = (
    "protocols/thin/noralsy.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# Made-up cards. The frames are from Proxmark3's getnoralsyBits() in cmdlfnoralsy.c.
VECTORS = (
    (1337, 2024, "BB0214FF0002401337070000"),
    (0, 2000, "BB0214FF0000000000070000"),
    (9999999, 1999, "BB0214FF9999909999970000"),
    (1234567, 1961, "BB0214FF1236104567770000"),
    (7654321, 2060, "BB0214FF7656004321670000"),
)
BLOCK_0 = "00088068"

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"
#include "utils/lf_wave.h"

extern const protocol noralsy;

// Prints the T5577 blocks for the slot data in argv[1], or for the factory data without an argument
int main(int argc, char **argv) {
    uint8_t data[9];
    assert(noralsy.tag_type == 175 && noralsy.data_size == sizeof(data));
    memcpy(data, noralsy.factory_data, sizeof(data));
    for (size_t i = 0; argc > 1 && i < sizeof(data); i++) {
        unsigned value;
        assert(sscanf(argv[1] + 2 * i, "%2x", &value) == 1);
        data[i] = (uint8_t)value;
    }

    const lf_modulation_t *mod = &noralsy.mod;
    assert(mod->modulation == LF_MODULATION_ASK && mod->coding == LF_ASK_MANCHESTER);
    assert(mod->bit_cycles == 32 && mod->frame_bits == 96 && mod->flags == LF_MODF_TERMINATOR);
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(noralsy.encode(data, frame));

    uint8_t ticks = 0;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(&noralsy, data, &ticks);
    assert(seq != NULL && ticks == 1 && seq->length == (96 + 4) * 4 && seq->repeats == 0);
    const lf_wave_t w = {.v = seq->values.p_wave_form, .n = 100, .ticks_per_cycle = 1};
    assert(lf_host_wave_matches(mod, &w, frame));

    // Every start position in both polarities. Only the true one may pass.
    const uint8_t untouched[9] = {1, 2, 3, 4, 5, 6, 7, 8, 9};
    uint8_t back[9];
    for (uint16_t shift = 0; shift < 96; shift++) {
        for (int invert = 0; invert < 2; invert++) {
            uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
            memcpy(back, untouched, sizeof(back));
            for (uint16_t i = 0; i < 96; i++) {
                lf_bit_set(turned, i, lf_bit_get(frame, (i + shift) % 96) != invert);
            }
            const bool aligned = shift == 0 && !invert;
            assert(noralsy.decode(turned, back) == aligned);
            assert(memcmp(back, aligned ? data : untouched, sizeof(back)) == 0);
        }
    }

    // One wrong bit anywhere
    memcpy(back, untouched, sizeof(back));
    for (uint16_t bit = 0; bit < 96; bit++) {
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        assert(!noralsy.decode(frame, back));
        assert(memcmp(back, untouched, sizeof(back)) == 0);
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }

    uint32_t blocks[8];
    const uint8_t count = lf_protocol_t55xx_blocks(&noralsy, data, blocks);
    for (uint8_t i = 0; i < count; i++) {
        printf("%08X", (unsigned)blocks[i]);
    }

    // Two wrong bits that cancel out in the second checksum. Only the first one sees them.
    lf_bit_set(frame, 31, !lf_bit_get(frame, 31));
    lf_bit_set(frame, 67, !lf_bit_get(frame, 67));
    assert(!noralsy.decode(frame, back));
    assert(memcmp(back, untouched, sizeof(back)) == 0);

    // The slot refuses data with another preamble
    data[0] ^= 1;
    assert(!lf_protocol_valid(&noralsy, data));
    data[0] ^= 1;
    data[1] ^= 0x10;
    assert(!lf_protocol_valid(&noralsy, data));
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


class TestNoralsy(unittest.TestCase):
    def test_codec_matches_proxmark(self):
        for card, year, frame in VECTORS:
            with self.subTest(card=card, year=year):
                data = card_from_command("--cn", str(card), "--year", str(year))
                out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
                self.assertEqual(out, BLOCK_0 + frame)

    def test_other_header(self):
        # The other header that Proxmark3 knows, a header nobody has seen, and a digit in the field that is usually zero
        for frame in (
            "BB0314FF0002401337060000",
            "BB0214FF0002451337570000",
            "BB0F123400024013370B0000",
        ):
            data = card_from_command("--raw", frame)
            out = compile_and_run(CODEC, sources=SOURCES, args=[data.hex()])
            self.assertEqual(out, BLOCK_0 + frame)

    def test_factory_card(self):
        out = compile_and_run(CODEC, sources=SOURCES)
        self.assertEqual(out, BLOCK_0 + VECTORS[0][2])

    def test_cli_fields(self):
        for card, year, frame in VECTORS:
            card_data = card_from_command("--raw", frame.lower())
            self.assertEqual(
                card_data, card_from_command("--cn", str(card), "--year", str(year))
            )
            self.assertEqual(
                PROTOCOL.describe_card(card_data),
                [("Card", str(card)), ("Year", str(year)), ("Raw", frame)],
            )
        self.assertEqual(
            card_from_command("--cn", "0"),
            card_from_command("--cn", "0", "--year", "2000"),
        )

    def test_cli_shows_invalid_slot_data_as_bytes(self):
        for data in ("", "00" * 9, "BA0214FF0002401337", "BB1214FF0002401337"):
            with self.subTest(data=data):
                self.assertEqual(
                    PROTOCOL.card_fields(bytes.fromhex(data)),
                    [("Not a valid Noralsy card", data or "no data")],
                )

    def test_cli_refuses(self):
        self.assertEqual(PROTOCOL.tag_type, 175)
        self.assertIsNone(parse_card())
        for argv in (
            "--cn 10000000",
            "--cn -1",
            "--cn 1 --year 1960",
            "--cn 1 --year 2061",
            "--year 2000",
            "--raw BB0214FF",
            "--raw BB1214FF0002401337060000",  # right checksums, wrong preamble
            "--raw BB0214FF0002401337070001",
            f"--cn 1 --raw {VECTORS[0][2]}",
            f"--year 2000 --raw {VECTORS[0][2]}",
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                card_from_command(*argv.split())
        frame = int(VECTORS[0][2], 16)
        for bit in range(96):
            with self.subTest(bit=bit), self.assertRaises(ArgsParserError):
                card_from_command("--raw", f"{frame ^ 1 << bit:024X}")


if __name__ == "__main__":
    unittest.main()
