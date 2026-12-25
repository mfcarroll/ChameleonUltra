#!/usr/bin/env python3
"""Host tests for the AWID codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_protocols import awid  # noqa: E402

SOURCES = (
    "protocols/thin/awid.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

BLOCK0 = "00107060"
# Frames from Proxmark3's getAWIDBits() for made-up cards: format, facility code, card number, frame
VECTORS = (
    (26, 123, 1337, "011d87dd148e281111111111"),
    (34, 123, 1337, "012187dd1111b2d711111111"),
    (40, 5, 1337, "012411b1111111b2d7111111"),
    (50, 2001, 13371337, "0128b12eb1811d7117e22111"),
    (26, 0, 0, "011d81111111181111111111"),
    (50, 65535, 4294967295, "01288eeeeeeeeeeeeeeee811"),
)
# Made-up cards of the shortest and the longest format, and a 36-bit one: slot data and frame
OTHER_CARDS = (
    ("1a0000000000000000", "011d81111111111111111111"),
    ("3a80000000a9696940", "012db11111111114b2744d8b"),
    ("249e5a5a5a50000000", "012222e2744d8bb241111111"),
)
INVALID_DATA = (
    "19" + "00" * 8,  # 25 bits is too short
    "3b" + "00" * 8,  # 59 bits don't fit
    "1a3d829cc000000001",  # a padding bit is set
    "1a3d829cc000000020",
)
INVALID_FRAMES = (
    "011d41111111b11111111111",  # 25 bits
    "012dd1111111111111111111",  # 59 bits
)

HEADER = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol awid;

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
    const uint16_t bits = awid.mod.frame_bits;
    assert(argc == 4 && strlen(argv[1]) == awid.data_size * 2 && strlen(argv[2]) == bits / 4);
    from_hex(argv[1], data);
    from_hex(argv[2], expected);

    assert(awid.encode(data, frame));
    assert(memcmp(frame, expected, sizeof(frame)) == 0);
    assert(awid.decode(frame, back));
    assert(memcmp(back, data, sizeof(back)) == 0);

    // The fixed and checked bits
    for (uint16_t i = 0; i < bits; i++) {
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
        memset(back, 0x5A, sizeof(back));
        assert(!awid.decode(frame, back));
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
            assert(lf_protocol_search(&awid, window, 2 * bits, back));
            assert(memcmp(back, data, awid.data_size) == 0);
        }
    }

    // The waveform, and its length: a bit ends at most half a subcarrier period from its boundary
    static nrf_pwm_values_wave_form_t entries[1408];
    lf_wave_t wave = {.v = entries, .cap = 1408, .ticks_per_cycle = 1};
    assert(lf_wave_render(&awid.mod, frame, &wave));
    assert(lf_host_wave_matches(&awid.mod, &wave, frame));
    int cycles = 0;
    for (uint16_t i = 0; i < wave.n; i++) {
        cycles += entries[i].counter_top;
    }
    assert(abs(cycles - bits * 50) <= 5);

    // The T5577 blocks
    uint32_t blocks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&awid, data, blocks) == 1 + bits / 32);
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
        assert(strlen(argv[i]) == awid.data_size * 2);
        from_hex(argv[i], data);
        assert(!awid.encode(data, frame));
    }
    for (i++; i < argc; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == awid.mod.frame_bits / 4u);
        from_hex(argv[i], frame);
        assert(!awid.decode(frame, data));
    }
    uint8_t factory[LF_FRAME_MAX_BYTES] = {0};
    from_hex(argv[1], factory);
    assert(memcmp(awid.factory_data, factory, awid.data_size) == 0);
    assert(awid.tag_type == TAG_TYPE_AWID && TAG_TYPE_AWID == 205);
    return 0;
}
"""
)

# Arguments: a WatchNET frame. Inverted, it has AWID's preamble and AWID's parity.
OTHER = (
    HEADER
    + r"""
int main(int argc, char **argv) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t window[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[LF_FRAME_MAX_BYTES];
    assert(argc == 2);
    from_hex(argv[1], frame);
    for (uint16_t i = 0; i < 192; i++) {
        lf_bit_set(window, i, lf_bit_get(frame, i % 96));
    }
    assert(!lf_protocol_search(&awid, window, 192, data));
    return 0;
}
"""
)


