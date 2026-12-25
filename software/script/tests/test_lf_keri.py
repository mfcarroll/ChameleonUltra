#!/usr/bin/env python3
"""Host tests for the Keri codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import keri

# The slot data and the T5577 blocks 1 and 2 that Proxmark's encoder gives for made-up cards
INTERNAL = {
    0: ("80000000", "0000000400000007"),
    1: ("80000001", "000000040000000F"),
    12345: ("80003039", "00000004000181CF"),
    112233: ("8001B669", "00000004000DB34F"),
    0x2AAAAAAA: ("AAAAAAAA", "0000000555555557"),
    0x7FFFFFFF: ("FFFFFFFF", "00000007FFFFFFFF"),
}
MS = {
    (0, 0): ("80000009", "000000040000004F"),
    (0, 1): ("80004008", "0000000400020047"),
    (6, 12345): ("D01440B9", "0000000680A205CF"),
    (31, 4194303): ("FFFFFFFB", "00000007FFFFFFDF"),
    (17, 2796202): ("B32AAC9B", "00000005995564DF"),
    (1, 0): ("8000200B", "000000040001005F"),
    (21, 1337): ("91157088", "0000000488AB8447"),
}
# The slot data of the MS cards with one bit set: the card number's 22 bits, then the facility code's 5
MS_SINGLE_BITS = """
80004008 8020000B 84000008 90000008 80100008 8000008B 8000020B 8000800B 80001008
A000000B 80010008 8008000B 8000002B 80000018 8800000B 8002000B 80000108 8000080B
8080000B 8200000B 80000048 80000408 8000200B C0000008 80040008 80400008 81000008
""".split()

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol keri;

static void from_hex(const char *hex, uint8_t *out, size_t size) {
    for (size_t i = 0; i < size; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}

int main(int argc, char **argv) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[4];
    uint8_t back[4] = {0};

    assert(keri.tag_type == 302 && keri.data_size == 4 && keri.t55xx_block0 == 0x603E1040);
    assert(keri.mod.modulation == LF_MODULATION_PSK && keri.mod.coding == LF_PSK_1);
    assert(keri.mod.bit_cycles == 32 && keri.mod.sub_div_0 == 2 && keri.mod.frame_bits == 64 && keri.mod.flags == 0);
    assert(memcmp(keri.factory_data, "\x80\x00\x30\x39", 4) == 0 && keri.encode(keri.factory_data, frame));

    // An ID without its first bit is not valid
    memset(data, 0x7F, sizeof(data));
    assert(!keri.encode(data, frame));

    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], expected, 8);
        memset(frame, 0, sizeof(frame));
        assert(keri.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(keri.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // Every fixed bit is checked, and a rejected frame leaves the data alone
        for (uint16_t bit = 0; bit < 64; bit++) {
            const bool fixed = bit < 30 || bit > 60;
            memset(back, 0xA5, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            assert(keri.decode(frame, back) == !fixed);
            assert(memcmp(back, data, sizeof(data)) != 0);
            if (fixed) {
                assert(back[0] == 0xA5 && back[1] == 0xA5 && back[2] == 0xA5 && back[3] == 0xA5);
            }
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }

        // How many start positions and polarities decode
        unsigned found = 0;
        for (uint16_t start = 0; start < 64; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
                for (uint16_t bit = 0; bit < 64; bit++) {
                    lf_bit_set(turned, bit, lf_bit_get(frame, (start + bit) % 64) != inverted);
                }
                found += keri.decode(turned, back);
            }
        }
        printf("%s %u\n", argv[arg], found);
    }
    return 0;
}
"""

AIR = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol keri;

static uint32_t hex_word(const char *hex) {
    unsigned value;
    assert(sscanf(hex, "%8x", &value) == 1);
    return value;
}

