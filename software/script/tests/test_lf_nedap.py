#!/usr/bin/env python3
"""Host tests for the Nedap codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import nedap

# Subtype, customer code and card number, and the long frame that Proxmark's encoder gives. The short frame is its first
# half. The cards are made up.
CARDS = {
    (1, 101, 1337): "FF820CA28920E3711B84C007120130ED",
    (5, 0, 0): "FF8A001AA133D185000000071200E5AC",
    (15, 4095, 99999): "FF9FFFF9981859194CA641271200AC23",
    (0, 2730, 12345): "FF815551B8FAC2212288C0271201B431",
    (7, 4, 99999): "FF8E0090D051B0314CA641271200AC23",
    # The checksum starts with a zero nibble
    (2, 1234, 54327): "FF849A49B25995E91390C0A71200047C",
    # Six digits
    (9, 85, 678901): "FF92A0B46A6AB40100A24CE71201D149",
    (8, 255, 999999): "FF91F9F8799858194CA6532712005C1A",
    (11, 0, 0): "FF961A0092718403000000071200E5AC",
    # The first subtype after the six-digit ones
    (12, 7, 1): "FF9800E80AF4FB73008000071201B1FD",
}
VECTORS = [
    vector
    for card, frame in CARDS.items()
    for vector in (
        (nedap.pack(*card).hex(), frame[:16]),
        (nedap.pack(*card, nedap.second_part(card[2])).hex(), frame),
    )
]
# A long card whose last two bytes aren't the ones Proxmark writes
OTHER_END = nedap.pack(1, 101, 1337, nedap.second_part(1337, bytes([0xA5, 0x3C])))
# A long card whose second card number has another first digit
OTHER_NUMBER = nedap.pack(1, 101, 1337, nedap.second_part(81337))
FACTORY = "40010065000539" + "00" * 5

COMMON = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol nedap;

static void from_hex(const char *hex, uint8_t *out, size_t size) {
    for (size_t i = 0; i < size; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}

// Two copies of a short frame, or one long frame. Returns the frame's length in bits.
static uint16_t read_frame(const char *hex, uint8_t *frame) {
    const uint16_t bytes = (uint16_t)(strlen(hex) / 2);
    from_hex(hex, frame, bytes);
    if (bytes == 8) {
        memcpy(frame + 8, frame, 8);
    }
    return 8 * bytes;
}
"""

CODEC = (
    COMMON
    + r"""
// Arguments: the factory data, two long cards that differ from Proxmark's, then pairs of slot data and frame
int main(int argc, char **argv) {
    uint8_t data[12];
    uint8_t back[12];
    uint8_t untouched[12];
    memset(untouched, 0xA5, sizeof(untouched));
    assert(nedap.tag_type == 185 && nedap.data_size == 12);
    from_hex(argv[1], data, sizeof(data));
    assert(memcmp(nedap.factory_data, data, sizeof(data)) == 0);

    uint8_t other[LF_FRAME_MAX_BYTES] = {0};
    for (int arg = 2; arg < 4; arg++) {
        memset(other, 0, sizeof(other));
        from_hex(argv[arg], data, sizeof(data));
        assert(nedap.encode(data, other));
        assert(nedap.decode(other, back));
        assert(memcmp(back, data, sizeof(data)) == 0);
    }

    for (int arg = 4; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        read_frame(argv[arg + 1], expected);
        assert(nedap.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(nedap.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // Every single wrong bit is refused
        for (uint16_t bit = 0; bit < 128; bit++) {
            memcpy(back, untouched, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            assert(!nedap.decode(frame, back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            // The checksum has to catch a wrong bit with the right parity, in both copies of a short card
            for (uint8_t undo = 0; bit < 63 && undo < 2; undo++) {
                for (uint8_t copy = 0; copy < (data[0] == 64 ? 2 : 1); copy++) {
                    lf_bit_set(frame, 64 * copy + bit, !lf_bit_get(frame, 64 * copy + bit));
                    lf_bit_set(frame, 64 * copy + 63, !lf_bit_get(frame, 64 * copy + 63));
                }
                assert(undo || !nedap.decode(frame, back));
            }
            assert(memcmp(back, untouched, sizeof(back)) == 0);
            assert(memcmp(frame, expected, sizeof(frame)) == 0);
        }
    }

    // Data that encode() and the loader refuse: byte, value
    const uint8_t wrong[][2] = {{0, 0}, {0, 63}, {0, 96}, {0, 129}, {1, 16}, {2, 0x10}, {4, 0x02}, {7, 1}, {11, 1}};
    for (size_t i = 0; i < sizeof(wrong) / sizeof(wrong[0]); i++) {
        uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
        memcpy(data, nedap.factory_data, sizeof(data));
        data[wrong[i][0]] = wrong[i][1];
        assert(!nedap.encode(data, unused));
        assert(!lf_protocol_valid(&nedap, data));
    }
    // The second card number of a long card has five decimal digits after a 0
    const uint8_t wrong_long[][2] = {{7, 0xA0}, {7, 0x0A}, {8, 0xA0}, {8, 0x0A}, {9, 0x0A}, {9, 0x10}};
    for (size_t i = 0; i < sizeof(wrong_long) / sizeof(wrong_long[0]); i++) {
        uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[2], data, sizeof(data));
        data[wrong_long[i][0]] = wrong_long[i][1];
        assert(!nedap.encode(data, unused));
    }
    // A card with six digits may have a first digit other than 0, but no hex digit
    const uint8_t last_byte[][2] = {{0x99, 1}, {0xA0, 0}, {0x0A, 0}};
    for (size_t i = 0; i < sizeof(last_byte) / sizeof(last_byte[0]); i++) {
        uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[2], data, sizeof(data));
        data[1] = 8;
        data[9] = last_byte[i][0];
        assert(nedap.encode(data, unused) == last_byte[i][1]);
    }
    // The limits depend on the subtype. Columns: subtype, customer code, card number, valid
    const uint32_t limits[][4] = {
        {7, 4095, 99999, 1},   {7, 4096, 0, 0},       {7, 0, 100000, 0}, {8, 255, 999999, 1}, {8, 256, 0, 0},
        {8, 0, 1000000, 0},    {11, 255, 999999, 1},  {11, 256, 0, 0},   {12, 4095, 99999, 1}, {12, 0, 100000, 0},
    };
    for (size_t i = 0; i < sizeof(limits) / sizeof(limits[0]); i++) {
        uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
        memcpy(data, nedap.factory_data, sizeof(data));
        data[1] = (uint8_t)limits[i][0];
        lf_bits_set(data, 16, 16, limits[i][1]);
        lf_bits_set(data, 32, 24, limits[i][2]);
        assert(nedap.encode(data, unused) == limits[i][3]);
    }
    return 0;
}
"""
)