class TestAwid(unittest.TestCase):
    def run_card(self, data, frame):
        compile_and_run(CARD, sources=SOURCES, args=(data.hex(), frame, BLOCK0))

    def test_cards(self):
        for length, facility, card, frame in VECTORS:
            with self.subTest(length=length, facility=facility, card=card):
                self.run_card(awid.pack(length, facility, card), frame)

    def test_other_formats(self):
        for data, frame in OTHER_CARDS:
            with self.subTest(frame=frame):
                self.run_card(bytes.fromhex(data), frame)
                self.assertEqual(data, awid.from_frame(bytes.fromhex(frame)).hex())

    def test_invalid_data(self):
        args = (
            awid.pack(26, 123, 1337).hex(),
            *INVALID_DATA,
            "frames",
            *INVALID_FRAMES,
        )
        compile_and_run(INVALID, sources=SOURCES, args=args)
        self.assertEqual(205, awid.PROTOCOL.tag_type)

    def test_watchnet_is_refused(self):
        compile_and_run(OTHER, sources=SOURCES, args=("1fe2be111128811111118d88",))

    def test_client_fields(self):
        for length, facility, card, frame in VECTORS:
            data = awid.from_frame(bytes.fromhex(frame))
            self.assertEqual(frame, awid.to_frame(data).hex())
            self.assertEqual(data, awid.pack(length, facility, card))
            fields = awid.unpack(data)
            self.assertEqual((length, facility, card), fields[:1] + fields[2:4])
            self.assertTrue(fields.parity_ok)

    def test_client_proxmark_examples(self):
        # Raw frames from Proxmark3's pm3_tests.sh
        card = awid.unpack(awid.from_frame(bytes.fromhex("0128817e41111111711e2811")))
        self.assertEqual((50, 4000, 12345), (card.length, card.facility, card.card))
        card = awid.unpack(awid.from_frame(bytes.fromhex("012274811ebdd47781111111")))
        self.assertEqual((37, 2561, 244518), (card.length, card.facility, card.card))
        self.assertIsNone(card.parity_ok)
        card = awid.unpack(bytes.fromhex(OTHER_CARDS[2][0]))
        self.assertEqual((36, 1204, 185042), (card.length, card.facility, card.card))
        card = awid.unpack(bytes.fromhex("254000000000000000"))
        self.assertEqual((37, 4096, 0), (card.length, card.facility, card.card))

    def test_client_refuses(self):
        for args in ((36, 1, 1), (37, 1, 1), (26, 256, 1), (26, 1, 65536), (26, -1, 1)):
            with self.assertRaises(ValueError):
                awid.pack(*args)
        for frame in ("011d87dd148e28111111111", "001d87dd148e281111111111"):
            with self.assertRaises(ValueError):
                awid.from_frame(bytes.fromhex(frame.zfill(24)))
        with self.assertRaises(ValueError):
            awid.from_frame(bytes.fromhex("011d87dd148e281111111110"))
        with self.assertRaises(ValueError):
            awid.from_frame(bytes.fromhex("011d87dd148e28111111111111"))
        for data in (*INVALID_DATA, "1a3d829cc0000000"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                awid.unpack(bytes.fromhex(data))

    def card_from(self, *argv):
        parser = argparse.ArgumentParser()
        awid.PROTOCOL.add_card_args(parser)
        return awid.PROTOCOL.card_from_args(parser.parse_args(argv))

    def test_cli_options(self):
        self.assertIsNone(self.card_from())
        card = awid.pack(26, 123, 1337)
        self.assertEqual(card, self.card_from("--fc", "123", "--cn", "1337"))
        self.assertEqual(card, self.card_from("--raw", VECTORS[0][3]))
        self.assertEqual(
            awid.pack(50, 2001, 1),
            self.card_from("--fmt", "50", "--fc", "2001", "--cn", "1"),
        )
        for argv in (
            ("--fc", "123"),
            ("--fmt", "26"),
            ("--fc", "256", "--cn", "1"),
            ("--raw", "zz"),
            ("--raw", "00" * 12),
            ("--raw", VECTORS[0][3], "--fc", "123"),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                self.card_from(*argv)

    def test_cli_shows_card(self):
        fields = dict(awid.PROTOCOL.describe_card(awid.pack(26, 123, 1337)))
        self.assertEqual(("123", "1337"), (fields["FC"], fields["Card"]))
        self.assertEqual("ok", fields["Parity"])
        self.assertEqual(VECTORS[0][3].upper(), fields["Raw"])
        fields = awid.PROTOCOL.describe_card(bytes.fromhex("1abd829cc000000000"))
        self.assertEqual("wrong", dict(fields)["Parity"])


if __name__ == "__main__":
    unittest.main()
