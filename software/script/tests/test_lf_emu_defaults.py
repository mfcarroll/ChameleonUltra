#!/usr/bin/env python3
"""Host test: how each LF type plays in a slot whose options nobody has set."""

import unittest

from lf_host import REGISTRY_SOURCES, compile_and_run

EMU_FLAGS = r"""
#include <stdio.h>

#include "protocols/protocols.h"

int main(void) {
    const protocol *p;
    for (uint8_t i = 0; (p = lf_protocol_at(i)) != NULL; i++) {
        printf("%d %d\n", p->tag_type, p->emu_flags);
    }
    return 0;
}
"""

# The types that don't play stock: LF_EMU_DRIVE | LF_EMU_LATE for HID Prox
NOT_STOCK = {200: 0x02 | 0x08}


class TestEmuDefaults(unittest.TestCase):
    def test_only_hid_prox_does_not_play_stock(self):
        lines = compile_and_run(
            EMU_FLAGS,
            sources=REGISTRY_SOURCES,
            cflags=("-Wno-unused-parameter", "-Wno-sign-compare"),
        ).splitlines()
        flags = dict(map(int, line.split()) for line in lines)
        # ioProx and Paradox are FSK types like HID Prox
        self.assertLessEqual({200, 201, 203}, flags.keys())
        self.assertEqual(NOT_STOCK, {k: v for k, v in flags.items() if v != 0})


if __name__ == "__main__":
    unittest.main()
