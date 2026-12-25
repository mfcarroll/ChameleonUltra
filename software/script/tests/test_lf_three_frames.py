#!/usr/bin/env python3
"""Host test: each type that a shared reader takes sets three_frames if its checks can miss one wrong bit."""

import unittest

from lf_host import REGISTRY_SOURCES, compile_and_run

# Prints "<type number> <three_frames> <wrong bits that gave another card>" for each ASK and FSK type with a decoder
ONE_WRONG_BIT = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "protocols/protocols.h"
#include "utils/lf_bits.h"

int main(void) {
    const protocol *p;
    for (uint8_t t = 0; (p = lf_protocol_at(t)) != NULL; t++) {
        // The PSK reader waits for three equal frames for every type
        if (p->decode == NULL || p->mod.modulation == LF_MODULATION_PSK) {
            continue;
        }
        unsigned missed = 0;
        int cards = 0;
        // Few random cards of some types are valid
        for (int i = 0; cards < 50; i++) {
            assert(i < 20000000);
            uint8_t data[LF_PROTOCOL_DATA_MAX] = {0};
            uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
            uint8_t back[LF_PROTOCOL_DATA_MAX] = {0};
            // The factory card with a few other bits
            memcpy(data, p->factory_data, p->data_size);
            for (int flips = i % 8; flips > 0; flips--) {
                data[(size_t)rand() % p->data_size] ^= (uint8_t)(1 << (rand() % 8));
            }
            if (!p->encode(data, frame) || !p->decode(frame, back) || memcmp(back, data, p->data_size) != 0) {
                continue;
            }
            cards++;
            for (uint16_t bit = 0; bit < p->mod.frame_bits; bit++) {
                lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
                missed += p->decode(frame, back) && memcmp(back, data, p->data_size) != 0;
                lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
            }
        }
        printf("%d %d %u\n", p->tag_type, p->three_frames, missed);
    }
    return 0;
}
"""


class TestThreeFrames(unittest.TestCase):
    def test_types_with_a_weak_check_set_three_frames(self):
        cflags = (
            "-Wno-unused-parameter",
            "-Wno-sign-compare",
            "-fsanitize=address,undefined",
        )
        lines = compile_and_run(
            ONE_WRONG_BIT, sources=REGISTRY_SOURCES, cflags=cflags
        ).splitlines()
        self.assertGreaterEqual(len(lines), 20)
        for line in lines:
            tag_type, three_frames, missed = map(int, line.split())
            with self.subTest(tag_type=tag_type, missed=missed):
                self.assertEqual(missed > 0, bool(three_frames))


if __name__ == "__main__":
    unittest.main()
