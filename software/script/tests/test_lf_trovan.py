#!/usr/bin/env python3
"""Host tests for the Trovan codec and its client module."""

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chameleon_utils import ArgsParserError
from lf_host import compile_and_run
from lf_protocols import trovan

# Made-up IDs, and the T5577 blocks 1 and 2 that Proxmark's encoder gives for them
VECTORS = [
    ("0000000000", "80EEEEEEEEEEEEE1"),
    ("0000000001", "80EEEEEEEEEEEED2"),
    ("0012345678", "80EEEBBD4E48D1E8"),
    ("0123456789", "80EE778BDB282DD2"),
    ("5555555555", "804B4B4B4B4B4B4B"),
    ("2AAAAAAAAA", "80B4B4B4B4B4B4B4"),
    ("7FFFFFFFFF", "801111111111111E"),
]

CODEC = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

extern const protocol trovan;

static void from_hex(const char *hex, uint8_t *out, size_t size) {
    for (size_t i = 0; i < size; i++) {
        unsigned value;
        assert(sscanf(hex + 2 * i, "%2x", &value) == 1);
        out[i] = (uint8_t)value;
    }
}

int main(int argc, char **argv) {
    const lf_modulation_t *mod = &trovan.mod;
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[5] = {0x80};
    uint8_t back[5];
    uint8_t untouched[5];
    memset(untouched, 0xA5, sizeof(untouched));

    assert(trovan.tag_type == 321 && trovan.data_size == 5 && trovan.t55xx_block0 == 0x60042040);
    assert(mod->modulation == LF_MODULATION_PSK && mod->coding == LF_PSK_2 && mod->flags == LF_MODF_TWICE);
    assert(mod->bit_cycles == 16 && mod->sub_div_0 == 2 && mod->frame_bits == 64);
    assert(memcmp(trovan.factory_data, "\x00\x12\x34\x56\x78", 5) == 0);
    // An ID has 39 bits
    assert(!trovan.encode(data, frame));

    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t expected[LF_FRAME_MAX_BYTES] = {0};
        from_hex(argv[arg], data, sizeof(data));
        from_hex(argv[arg + 1], expected, 8);
        memset(frame, 0, sizeof(frame));
        assert(trovan.encode(data, frame));
        assert(memcmp(frame, expected, sizeof(frame)) == 0);
        assert(trovan.decode(frame, back));
        assert(memcmp(back, data, sizeof(data)) == 0);

        // The sync and the parities catch every error of one or two bits
        for (uint16_t a = 0; a < 64; a++) {
            for (uint16_t b = a; b < 64; b++) {
                memcpy(back, untouched, sizeof(back));
                lf_bit_set(frame, a, !lf_bit_get(frame, a));
                if (b != a) {
                    lf_bit_set(frame, b, !lf_bit_get(frame, b));
                }
                assert(!trovan.decode(frame, back));
                assert(memcmp(back, untouched, sizeof(back)) == 0);
                lf_bit_set(frame, a, !lf_bit_get(frame, a));
                if (b != a) {
                    lf_bit_set(frame, b, !lf_bit_get(frame, b));
                }
            }
        }

        // Only one start position and polarity decodes
        for (uint16_t start = 0; start < 64; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
                for (uint16_t bit = 0; bit < 64; bit++) {
                    lf_bit_set(turned, bit, lf_bit_get(frame, (start + bit) % 64) != inverted);
                }
                assert(trovan.decode(turned, back) == (start == 0 && !inverted));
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

extern const protocol trovan;

static uint32_t hex_word(const char *hex) {
    unsigned value;
    assert(sscanf(hex, "%8x", &value) == 1);
    return value;
}

int main(int argc, char **argv) {
    const uint16_t bits = trovan.mod.frame_bits;
    const uint16_t copies = trovan.mod.flags & LF_MODF_TWICE ? 2 : 1;
    assert(argc > 2);
    for (int arg = 1; arg + 1 < argc; arg += 2) {
        uint8_t data[5];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        for (size_t i = 0; i < sizeof(data); i++) {
            unsigned value;
            assert(sscanf(argv[arg] + 2 * i, "%2x", &value) == 1);
            data[i] = (uint8_t)value;
        }

        uint32_t blocks[8] = {0};
        assert(lf_protocol_t55xx_blocks(&trovan, data, blocks) == bits / 32 + 1);
        assert(blocks[0] == 0x60042040);
        for (uint16_t i = 0; i < bits / 32; i++) {
            assert(blocks[1 + i] == hex_word(argv[arg + 1] + 8 * i));
            lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
        }

        uint8_t ticks = 0;
        const nrf_pwm_sequence_t *seq = lf_protocol_load(&trovan, data, &ticks);
        assert(seq != NULL && ticks == 8);
        const lf_wave_t w = {
            .v = seq->values.p_wave_form, .n = seq->length / 4, .repeats = seq->repeats, .ticks_per_cycle = ticks,
        };
        // One entry per bit, and 16 carrier cycles per bit at 8 ticks per cycle
        assert(w.n == bits * copies);
        assert(lf_host_wave_ticks(&w) == (uint32_t)bits * copies * 16 * 8);
        assert(lf_host_wave_matches(&trovan.mod, &w, frame));

        // Two frames' worth of the repeating card, from every start position and in both polarities
        for (uint16_t start = 0; start < bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
                uint8_t back[5] = {0};
                for (uint16_t i = 0; i < 2 * bits; i++) {
                    lf_bit_set(window, i, lf_bit_get(frame, (start + i) % bits) != inverted);
                }
                assert(lf_protocol_search(&trovan, window, 2 * bits, back));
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


class TestTrovan(unittest.TestCase):
    def test_codec(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(CODEC, sources=["protocols/thin/trovan.c"], args=args)

    def test_air_and_t5577(self):
        args = [value for vector in VECTORS for value in vector]
        compile_and_run(
            AIR, sources=[*AIR_SOURCES, "protocols/thin/trovan.c"], args=args
        )

    def test_client_card(self):
        self.assertEqual(trovan.PROTOCOL.tag_type, 321)
        self.assertEqual(str(trovan.PROTOCOL.tag_type), "Trovan")
        self.assertEqual(trovan.PROTOCOL.name, "trovan")
        self.assertIsNone(self.card())
        for animal_id, _ in VECTORS:
            self.assertEqual(self.card("--id", animal_id), bytes.fromhex(animal_id))
        card = self.card("--id", "01-2345-6789")
        self.assertEqual(card, bytes.fromhex("0123456789"))
        self.assertEqual(
            trovan.PROTOCOL.describe_card(card), [("Animal ID", "01-2345-6789")]
        )

        # With spaces, split the way the CLI does
        card = self.card(*"--id 7f ffff ffff".split())
        assert card is not None
        self.assertEqual(
            trovan.PROTOCOL.describe_card(card), [("Animal ID", "7F-FFFF-FFFF")]
        )

    def test_client_refuses(self):
        for animal_id in (
            "",
            "123456789",
            "00123456789",
            "00-1234-567",
            "0x12345678",
            "001234567G",
            "8000000000",
        ):
            with self.assertRaises(ArgsParserError, msg=animal_id):
                self.card("--id", animal_id)

    def test_client_invalid_slot_data(self):
        for data in ("8012345678", "00123456"):
            with self.assertRaises(ValueError, msg=data):
                trovan.PROTOCOL.describe_card(bytes.fromhex(data))

    @staticmethod
    def card(*argv):
        parser = argparse.ArgumentParser()
        trovan.PROTOCOL.add_card_args(parser)
        return trovan.PROTOCOL.card_from_args(parser.parse_args(argv))


if __name__ == "__main__":
    unittest.main()