int main(int argc, char **argv) {
    const uint16_t bits = keri.mod.frame_bits;
    const uint16_t copies = keri.mod.flags & LF_MODF_TWICE ? 2 : 1;
    assert(argc > 2);
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[4];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        for (size_t i = 0; i < sizeof(data); i++) {
            unsigned value;
            assert(sscanf(argv[arg] + 2 * i, "%2x", &value) == 1);
            data[i] = (uint8_t)value;
        }

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&keri, data, blocks) == bits / 32 + 1);
        assert(blocks[0] == 0x603E1040);
        for (uint16_t i = 0; i < bits / 32; i++) {
            assert(blocks[1 + i] == hex_word(argv[arg + 1] + 8 * i));
            lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&keri, data, &ticks);
        assert(seq != NULL && ticks == 8);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // One entry per bit, and 32 carrier cycles per bit at 8 ticks per cycle
        assert(w.n == bits * copies);
        assert(lf_host_wave_ticks(&w) == (uint32_t)bits * copies * 32 * 8);
        assert(lf_host_wave_matches(&keri.mod, &w, frame));

        // Two frames' worth of the repeating card, from every start position and in both polarities
        for (uint16_t start = 0; start < bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[4] = {0};
                for (uint16_t i = 0; i < 2 * bits; i++) {
                    lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits) != inverted);
                }
                assert(lf_protocol_search(&keri, window, 2 * bits, back));
                assert(memcmp(back, data, sizeof(data)) == 0);
            }
        }
    }
    return 0;
}
"""

# The base's code that the test above links
AIR_SOURCES = (
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)


class TestKeri(unittest.TestCase):
    def test_codec(self):
        vectors = [*INTERNAL.values(), *MS.values()]
        args = [value for vector in vectors for value in vector]
        out = compile_and_run(CODEC, sources=["protocols/thin/keri.c"], args=args)
        found = dict(line.split() for line in out.splitlines())
        self.assertEqual(len(found), len(vectors))
        # Eight IDs also give a valid frame when inverted, with another of the eight as its ID
        two_ways = {"FFFFFFFB"}
        for data, count in found.items():
            self.assertEqual(count, "2" if data in two_ways else "1", data)

    def test_air_and_t5577(self):
        # Without the card that is also valid inverted, because the search can return either ID
        vectors = [
            vector
            for vector in (*INTERNAL.values(), *MS.values())
            if vector[0] != "FFFFFFFB"
        ]
        args = [value for vector in vectors for value in vector]
        compile_and_run(AIR, sources=[*AIR_SOURCES, "protocols/thin/keri.c"], args=args)

    def test_client_internal(self):
        for internal_id, (data, _) in INTERNAL.items():
            card = self.card("--id", str(internal_id))
            self.assertEqual(card, bytes.fromhex(data))
            fields = keri.PROTOCOL.describe_card(card)
            self.assertEqual(fields[0], ("Internal ID", str(internal_id)))

    def test_client_ms(self):
        for (fc, cn), (data, _) in MS.items():
            card = self.card("--fc", str(fc), "--cn", str(cn))
            self.assertEqual(card, bytes.fromhex(data))
            fields = keri.PROTOCOL.describe_card(card)
            self.assertEqual(fields[1], ("As MS", f"FC {fc}, Card {cn}"))

    def test_client_ms_single_bits(self):
        cards = [(0, 1 << i) for i in range(22)] + [(1 << i, 0) for i in range(5)]
        self.assertEqual(len(cards), len(MS_SINGLE_BITS))
        for (fc, cn), data in zip(cards, MS_SINGLE_BITS):
            self.assertEqual(keri.pack_ms(fc, cn), bytes.fromhex(data))
            self.assertEqual(keri.unpack_ms(bytes.fromhex(data)), (fc, cn))

    def test_client_arguments(self):
        self.assertEqual(keri.PROTOCOL.tag_type, 302)
        self.assertEqual(str(keri.PROTOCOL.tag_type), "Keri")
        self.assertEqual(keri.PROTOCOL.name, "keri")
        self.assertIsNone(self.card())
        for argv in (
            ("--id", "-1"),
            ("--id", "2147483648"),
            ("--id", "1", "--fc", "1"),
            ("--id", "1", "--cn", "1"),
            ("--fc", "-1", "--cn", "1"),
            ("--fc", "1", "--cn", "-1"),
            ("--fc", "1"),
            ("--cn", "1"),
            ("--fc", "32", "--cn", "1"),
            ("--fc", "1", "--cn", "4194304"),
        ):
            with self.assertRaises(ArgsParserError, msg=argv):
                self.card(*argv)

    def test_client_invalid_slot_data(self):
        for data in ("00003039", "800030"):
            with self.assertRaises(ValueError, msg=data):
                keri.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        keri.PROTOCOL.add_card_args(parser)
        return keri.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
