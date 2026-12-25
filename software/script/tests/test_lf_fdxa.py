#!/usr/bin/env python3
"""Host tests for the FDX-A codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_protocols import fdxa  # noqa: E402

SOURCES = (
    "protocols/thin/fdxa.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

# FSK2, not FSK2a
BLOCK0 = "00105060"
# Frames from Proxmark3's getDestronBlocks() for made-up IDs
VECTORS = (
    ("1a2b3c4d5e", "aae2a9666665655a5a599956"),
    ("0000000000", "aae26aaa6aaa6aaa6aaa6aaa"),
    ("7f7f7f7f7f", "aae295559555955595559555"),
    ("0102040810", "aae2aaa9aaa6aa9aaa6aa9aa"),
)
INVALID_DATA = ("8000000000", "00000000ff")
# The first vector with one ID bit or one parity bit changed, which leaves valid Manchester pairs
INVALID_FRAMES = (
    "aae2a9656665655a5a599956",
    "aae2a9666665655a5a59995a",
    "aae269666665655a5a599956",
)

HEADER = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol fdxa;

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
    const uint16_t bits = fdxa.mod.frame_bits;
    assert(argc == 4 && strlen(argv[1]) == fdxa.data_size * 2 && strlen(argv[2]) == bits / 4);
    from_hex(argv[1], data);
    from_hex(argv[2], expected);

    assert(fdxa.encode(data, frame));
    assert(memcmp(frame, expected, sizeof(frame)) == 0);
    assert(fdxa.decode(frame, back));
    assert(memcmp(back, data, sizeof(back)) == 0);

    // The fixed and checked bits
    for (uint16_t i = 0; i < bits; i++) {
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
        memset(back, 0x5A, sizeof(back));
        assert(!fdxa.decode(frame, back));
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
            assert(lf_protocol_search(&fdxa, window, 2 * bits, back));
            assert(memcmp(back, data, fdxa.data_size) == 0);
        }
    }

    // The waveform, and its length: a bit ends at most half a subcarrier period from its boundary
    static nrf_pwm_values_wave_form_t entries[1408];
    lf_wave_t wave = {.v = entries, .cap = 1408, .ticks_per_cycle = 1};
    assert(lf_wave_render(&fdxa.mod, frame, &wave));
    assert(lf_host_wave_matches(&fdxa.mod, &wave, frame));
    int cycles = 0;
    for (uint16_t i = 0; i < wave.n; i++) {
        cycles += entries[i].counter_top;
    }
    assert(abs(cycles - bits * 50) <= 5);

    // The T5577 blocks
    uint32_t blocks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&fdxa, data, blocks) == 1 + bits / 32);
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
        assert(strlen(argv[i]) == fdxa.data_size * 2);
        from_hex(argv[i], data);
        assert(!fdxa.encode(data, frame));
    }
    for (i++; i < argc; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == fdxa.mod.frame_bits / 4u);
        from_hex(argv[i], frame);
        assert(!fdxa.decode(frame, data));
    }
    uint8_t factory[LF_FRAME_MAX_BYTES] = {0};
    from_hex(argv[1], factory);
    assert(memcmp(fdxa.factory_data, factory, fdxa.data_size) == 0);
    assert(fdxa.tag_type == TAG_TYPE_FDXA && TAG_TYPE_FDXA == 210);
    return 0;
}
"""
)


class TestFdxa(unittest.TestCase):
    def run_card(self, data, frame):
        compile_and_run(CARD, sources=SOURCES, args=(data.hex(), frame, BLOCK0))

    def test_cards(self):
        for card, frame in VECTORS:
            with self.subTest(card=card):
                self.run_card(fdxa.check(bytes.fromhex(card)), frame)

    def test_invalid_data(self):
        args = (VECTORS[0][0], *INVALID_DATA, "frames", *INVALID_FRAMES)
        compile_and_run(INVALID, sources=SOURCES, args=args)
        self.assertEqual(210, fdxa.PROTOCOL.tag_type)

    def test_client_refuses(self):
        for card in ("1a2b3c4d", "1a2b3c4d5e6f", "9a2b3c4d5e"):
            with self.assertRaises(ValueError):
                fdxa.check(bytes.fromhex(card))

    def card_from(self, *argv):
        parser = argparse.ArgumentParser()
        fdxa.PROTOCOL.add_card_args(parser)
        return fdxa.PROTOCOL.card_from_args(parser.parse_args(argv))

    def test_cli_options(self):
        self.assertIsNone(self.card_from())
        card = bytes.fromhex(VECTORS[0][0])
        self.assertEqual(card, self.card_from("--id", VECTORS[0][0]))
        for argv in (
            ("--id", "1a2b"),
            ("--id", "zz"),
            ("--id", INVALID_DATA[0]),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                self.card_from(*argv)
        with self.assertRaisesRegex(ArgsParserError, "--id must be exactly 10 hex"):
            self.card_from("--id", VECTORS[0][0] + "0")

    def test_cli_shows_card(self):
        card = bytes.fromhex(VECTORS[0][0])
        self.assertEqual([("ID", "1A2B3C4D5E")], fdxa.PROTOCOL.describe_card(card))

    def test_cli_refuses_to_show_invalid_data(self):
        for data in (*INVALID_DATA, "ff" * 5):
            with self.subTest(data=data), self.assertRaises(ValueError):
                fdxa.PROTOCOL.describe_card(bytes.fromhex(data))


if __name__ == "__main__":
    unittest.main()
