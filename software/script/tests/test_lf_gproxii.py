#!/usr/bin/env python3
"""Host tests for the G-Prox II codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import gproxii

# Key, length, facility code and card number, and the frame that Proxmark's encoder gives. The cards are made up.
CARDS = {
    (141, 26, 123, 1337): "FAC2A38C2B081AF0210B12C2",
    (0, 26, 0, 0): "F80013200000000000001000",
    (255, 26, 255, 65535): "FBDEE49DEF780200000F63DE",
    (90, 26, 170, 21845): "F95446354553C00701E54954",
    (141, 36, 1234, 123456): "FAC2B40C2B08809221AA1AD2",
    (1, 36, 16383, 1048575): "FA0084800801DE779DE77A0E",
    (165, 36, 8192, 1): "FA8AA608AA2A8CA2A8AA2A82",
    (141, 40, 123, 555666777): "FAC2B20C2B081AF101AE43D8",
    (128, 40, 255, 1073741823): "F8020220200BDCF73DCF71DC",
    (60, 40, 1, 1): "F8D834AD8360DA368D8361D8",
}
VECTORS = [(gproxii.pack(*card).hex(), frame) for card, frame in CARDS.items()]
FACTORY = "8D6801003D829CC000"

COMMON = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol gproxii;

static void from_hex(const char *hex, uint8_t *out, size_t size) {
    for (size_t i = 0; i < size; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}
"""

CODEC = (
    COMMON
    + r"""
// Arguments: the factory data, then pairs of slot data and frame
int main(int argc, char **argv) {
    uint8_t data[9];
    uint8_t back[9];
    uint8_t untouched[9];
    memset(untouched, 0xA5, sizeof(untouched));
    assert(gproxii.tag_type == 130 && gproxii.data_size == 9);
    from_hex(argv[1], data, sizeof(data));
    assert(memcmp(gproxii.factory_data, data, sizeof(data)) == 0);

    for (int arg = 2; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], expected, 12);
        assert(gproxii.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(gproxii.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // A frame with one wrong bit is refused, or gives slot data that encodes to exactly that frame
        const uint8_t length = data[1] >> 2;
        for (uint16_t bit = 0; bit < 96; bit++) {
            memcpy(back, untouched, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            const bool fixed = bit < 6 || (bit - 6) % 5 == 4;
            const uint16_t data_bit = (bit - 6) - (bit - 6) / 5;
            const uint16_t in_byte = data_bit % 8;
            // The slot data's bit, counted from the most significant bit of byte 0
            const uint16_t slot_bit = data_bit - in_byte + 7 - in_byte;
            const bool in_length = slot_bit >= 8 && slot_bit < 14;
            const bool in_parity = length != 40 && slot_bit >= 32 && slot_bit < 32 + length;
            const bool in_key_length = slot_bit < 6;
            const bool ok = gproxii.decode(frame, back);
            if (fixed || in_length || in_parity || in_key_length) {
                assert(!ok);
            } else if (slot_bit >= 14) {
                assert(ok);
            }
            if (ok) {
                uint8_t again[LF_FRAME_MAX_BYTES] = {0};
                assert(gproxii.encode(back, again));
                assert(memcmp(again, frame, sizeof(frame)) == 0);
            } else {
                assert(memcmp(back, untouched, sizeof(back)) == 0);
            }
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
        // encode() refuses a wrong parity and every length but 26, 36 and 40
        for (uint8_t bit = 0; length != 40 && bit < length; bit++) {
            uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
            lf_bit_set(data, 32 + bit, !lf_bit_get(data, 32 + bit));
            assert(!gproxii.encode(data, unused));
            lf_bit_set(data, 32 + bit, !lf_bit_get(data, 32 + bit));
        }
        for (uint8_t other = 0; other < 64; other++) {
            uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
            data[1] = (uint8_t)(other << 2);
            if (other != 26 && other != 36 && other != 40) {
                assert(!gproxii.encode(data, unused));
            }
        }
    }
    return 0;
}
"""
)

AIR = (
    COMMON
    + r"""
int main(int argc, char **argv) {
    const lf_modulation_t *mod = &gproxii.mod;
    const uint16_t bits = mod->frame_bits;
    assert(bits == 96 && mod->bit_cycles == 64 && argc > 2);
    // T5577 biphase, where a 1 has the change in the middle
    assert(mod->coding == LF_ASK_BIPHASE && !(mod->flags & LF_MODF_INVERT));
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[9];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], frame, 12);

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&gproxii, data, blocks) == 4);
        assert(blocks[0] == 0x00150060);
        for (uint16_t i = 0; i < 3; i++) {
            assert(blocks[1 + i] == lf_bits_get(frame, i * 32, 32));
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&gproxii, data, &ticks);
        assert(seq != NULL && ticks == 1);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // Two frames, because an odd number of level changes would start the repeat at the wrong level
        assert(lf_host_wave_ticks(&w) == 2u * 96 * 64);
        assert(lf_host_wave_matches(mod, &w, frame));

        // Two frames' worth of the repeating card, from every start position and in both polarities
        for (uint16_t start = 0; start < bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[9] = {0};
                for (uint16_t i = 0; i < 2 * bits; i++) {
                    lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits) != inverted);
                }
                assert(lf_protocol_search(&gproxii, window, 2 * bits, back));
                assert(memcmp(back, data, sizeof(data)) == 0);
            }
        }
    }
    return 0;
}
"""
)

# The base's code that the test above links
AIR_SOURCES = (
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)


