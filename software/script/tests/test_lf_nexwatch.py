#!/usr/bin/env python3
"""Host tests for the NexWatch codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import nexwatch

# Card number, mode and brand byte, and the frame that Proxmark's encoder gives. The cards are made up.
CARDS = {
    (0, 0, 0xBE): "560000000000000000004200",
    (12345678, 1, 0x88): "5600000000436455121E6000",
    (87654321, 2, 0xBE): "560000000012776A2F207B00",
    (11223344, 3, 0x86): "5600000000425140463EEA00",
    (4294967295, 15, 0x88): "5600000000FFFFFFFFFFD600",
    (1, 1, 0x00): "56000000000000000110FF00",
    (2863311530, 9, 0x5A): "5600000000F0F0F0F0999200",
}
# The slot data is the frame from byte 5 on
VECTORS = [(frame[10:], frame) for frame in CARDS.values()]
# Proxmark's scrambled card number for each single bit of the card number, bit 0 first
SCRAMBLED_SINGLE_BITS = """
00000001 00000010 00000100 00001000 00010000 00100000 01000000 10000000
00000002 00000020 00000200 00002000 00020000 00200000 02000000 20000000
00000004 00000040 00000400 00004000 00040000 00400000 04000000 40000000
00000008 00000080 00000800 00008000 00080000 00800000 08000000 80000000
""".split()

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol nexwatch;

static void from_hex(const char *hex, uint8_t *out, size_t size) {
    for (size_t i = 0; i < size; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}

int main(int argc, char **argv) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[7];
    uint8_t back[7];
    uint8_t untouched[7];
    memset(untouched, 0xA5, sizeof(untouched));

    const lf_modulation_t *mod = &nexwatch.mod;
    assert(nexwatch.tag_type == 303 && nexwatch.data_size == 7);
    assert(mod->modulation == LF_MODULATION_PSK && mod->coding == LF_PSK_1 && mod->flags == 0);
    assert(mod->bit_cycles == 32 && mod->sub_div_0 == 2 && mod->frame_bits == 96);
    assert(memcmp(nexwatch.factory_data, "\x43\x64\x55\x12\x1E\x60\x00", 7) == 0);
    assert(nexwatch.encode(nexwatch.factory_data, frame));

    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], expected, 12);
        memset(frame, 0, sizeof(frame));
        assert(nexwatch.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(nexwatch.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // One flipped bit is found anywhere up to the parity. The checksum and the last byte pass through.
        for (uint16_t bit = 0; bit < 96; bit++) {
            memcpy(back, untouched, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            assert(nexwatch.decode(frame, back) == (bit >= 80));
            if (bit < 80) {
                assert(memcmp(back, untouched, sizeof(back)) == 0);
            } else {
                assert(memcmp(back, frame + 5, sizeof(back)) == 0);
            }
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
        // encode() refuses the same wrong bits
        for (uint16_t bit = 0; bit < 56; bit++) {
            uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
            lf_bit_set(data, bit, !lf_bit_get(data, bit));
            assert(nexwatch.encode(data, unused) == (bit >= 40));
            lf_bit_set(data, bit, !lf_bit_get(data, bit));
        }

        // Only one start position and polarity decodes
        for (uint16_t start = 0; start < 96; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
                for (uint16_t bit = 0; bit < 96; bit++) {
                    lf_bit_set(turned, bit, lf_bit_get(frame, (start + bit) % 96) != inverted);
                }
                assert(nexwatch.decode(turned, back) == (start == 0 && !inverted));
            }
        }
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

extern const protocol nexwatch;

static uint32_t hex_word(const char *hex) {
    unsigned value;
    assert(sscanf(hex, "%8x", &value) == 1);
    return value;
}

int main(int argc, char **argv) {
    const uint16_t bits = nexwatch.mod.frame_bits;
    const uint16_t copies = nexwatch.mod.flags & LF_MODF_TWICE ? 2 : 1;
    assert(argc > 2);
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[7];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        for (size_t i = 0; i < sizeof(data); i++) {
            unsigned value;
            assert(sscanf(argv[arg] + 2 * i, "%2x", &value) == 1);
            data[i] = (uint8_t)value;
        }

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&nexwatch, data, blocks) == bits / 32 + 1);
        assert(blocks[0] == 0x00081060);
        for (uint16_t i = 0; i < bits / 32; i++) {
            assert(blocks[1 + i] == hex_word(argv[arg + 1] + 8 * i));
            lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&nexwatch, data, &ticks);
        assert(seq != NULL && ticks == 8);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // One entry per bit, and 32 carrier cycles per bit at 8 ticks per cycle
        assert(w.n == bits * copies);
        assert(lf_host_wave_ticks(&w) == (uint32_t)bits * copies * 32 * 8);
        assert(lf_host_wave_matches(&nexwatch.mod, &w, frame));

        // Two frames' worth of the repeating card, from every start position and in both polarities
        for (uint16_t start = 0; start < bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[7] = {0};
                for (uint16_t i = 0; i < 2 * bits; i++) {
                    lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits) != inverted);
                }
                assert(lf_protocol_search(&nexwatch, window, 2 * bits, back));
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


class TestNexWatch(unittest.TestCase):
    def test_codec(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(CODEC, sources=["protocols/thin/nexwatch.c"], args=args)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(
            AIR, sources=[*AIR_SOURCES, "protocols/thin/nexwatch.c"], args=args
        )

    def test_client_fields(self):
        for (cn, mode, brand_byte), frame in CARDS.items():
            card = bytes.fromhex(frame)[5:]
            self.assertEqual(nexwatch.pack(cn, mode, brand_byte), card)
            self.assertEqual(nexwatch.unpack(card), (cn, mode, brand_byte))
            self.assertEqual(self.card("--raw", frame), card)

    def test_client_scramble(self):
        self.assertEqual(len(SCRAMBLED_SINGLE_BITS), 32)
        for i, scrambled in enumerate(SCRAMBLED_SINGLE_BITS):
            self.assertEqual(nexwatch.scramble(1 << i), int(scrambled, 16))
            self.assertEqual(nexwatch.descramble(int(scrambled, 16)), 1 << i)

    def test_client_describe(self):
        card = self.card("--cn", "12345678", "--mode", "1", "--brand", "nexkey")
        assert card is not None
        self.assertEqual(
            nexwatch.PROTOCOL.describe_card(card),
            [
                ("Card", "12345678"),
                ("Mode", "1"),
                ("Brand", "Nexkey"),
                ("Raw", "5600000000436455121E6000"),
            ],
        )
        fields = dict(nexwatch.PROTOCOL.describe_card(nexwatch.pack(1, 0, 0x5A)))
        self.assertEqual(fields["Brand"], "Unknown (0x5A)")

    def test_client_arguments(self):
        self.assertEqual(nexwatch.PROTOCOL.tag_type, 303)
        self.assertEqual(str(nexwatch.PROTOCOL.tag_type), "NexWatch")
        self.assertEqual(nexwatch.PROTOCOL.name, "nexwatch")
        self.assertIsNone(self.card())
        # Proxmark's defaults: mode 1 and the Quadrakey byte
        self.assertEqual(self.card("--cn", "5"), nexwatch.pack(5, 1, 0xBE))
        self.assertEqual(self.card("--cn", "0"), nexwatch.pack(0, 1, 0xBE))
        self.assertEqual(
            self.card("--cn", "5", "--mode", "0", "--brand", "honeywell"),
            nexwatch.pack(5, 0, 0x86),
        )
        frame = "5600000000436455121E6000"
        for argv in (
            ("--cn", "-1"),
            ("--cn", "4294967296"),
            ("--cn", "1", "--mode", "-1"),
            ("--cn", "1", "--mode", "16"),
            ("--mode", "1"),
            ("--brand", "nexkey"),
            ("--raw", frame, "--cn", "1"),
            ("--raw", frame, "--mode", "1"),
            ("--raw", frame, "--brand", "nexkey"),
            ("--raw", ""),
            ("--raw", frame[2:]),
            ("--raw", "zz" + frame[2:]),
            ("--raw", "57" + frame[2:]),
            # One of the 32 zeros after the preamble is set
            ("--raw", "5600000001" + frame[10:]),
            ("--raw", frame.replace("1E60", "1F60")),
        ):
            with self.assertRaises(ArgsParserError, msg=argv):
                self.card(*argv)

    def test_client_invalid_slot_data(self):
        for data in ("436455121F6000", "436455121E60"):
            with self.assertRaises(ValueError, msg=data):
                nexwatch.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        nexwatch.PROTOCOL.add_card_args(parser)
        return nexwatch.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
