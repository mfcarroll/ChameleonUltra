#!/usr/bin/env python3
"""Host tests for the WatchNET codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

from lf_host import compile_and_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError  # noqa: E402
from lf_protocols import watchnet  # noqa: E402

SOURCES = (
    "protocols/thin/watchnet.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)

BLOCK0 = "00107060"
# Frames from Proxmark3's getWatchnetBits() for made-up cards: facility code, card number, frame
VECTORS = (
    (100, 1234, "1fe2be111128811111118d88"),
    (0, 0, "1fe2bd111111111111111112"),
    (2097151, 4294967295, "1fe2beeeeeeeeeeeeeeeeeed"),
    (1337, 305419896, "1fe2be11148e21887424d7d2"),
)
INVALID_DATA = (
    "1900000000000000",  # 25 bits is too short
    "3800000000000000",  # 56 bits don't fit
    "3780019000001349",  # the padding bit is set
)
INVALID_FRAMES = (
    "1fe1d41111111b1111111111",  # 25 bits
    "1fe2d1111111111111111111",  # 56 bits
)

HEADER = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol watchnet;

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
    const uint16_t bits = watchnet.mod.frame_bits;
    assert(argc == 4 && strlen(argv[1]) == watchnet.data_size * 2 && strlen(argv[2]) == bits / 4);
    from_hex(argv[1], data);
    from_hex(argv[2], expected);

    assert(watchnet.encode(data, frame));
    assert(memcmp(frame, expected, sizeof(frame)) == 0);
    assert(watchnet.decode(frame, back));
    assert(memcmp(back, data, sizeof(back)) == 0);

    // The fixed and checked bits
    for (uint16_t i = 0; i < bits; i++) {
        lf_bit_set(frame, i, !lf_bit_get(frame, i));
        memset(back, 0x5A, sizeof(back));
        assert(!watchnet.decode(frame, back));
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
            assert(lf_protocol_search(&watchnet, window, 2 * bits, back));
            assert(memcmp(back, data, watchnet.data_size) == 0);
        }
    }

    // The waveform, and its length: a bit ends at most half a subcarrier period from its boundary
    static nrf_pwm_values_wave_form_t entries[1408];
    lf_wave_t wave = {.v = entries, .cap = 1408, .ticks_per_cycle = 1};
    assert(lf_wave_render(&watchnet.mod, frame, &wave));
    assert(lf_host_wave_matches(&watchnet.mod, &wave, frame));
    int cycles = 0;
    for (uint16_t i = 0; i < wave.n; i++) {
        cycles += entries[i].counter_top;
    }
    assert(abs(cycles - bits * 50) <= 5);

    // The T5577 blocks
    uint32_t blocks[8] = {0};
    assert(lf_protocol_t55xx_blocks(&watchnet, data, blocks) == 1 + bits / 32);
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
        assert(strlen(argv[i]) == watchnet.data_size * 2);
        from_hex(argv[i], data);
        assert(!watchnet.encode(data, frame));
    }
    for (i++; i < argc; i++) {
        uint8_t data[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        assert(strlen(argv[i]) == watchnet.mod.frame_bits / 4u);
        from_hex(argv[i], frame);
        assert(!watchnet.decode(frame, data));
    }
    uint8_t factory[LF_FRAME_MAX_BYTES] = {0};
    from_hex(argv[1], factory);
    assert(memcmp(watchnet.factory_data, factory, watchnet.data_size) == 0);
    assert(watchnet.tag_type == TAG_TYPE_WATCHNET && TAG_TYPE_WATCHNET == 207);
    return 0;
}
"""
)

# Arguments: an AWID frame. Inverted, it has WatchNET's preamble and WatchNET's parity.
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
    assert(!lf_protocol_search(&watchnet, window, 192, data));
    return 0;
}
"""
)


class TestWatchnet(unittest.TestCase):
    def run_card(self, data, frame):
        compile_and_run(CARD, sources=SOURCES, args=(data.hex(), frame, BLOCK0))

    def test_cards(self):
        for facility, card, frame in VECTORS:
            with self.subTest(facility=facility, card=card):
                self.run_card(watchnet.pack(facility, card), frame)

    def test_other_format(self):
        # A made-up card of the shortest format. Its fields aren't known.
        data, frame = "1aa9696940000000", "1fe1db48bb27448111111111"
        self.run_card(bytes.fromhex(data), frame)
        self.assertEqual(data, watchnet.from_frame(bytes.fromhex(frame)).hex())
        card = watchnet.unpack(bytes.fromhex(data))
        self.assertEqual((26, 0x2A5A5A5, None), card[:3])

    def test_invalid_data(self):
        args = (
            watchnet.pack(100, 1234).hex(),
            *INVALID_DATA,
            "frames",
            *INVALID_FRAMES,
        )
        compile_and_run(INVALID, sources=SOURCES, args=args)
        self.assertEqual(207, watchnet.PROTOCOL.tag_type)

    def test_awid_is_refused(self):
        # A made-up 26-bit AWID card, with the last group's three padding bits set
        compile_and_run(OTHER, sources=SOURCES, args=("011d87dd148e28111111111e",))

    def test_client_fields(self):
        for facility, card, frame in VECTORS:
            data = watchnet.from_frame(bytes.fromhex(frame))
            self.assertEqual(frame, watchnet.to_frame(data).hex())
            self.assertEqual(data, watchnet.pack(facility, card))
            fields = watchnet.unpack(data)
            self.assertEqual((55, facility, card), fields[:1] + fields[2:4])
            self.assertTrue(fields.parity_ok)

    def test_client_refuses(self):
        for args in ((2097152, 1), (1, 4294967296), (-1, 1)):
            with self.assertRaises(ValueError):
                watchnet.pack(*args)
        for frame in ("0fe2be111128811111118d88", "1fe2be111128811111118d89"):
            with self.assertRaises(ValueError):
                watchnet.from_frame(bytes.fromhex(frame))
        # Only the length of this frame and of the last data below is wrong
        with self.assertRaises(ValueError):
            watchnet.from_frame(bytes.fromhex("001fe2be111128811111118d88"))
        for data in (*INVALID_DATA, "37800190000012"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                watchnet.unpack(bytes.fromhex(data))

    def card_from(self, *argv):
        parser = argparse.ArgumentParser()
        watchnet.PROTOCOL.add_card_args(parser)
        return watchnet.PROTOCOL.card_from_args(parser.parse_args(argv))

    def test_cli_options(self):
        self.assertIsNone(self.card_from())
        card = watchnet.pack(100, 1234)
        self.assertEqual(card, self.card_from("--fc", "100", "--cn", "1234"))
        self.assertEqual(card, self.card_from("--raw", VECTORS[0][2]))
        for argv in (
            ("--fc", "100"),
            ("--fc", "2097152", "--cn", "1"),
            ("--raw", "zz"),
            ("--raw", "00" * 12),
            ("--raw", VECTORS[0][2], "--fc", "100"),
        ):
            with self.subTest(argv=argv), self.assertRaises(ArgsParserError):
                self.card_from(*argv)

    def test_cli_shows_card(self):
        fields = dict(watchnet.PROTOCOL.describe_card(watchnet.pack(100, 1234)))
        self.assertEqual(("100", "1234"), (fields["FC"], fields["Card"]))
        self.assertEqual("ok", fields["Parity"])
        self.assertEqual(VECTORS[0][2].upper(), fields["Raw"])
        fields = watchnet.PROTOCOL.describe_card(bytes.fromhex("37c0019000001348"))
        self.assertEqual("wrong", dict(fields)["Parity"])


if __name__ == "__main__":
    unittest.main()
