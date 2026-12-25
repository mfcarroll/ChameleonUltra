#!/usr/bin/env python3
"""Host tests for the ICT codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_protocols import ict  # noqa: E402

SOURCES = (
    "protocols/thin/ict.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

BLOCK0 = "001070E0"
# Made-up frames that Proxmark3's `lf ict demod --raw` names "ICT 24X" and "ICT GT 081"
FRAME_24X = "f69aa99a6a9996a559559a69655a6a9565a5a696a5a56a9600000000"
FRAME_GT081 = "f556599a56aa6a99999a966599a95a5669555aa00000000000000000"
INVALID_DATA = (
    "00" * 28,
    "f7" + FRAME_24X[2:],
    # A GT 081 start with a 24X length
    "f55659" + FRAME_24X[6:],
    # The first Manchester pair of the second byte is 11
    "f6d" + FRAME_24X[3:],
    FRAME_24X[:-1] + "1",
    FRAME_GT081[:-1] + "1",
)
INVALID_FRAMES = INVALID_DATA

HEADER = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol ict;

static void from_hex(const char *hex, uint8_t *out) {
    for (; *hex; hex += 2) {
        unsigned value;
        assert(sscanf(hex, "%2x", &value) == 1);
        *out++ = (uint8_t)value;
    }
}
"""

# Arguments: the slot data, Proxmark3's frame for it, and Proxmark3's block 0
CARD = (
    HEADER
    + r"""
int main(int argc, char **argv) {
    uint8_t data[LF_FRAME_MAX_BYTES] = {0};
    uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t back[LF_FRAME_MAX_BYTES] = {0};
    const uint16_t bits = ict.mod.frame_bits;
    assert(argc == 4 && strlen(argv[1]) == ict.data_size * 2 && strlen(argv[2]) == bits / 4);
    from_hex(argv[1], data);
    from_hex(argv[2], expected);

    assert(ict.encode(data, frame));
    assert(memcmp(frame, expected, sizeof(frame)) == 0);
    assert(ict.decode(frame, back));
    assert(memcmp(back, data, sizeof(back)) == 0);

    // The fixed and checked bits
    for (uint16_t i = 0; i < bits; i++) {
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
        memset(back, 0x5A, sizeof(back));
        assert(!ict.decode(frame, back));
        assert(back[0] == 0x5A);
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
    }

    // A repeating card that starts anywhere in the frame, in both polarities
    for (uint16_t shift = 0; shift < bits; shift++) {
        for (int inverted = 0; inverted < 2; inverted++) {
            uint8_t window[LF_FRAME_MAX_BYTES * 2] = {0};
            for (uint16_t i = 0; i < 2 * bits; i++) {
                lf_bit_set(window, i, lf_bit_get(expected, (i + shift) % bits) != inverted);
            }
            memset(back, 0, sizeof(back));
            assert(lf_protocol_search(&ict, window, 2 * bits, back));
            assert(memcmp(back, data, ict.data_size) == 0);
        }
    }

    // The waveform, and its length: a bit ends at most half a subcarrier period from its boundary
    static nrf_pwm_values_wave_form_t entries[1408];
    lf_wave_t wave = {.v = entries, .cap = 1408, .ticks_per_cycle = 1};
    assert(lf_wave_render(&ict.mod, frame, &wave));
    assert(lf_host_wave_matches(&ict.mod, &wave, frame));
    int cycles = 0;
    for (uint16_t i = 0; i < wave.n; i++) {
        cycles += entries[i].counter_top;
    }
    assert(abs(cycles - bits * 50) <= 5);

    // The T5577 blocks
    uint32_t blocks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&ict, data, blocks) == 1 + bits / 32);
    assert(blocks[0] == strtoul(argv[3], NULL, 16));
    for (uint16_t i = 0; i < bits / 32; i++) {
        assert(blocks[1 + i] == lf_bits_get(expected, i * 32, 32));
    }
    return 0;
}
"""
)

# Arguments: the factory data, slot data that isn't valid, "frames", and frames that aren't valid
INVALID = (
    HEADER
    + r"""
int main(int argc, char **argv) {
    int i = 2;
    for (; strcmp(argv[i], "frames") != 0; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == ict.data_size * 2);
        from_hex(argv[i], data);
        assert(!ict.encode(data, frame));
    }
    for (i++; i < argc; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == ict.mod.frame_bits / 4u);
        from_hex(argv[i], frame);
        assert(!ict.decode(frame, data));
    }
    uint8_t factory[LF_FRAME_MAX_BYTES] = {0};
    from_hex(argv[1], factory);
    assert(memcmp(ict.factory_data, factory, ict.data_size) == 0);
    assert(ict.tag_type == TAG_TYPE_ICT && TAG_TYPE_ICT == 208);
    return 0;
}
"""
)


class TestIct(unittest.TestCase):
    def run_card(self, data, frame):
        compile_and_run(CARD, sources=SOURCES, args=(data.hex(), frame, BLOCK0))

    def test_cards(self):
        for frame in (FRAME_24X, FRAME_GT081):
            with self.subTest(frame=frame):
                self.run_card(bytes.fromhex(frame), frame)

    def test_invalid_data(self):
        args = (FRAME_24X, *INVALID_DATA, "frames", *INVALID_FRAMES)
        compile_and_run(INVALID, sources=SOURCES, args=args)
        self.assertEqual(208, ict.PROTOCOL.tag_type)

    def test_client_fields(self):
        # The numbers are what Proxmark3 prints as "Decoded"
        card = ict.unpack(bytes.fromhex(FRAME_24X))
        self.assertEqual(
            ("24X", 94, "1beb7a9c20b643784cd9cc79"),
            (card.form, card.bit_count, card.digits),
        )
        card = ict.unpack(bytes.fromhex(FRAME_GT081))
        self.assertEqual(
            ("GT 081", 78, "012b1f7aab94ae31603c"),
            (card.form, card.bit_count, card.digits),
        )

    def test_client_refuses(self):
        for frame in (*INVALID_DATA, FRAME_24X[:-2]):
            with self.assertRaises(ValueError):
                ict.unpack(bytes.fromhex(frame))

    def card_from(self, *argv):
        parser = argparse.ArgumentParser()
        ict.PROTOCOL.add_card_args(parser)
        return ict.PROTOCOL.card_from_args(parser.parse_args(argv))

    def test_cli_options(self):
        self.assertIsNone(self.card_from())
        card = bytes.fromhex(FRAME_24X)
        self.assertEqual(card, self.card_from("--raw", FRAME_24X))
        for argv in (
            ("--raw", "f6"),
            ("--raw", "zz"),
            ("--raw", INVALID_DATA[1]),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                self.card_from(*argv)
        with self.assertRaisesRegex(ArgsParserError, "--raw must be exactly 56 hex"):
            self.card_from("--raw", FRAME_24X + "0")

    def test_cli_shows_card(self):
        fields = dict(ict.PROTOCOL.describe_card(bytes.fromhex(FRAME_GT081)))
        self.assertEqual("ICT GT 081", fields["Type"])
        self.assertEqual("012b1f7aab94ae31603c (78 bits)", fields["Decoded"])
        self.assertEqual(FRAME_GT081.upper(), fields["Raw"])


if __name__ == "__main__":
    unittest.main()
