#!/usr/bin/env python3
"""Host tests for the FDX-B codec and its client module."""

import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import fdxb

# Country, national code, animal flag and extended data, and the frame that Proxmark's encoder gives. The tags are made
# up.
CARDS = {
    (999, 1337, 1, None): "00339A080402079F8040797788040201",
    (0, 0, 0, None): "00201008040201008040201008040201",
    (1023, 274877906943, 1, 0xFFFFFF): "003FFFFFFFFFFFFFC04076157FFFFFFF",
    (682, 91625968981, 0, 0x00016A): "00355AAD56AB5355C04033B93AB60201",
    (341, 183251937962, 1, 0xA50F3C): "002AB55AAD56ADAAC04066D5C9E7C34B",
    (999, 123456789012, 0, None): "0025158CCDF6779F8040381CC8040201",
}
VECTORS = [(fdxb.pack(*card).hex(), frame) for card, frame in CARDS.items()]
# The default tag. PhreakByte's slots under this tag type have the same byte order.
FACTORY = "39050000C0F90080D31E000000"

COMMON = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lf_host_wave.h"
#include "protocols/protocols.h"

extern const protocol fdxb;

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
    uint8_t data[13];
    uint8_t back[13];
    uint8_t untouched[13];
    memset(untouched, 0xA5, sizeof(untouched));
    assert(fdxb.tag_type == 105 && fdxb.data_size == 13);
    from_hex(argv[1], data, sizeof(data));
    assert(memcmp(fdxb.factory_data, data, sizeof(data)) == 0);

    for (int arg = 2; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], expected, 16);
        assert(fdxb.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(fdxb.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // Every single wrong bit is refused, except in the trailer's three bytes, which have no checksum
        for (uint16_t bit = 0; bit < 128; bit++) {
            memcpy(back, untouched, sizeof(back));
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            const bool trailer = bit >= 101 && (bit - 101) % 9 != 8;
            assert(fdxb.decode(frame, back) == trailer);
            if (!trailer) {
                assert(memcmp(back, untouched, sizeof(back)) == 0);
            } else {
                assert(memcmp(back, data, 10) == 0 && memcmp(back, data, sizeof(back)) != 0);
            }
            lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        }
        // encode() refuses a wrong CRC
        for (uint8_t bit = 0; bit < 80; bit++) {
            uint8_t unused[LF_FRAME_MAX_BYTES] = {0};
            lf_bit_set(data, bit, !lf_bit_get(data, bit));
            assert(!fdxb.encode(data, unused));
            lf_bit_set(data, bit, !lf_bit_get(data, bit));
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
    const lf_modulation_t *mod = &fdxb.mod;
    assert(mod->frame_bits == 128 && argc > 2);
    // Diphase, where a 0 has the change in the middle
    assert(mod->coding == LF_ASK_BIPHASE && (mod->flags & LF_MODF_INVERT));
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[13];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], frame, 16);

        // RF/32, diphase, four data blocks
        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&fdxb, data, blocks) == 5);
        assert(blocks[0] == 0x00098080);
        for (uint16_t i = 0; i < 4; i++) {
            assert(blocks[1 + i] == lf_bits_get(frame, i * 32, 32));
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&fdxb, data, &ticks);
        assert(seq != NULL && ticks == LF_TICKS_PER_CYCLE_134);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // Two frames, in ticks of 16 MHz. 32 cycles of 134.2 kHz last 238.45 us, and the bit is within 0.25 % of that.
        assert(lf_host_wave_ticks(&w) % (2 * 128) == 0);
        const double bit_us = lf_host_wave_ticks(&w) / (2.0 * 128) / 16;
        assert(bit_us > 238.45 * 0.9975 && bit_us < 238.45 * 1.0025);
        assert(lf_host_wave_matches(mod, &w, frame));

        // Two frames' worth of the repeating tag, from every start position
        for (uint16_t start = 0; start < 128; start++) {
            uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
            uint8_t back[13] = {0};
            for (uint16_t i = 0; i < 256; i++) {
                lf_bit_set(window, i, lf_bit_get(frame, (start + i) % 128));
            }
            assert(lf_protocol_search(&fdxb, window, 256, back));
            assert(memcmp(back, data, sizeof(data)) == 0);
        }
    }
    return 0;
}
"""
)

SOURCES = (
    "protocols/thin/fdx_b.c",
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
)


class TestFDXB(unittest.TestCase):
    def test_codec(self):
        args = [FACTORY, *(value for vector in VECTORS for value in vector)]
        compile_and_run(CODEC, sources=SOURCES[:1], args=args)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(AIR, sources=SOURCES, args=args)

    def test_client_fields(self):
        for card, frame in CARDS.items():
            country, national, animal, extended = card
            data = fdxb.pack(*card)
            fields = fdxb.unpack(data)
            self.assertEqual(
                (fields.country, fields.national, fields.animal, fields.trailer),
                (country, national, animal, extended or 0),
            )
            self.assertEqual(fields.data_block, 0 if extended is None else 1)
            self.assertFalse(any(fields.others.values()))
            # Proxmark's "Raw" is the frame without the header and the ones between the bytes
            bits = f"{int(frame, 16):0128b}"
            raw = "".join(bits[pos : pos + 8] for pos in range(11, 128, 9))
            self.assertEqual(self.card("--raw", f"{int(raw, 2):026X}"), data)

    def test_client_describe(self):
        default = bytes.fromhex(FACTORY)
        self.assertEqual(
            fdxb.PROTOCOL.describe_card(default),
            [
                ("Animal code", "999 000000001337"),
                ("Animal flag", "1"),
                ("Raw", "9CA00000039F0001CB78000000"),
            ],
        )
        fields = dict(fdxb.PROTOCOL.describe_card(fdxb.pack(999, 1, 0, 0x16A)))
        self.assertEqual(fields["Animal flag"], "0")
        self.assertEqual(fields["Extended data"], "00016A")
        fields = dict(fdxb.PROTOCOL.describe_card(fdxb.pack(7, 1)))
        self.assertEqual(fields["Animal code"], "007 000000000001")
        self.assertEqual(fields["Animal flag"], "1")

    def test_client_describe_other_fields(self):
        # RUDI bit 1, start digit 2, reserved 2, user information 21 and retagging counter 5
        code = 1337 | 999 << 38 | 1 << 49 | 2 << 50 | 2 << 53 | 21 << 55 | 5 << 60
        code_bytes = code.to_bytes(8, "little")
        crc = fdxb.crc16_kermit(code_bytes).to_bytes(2, "little")
        data = code_bytes + crc + bytes([0x6A, 0x01, 0x00])
        fields = dict(fdxb.PROTOCOL.describe_card(data))
        self.assertEqual(fields["Animal code"], "999 000000001337")
        self.assertEqual(fields["Animal flag"], "0")
        for name, value in (
            ("Trailer", "00016A"),
            ("RUDI bit", "1"),
            ("Start digit", "2"),
            ("Reserved", "2"),
            ("User info", "21"),
            ("Retagging", "5"),
        ):
            self.assertEqual(fields[name], f"{value} (needs --raw)")
        self.assertEqual(self.card("--raw", fields["Raw"]), data)

    def test_client_arguments(self):
        self.assertEqual(fdxb.PROTOCOL.tag_type, 105)
        self.assertEqual(str(fdxb.PROTOCOL.tag_type), "FDX-B")
        self.assertIsNone(self.card())
        card = ("--country", "999", "--national", "1337")
        self.assertEqual(self.card(*card), bytes.fromhex(FACTORY))
        self.assertEqual(
            self.card("--country", "0", "--national", "0", "--animal", "0"),
            fdxb.pack(0, 0, 0),
        )
        # Extended data of 0 still sets the data block flag
        self.assertEqual(
            self.card(*card, "--extended", "0"), fdxb.pack(999, 1337, 1, 0)
        )
        self.assertEqual(fdxb.pack(999, 1337, 1, 0)[6], 1)
        self.assertEqual(
            self.card(*card, "--extended", "a50f3C"), fdxb.pack(999, 1337, 1, 0xA50F3C)
        )
        raw = "9CA00000039F0001CB78000000"
        # As Proxmark prints it, split the way the CLI does
        spaced = f"--raw {bytes.fromhex(raw).hex(' ')}"
        self.assertEqual(self.card(*spaced.split()), fdxb.pack(999, 1337))
        with self.assertRaisesRegex(ArgsParserError, "reverse order"):
            self.card("--raw", FACTORY)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.card(*card, "--animal", "2")
        for argv in (
            card[:2],
            card[2:],
            ("--animal", "1"),
            ("--extended", "1"),
            ("--country", "1024", "--national", "1"),
            ("--country", "-1", "--national", "1"),
            ("--country", "1", "--national", "274877906944"),
            ("--country", "1", "--national", "-1"),
            (*card, "--extended", ""),
            (*card, "--extended", "1234567"),
            (*card, "--extended", "xyz"),
            ("--raw", raw, "--country", "0"),
            ("--raw", raw, "--national", "0"),
            ("--raw", raw, "--animal", "0"),
            ("--raw", raw, "--extended", "0"),
            ("--raw", ""),
            ("--raw", raw[2:]),
            ("--raw", raw + "00"),
            ("--raw", "zz" + raw[2:]),
            ("--raw", "8" + raw[1:]),
        ):
            with self.assertRaises(ArgsParserError, msg=argv):
                self.card(*argv)

    def test_client_invalid_slot_data(self):
        for data in (FACTORY[:-2], FACTORY + "00", "38" + FACTORY[2:], ""):
            with self.assertRaises(ValueError, msg=data):
                fdxb.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        fdxb.PROTOCOL.add_card_args(parser)
        return fdxb.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