AIR = (
    COMMON
    + r"""
int main(int argc, char **argv) {
    const lf_modulation_t *mod = &nedap.mod;
    assert(mod->frame_bits == 128 && mod->bit_cycles == 64 && argc > 2);
    // T5577 diphase, where a 0 has the change in the middle
    assert(mod->coding == LF_ASK_BIPHASE && (mod->flags & LF_MODF_INVERT));
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[12];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        const uint16_t bits = read_frame(argv[arg + 1], frame);

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&nedap, data, blocks) == bits / 32 + 1);
        assert(blocks[0] == (bits == 64 ? 0x00158040 : 0x00158080));
        for (uint16_t i = 0; i < bits / 32; i++) {
            assert(blocks[1 + i] == lf_bits_get(frame, i * 32, 32));
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&nedap, data, &ticks);
        assert(seq != NULL && ticks == 1);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        lf_modulation_t played = *mod;
        played.frame_bits = bits;
        assert(lf_host_wave_ticks(&w) == bits * 64u);
        assert(lf_host_wave_matches(&played, &w, frame));

        // Two long frames' worth of the repeating card, from every start position
        for (uint16_t start = 0; start < bits; start++) {
            uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
            uint8_t back[12] = {0};
            for (uint16_t i = 0; i < 256; i++) {
                lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits));
            }
            assert(lf_protocol_search(&nedap, window, 256, back));
            assert(memcmp(back, data, sizeof(data)) == 0);
        }
    }
    return 0;
}
"""
)