def flip_bit(frame, bit):
    """Flip one bit of a frame in hex. Bit 0 is the first one."""
    return f"{int(frame, 16) ^ 1 << 95 - bit:024X}"


class TestGProxII(unittest.TestCase):
    def test_codec(self):
        args = [FACTORY, *(value for vector in VECTORS for value in vector)]
        compile_and_run(CODEC, sources=["protocols/thin/gproxii.c"], args=args)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(
            AIR, sources=[*AIR_SOURCES, "protocols/thin/gproxii.c"], args=args
        )

    def test_client_fields(self):
        for (key, length, fc, cn), frame in CARDS.items():
            card = gproxii.pack(key, length, fc, cn)
            self.assertEqual(gproxii.unpack(card), (length, fc, cn))
            self.assertEqual(gproxii.to_frame(card).hex().upper(), frame)
            self.assertEqual(self.card("--raw", frame), card)

    def test_client_describe(self):
        self.assertEqual(
            gproxii.PROTOCOL.describe_card(bytes.fromhex(FACTORY)),
            [
                ("Format", "26 bits"),
                ("FC", "123"),
                ("Card", "1337"),
                ("XOR key", "141"),
                ("Raw", "FAC2A38C2B081AF0210B12C2"),
            ],
        )

    def test_client_describe_other_bits(self):
        # Check bits 2 and profile 0x0101, which --fc and the options beside it can't set
        card = bytes.fromhex("8D6A01013D829CC000")
        fields = dict(gproxii.PROTOCOL.describe_card(card))
        self.assertEqual(fields["Check bits"], "2 (needs --raw)")
        self.assertEqual(fields["Profile"], "0x0101 (needs --raw)")
        self.assertEqual(self.card("--raw", fields["Raw"]), card)
        # One difference in each card: check bits, profile, a bit after the card number, and the parity of a 40-bit card
        for data in ("8D6A01003D829CC000", "8D6801013D829CC000", "8D6801003D829CC001"):
            fields = dict(gproxii.PROTOCOL.describe_card(bytes.fromhex(data)))
            self.assertIn("Profile", fields, data)
        card = bytearray(gproxii.pack(141, 40, 123, 1337))
        card[4] ^= 0x80
        self.assertIn("Profile", dict(gproxii.PROTOCOL.describe_card(bytes(card))))

    def test_client_arguments(self):
        self.assertEqual(gproxii.PROTOCOL.tag_type, 130)
        self.assertEqual(str(gproxii.PROTOCOL.tag_type), "G-Prox II")
        self.assertIsNone(self.card())
        card = ("--xor", "141", "--fc", "123", "--cn", "1337")
        self.assertEqual(self.card(*card), bytes.fromhex(FACTORY))
        zero = ("--xor", "0", "--fmt", "36", "--fc", "0", "--cn", "0")
        self.assertEqual(self.card(*zero), gproxii.pack(0, 36, 0, 0))
        self.assertEqual(
            self.card("--xor", "0", "--fc", "0", "--cn", "0"), gproxii.pack(0, 26, 0, 0)
        )
        frame = CARDS[(141, 26, 123, 1337)]
        for argv in (
            card[:4],
            card[2:],
            ("--fmt", "26"),
            ("--xor", "256", *card[2:]),
            ("--xor", "-1", *card[2:]),
            ("--xor", "1", "--cn", "1"),
            ("--xor", "1", "--fc", "-1", "--cn", "1"),
            ("--xor", "1", "--fc", "1", "--cn", "-1"),
            ("--xor", "1", "--fc", "256", "--cn", "1"),
            ("--xor", "1", "--fc", "1", "--cn", "65536"),
            ("--xor", "1", "--fmt", "36", "--fc", "16384", "--cn", "1"),
            ("--xor", "1", "--fmt", "36", "--fc", "1", "--cn", "1048576"),
            ("--xor", "1", "--fmt", "40", "--fc", "256", "--cn", "1"),
            ("--xor", "1", "--fmt", "40", "--fc", "1", "--cn", "1073741824"),
            ("--raw", frame, "--xor", "1"),
            ("--raw", frame, "--fmt", "26"),
            ("--raw", ""),
            ("--raw", frame[2:]),
            ("--raw", "zz" + frame[2:]),
            # A wrong preamble, a wrong zero between two groups, a wrong length and a wrong parity
            ("--raw", flip_bit(frame, 5)),
            ("--raw", flip_bit(frame, 10)),
            ("--raw", flip_bit(frame, 18)),
            ("--raw", flip_bit(frame, 54)),
        ):
            with self.assertRaises(ArgsParserError, msg=argv):
                self.card(*argv)

    def test_client_invalid_slot_data(self):
        wrong_parity_36 = bytearray(gproxii.pack(141, 36, 1234, 123456))
        wrong_parity_36[4] ^= 0x80
        for data in (
            FACTORY[2:],
            # Only the length is wrong: the parity of a 40-bit card isn't checked
            gproxii.pack(141, 40, 123, 1337)[:-1].hex(),
            gproxii.pack(141, 40, 123, 1337).hex() + "00",
            "8D6C01003D829CC000",
            "8D6801003D829C8000",
            wrong_parity_36.hex(),
            "00" * 9,
        ):
            with self.assertRaises(ValueError, msg=data):
                gproxii.PROTOCOL.describe_card(bytes.fromhex(data))
        # The firmware takes a 40-bit card with any parity
        card = bytearray(gproxii.pack(141, 40, 123, 1337))
        card[4] ^= 0x80
        self.assertEqual(gproxii.unpack(bytes(card)), (40, 123, 1337))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        gproxii.PROTOCOL.add_card_args(parser)
        return gproxii.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
