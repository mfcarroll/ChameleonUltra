#!/usr/bin/env python3
"""Host tests for the Keri NXT codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_protocols import keri_nxt  # noqa: E402

SOURCES = (
    "protocols/thin/keri_nxt.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

BLOCK0 = "00107080"
# Made-up frames that Proxmark3's `lf keri demod --raw` accepts
VECTORS = (
    "0001010101010101123456789abcdef0",
    "00010101000000000000000000000001",
    "00010101ffffffffffffffffffffffff",
    # The Pyramid frame below with one bit of its checksum changed
    "00010101010101010101016eb35e5da5",
)
# The second one is Proxmark3's example of a Pyramid frame that isn't Keri NXT
INVALID_DATA = ("00" * 12, "010101010101016eb35e5da4")
INVALID_FRAMES = tuple("00010101" + data for data in INVALID_DATA)

HEADER = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol keri_nxt;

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
    const uint16_t bits = keri_nxt.mod.frame_bits;
    assert(argc == 4 && strlen(argv[1]) == keri_nxt.data_size * 2 && strlen(argv[2]) == bits / 4);
    from_hex(argv[1], data);
    from_hex(argv[2], expected);

    assert(keri_nxt.encode(data, frame));
    assert(memcmp(frame, expected, sizeof(frame)) == 0);
    assert(keri_nxt.decode(frame, back));
    assert(memcmp(back, data, sizeof(back)) == 0);

    // The fixed and checked bits
    for (uint16_t i = 0; i < 32; i++) {
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
        memset(back, 0x5A, sizeof(back));
        assert(!keri_nxt.decode(frame, back));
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
            assert(lf_protocol_search(&keri_nxt, window, 2 * bits, back));
            assert(memcmp(back, data, keri_nxt.data_size) == 0);
        }
    }

    // The waveform, and its length: a bit ends at most half a subcarrier period from its boundary
    static nrf_pwm_values_wave_form_t entries[1408];
    lf_wave_t wave = {.v = entries, .cap = 1408, .ticks_per_cycle = 1};
    assert(lf_wave_render(&keri_nxt.mod, frame, &wave));
    assert(lf_host_wave_matches(&keri_nxt.mod, &wave, frame));
    int cycles = 0;
    for (uint16_t i = 0; i < wave.n; i++) {
        cycles += entries[i].counter_top;
    }
    assert(abs(cycles - bits * 50) <= 5);

    // The T5577 blocks
    uint32_t blocks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&keri_nxt, data, blocks) == 1 + bits / 32);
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
        assert(strlen(argv[i]) == keri_nxt.data_size * 2);
        from_hex(argv[i], data);
        assert(!keri_nxt.encode(data, frame));
    }
    for (i++; i < argc; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == keri_nxt.mod.frame_bits / 4u);
        from_hex(argv[i], frame);
        assert(!keri_nxt.decode(frame, data));
    }
    uint8_t factory[LF_FRAME_MAX_BYTES] = {0};
    from_hex(argv[1], factory);
    assert(memcmp(keri_nxt.factory_data, factory, keri_nxt.data_size) == 0);
    assert(keri_nxt.tag_type == TAG_TYPE_KERI_NXT && TAG_TYPE_KERI_NXT == 209);
    return 0;
}
"""
)


class TestKeriNxt(unittest.TestCase):
    def run_card(self, data, frame):
        compile_and_run(CARD, sources=SOURCES, args=(data.hex(), frame, BLOCK0))

    def test_cards(self):
        for frame in VECTORS:
            with self.subTest(frame=frame):
                data = keri_nxt.from_frame(bytes.fromhex(frame))
                self.run_card(data, frame)
                self.assertEqual(frame, keri_nxt.to_frame(data).hex())

    def test_invalid_data(self):
        args = (VECTORS[0][8:], *INVALID_DATA, "frames", *INVALID_FRAMES)
        compile_and_run(INVALID, sources=SOURCES, args=args)
        self.assertEqual(209, keri_nxt.PROTOCOL.tag_type)

    def test_client_refuses(self):
        for frame in ("00" * 16, "0001010101", *INVALID_FRAMES):
            with self.assertRaises(ValueError):
                keri_nxt.from_frame(bytes.fromhex(frame))
        with self.assertRaises(ValueError):
            keri_nxt.to_frame(bytes(11))

    def card_from(self, *argv):
        parser = argparse.ArgumentParser()
        keri_nxt.PROTOCOL.add_card_args(parser)
        return keri_nxt.PROTOCOL.card_from_args(parser.parse_args(argv))

    def test_cli_options(self):
        self.assertIsNone(self.card_from())
        card = bytes.fromhex(VECTORS[0])[4:]
        self.assertEqual(card, self.card_from("--raw", VECTORS[0]))
        for argv in (
            ("--raw", "0001"),
            ("--raw", "zz"),
            ("--raw", "11" * 16),
            ("--raw", INVALID_FRAMES[1]),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                self.card_from(*argv)
        with self.assertRaisesRegex(ArgsParserError, "--raw must be exactly 32 hex"):
            self.card_from("--raw", VECTORS[0] + "0")

    def test_cli_shows_card(self):
        card = bytes.fromhex(VECTORS[0])[4:]
        self.assertEqual(
            [("Raw", VECTORS[0].upper())], keri_nxt.PROTOCOL.describe_card(card)
        )

    def test_cli_refuses_to_show_invalid_data(self):
        for data in INVALID_DATA:
            with self.subTest(data=data), self.assertRaises(ValueError):
                keri_nxt.PROTOCOL.describe_card(bytes.fromhex(data))


if __name__ == "__main__":
    unittest.main()