SOURCES = (
    "protocols/thin/nedap.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)


class TestNedap(unittest.TestCase):
    def test_codec(self):
        args = [
            FACTORY,
            OTHER_END.hex(),
            OTHER_NUMBER.hex(),
            *(value for vector in VECTORS for value in vector),
        ]
        compile_and_run(CODEC, sources=SOURCES, args=args)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(AIR, sources=SOURCES, args=args)

    def test_client_fields(self):
        for data, frame in VECTORS:
            card = bytes.fromhex(data)
            self.assertEqual(nedap.pack(*nedap.unpack(card)), card)
            self.assertEqual(nedap.to_frame(card).hex().upper(), frame)
            self.assertEqual(self.card("--raw", frame), card)
        # A tag of four blocks can hold a short card twice
        data, frame = VECTORS[0]
        self.assertEqual(self.card("--raw", frame * 2), bytes.fromhex(data))

    def test_client_describe(self):
        self.assertEqual(
            nedap.PROTOCOL.describe_card(bytes.fromhex(FACTORY)),
            [
                ("Card", "01337"),
                ("Customer code", "101"),
                ("Subtype", "1"),
                ("Length", "64 bits"),
                ("Raw", "FF820CA28920E371"),
            ],
        )
        fields = dict(nedap.PROTOCOL.describe_card(OTHER_END))
        self.assertEqual(fields["Length"], "128 bits")
        self.assertEqual(fields["Last bytes"], "A53C (needs --raw)")
        self.assertNotIn("Second card number", fields)
        self.assertEqual(self.card("--raw", fields["Raw"]), OTHER_END)
        fields = dict(nedap.PROTOCOL.describe_card(OTHER_NUMBER))
        self.assertEqual(fields["Card"], "01337")
        self.assertEqual(fields["Second card number"], "81337 (needs --raw)")
        self.assertNotIn("Last bytes", fields)
        self.assertEqual(self.card("--raw", fields["Raw"]), OTHER_NUMBER)
        six = nedap.pack(8, 1, 1337, nedap.second_part(901337))
        fields = dict(nedap.PROTOCOL.describe_card(six))
        self.assertEqual(fields["Card"], "001337")
        self.assertEqual(fields["Second card number"], "901337 (needs --raw)")

    def test_client_arguments(self):
        self.assertEqual(nedap.PROTOCOL.tag_type, 185)
        self.assertEqual(str(nedap.PROTOCOL.tag_type), "Nedap")
        self.assertIsNone(self.card())
        card = ("--cc", "101", "--cn", "1337")
        self.assertEqual(self.card("--st", "1", *card), bytes.fromhex(FACTORY))
        # Proxmark's default subtype
        self.assertEqual(self.card(*card), nedap.pack(5, 101, 1337))
        self.assertEqual(
            self.card("--st", "0", "--cc", "0", "--cn", "0"), nedap.pack(0, 0, 0)
        )
        self.assertEqual(
            self.card(*card, "--long"),
            nedap.pack(5, 101, 1337, nedap.second_part(1337)),
        )
        self.assertEqual(
            self.card("--st", "8", "--cc", "1", "--cn", "678901", "--long"),
            bytes.fromhex("80080001" + "0A5BF5" + "0189677140"),
        )
        short, long = VECTORS[0][1], VECTORS[1][1]
        for argv in (
            card[:2],
            card[2:],
            ("--st", "1"),
            ("--long",),
            ("--st", "16", *card),
            ("--st", "-1", *card),
            ("--cc", "4096", "--cn", "1"),
            ("--cc", "-1", "--cn", "1"),
            ("--cc", "1", "--cn", "100000"),
            ("--st", "8", "--cc", "256", "--cn", "1"),
            ("--st", "11", "--cc", "1", "--cn", "1000000"),
            ("--st", "12", "--cc", "1", "--cn", "100000"),
            ("--cc", "1", "--cn", "-1"),
            ("--raw", short, "--st", "0"),
            ("--raw", short, "--cc", "0"),
            ("--raw", short, "--cn", "0"),
            ("--raw", long, "--long"),
            ("--raw", ""),
            ("--raw", short[2:]),
            ("--raw", short + "00"),
            ("--raw", "zz" + short[2:]),
            # A digit code that no digit has
            ("--raw", short[:7] + "7" + short[8:]),
            # Two short frames that aren't the same
            ("--raw", short + VECTORS[2][1]),
            *(("--raw", flip_bit(short, bit)) for bit in range(64)),
            *(("--raw", flip_bit(long, bit)) for bit in range(128)),
        ):
            with self.assertRaises(ArgsParserError, msg=argv):
                self.card(*argv)

    def test_client_invalid_slot_data(self):
        for data in (
            FACTORY[2:],
            FACTORY + "00",
            OTHER_END.hex()[:-2],
            OTHER_END.hex() + "00",
            # A wrong digit in the second card number
            OTHER_END.hex().replace("371300", "3A1300"),
            OTHER_END.hex().replace("371300", "371310"),
            nedap.pack(8, 1, 1, b"\x01\x00\xa0\x71\x40").hex(),
            nedap.pack(8, 1, 1, b"\x01\x00\x0a\x71\x40").hex(),
            "41" + FACTORY[2:],
            "4010" + FACTORY[4:],
            "40011065" + FACTORY[8:],
            "40010065" + "0186A0" + "00" * 5,
            FACTORY[:-2] + "01",
            "00" * 12,
        ):
            with self.assertRaises(ValueError, msg=data):
                nedap.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        nedap.PROTOCOL.add_card_args(parser)
        return nedap.PROTOCOL.card_from_args(parser.parse_args(argv))


def flip_bit(frame, bit):
    """Flip one bit of a frame in hex. Bit 0 is the first one."""
    digits = len(frame)
    return f"{int(frame, 16) ^ 1 << 4 * digits - 1 - bit:0{digits}X}"


if __name__ == "__main__":
    unittest.main()
