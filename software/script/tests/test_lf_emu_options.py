#!/usr/bin/env python3
"""Host test for the LF emulation options record in lf_emu_options.c, with a fake flash."""

import unittest

from lf_host import compile_and_run

HEADERS = {
    "fds_util.h": r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer);
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer);
""",
    "tag_emulation.h": "#pragma once\n#define TAG_MAX_SLOT_NUM 8\n",
}

TEST = r"""
#include <assert.h>
#include <string.h>

#include "fds_util.h"
#include "lf_emu_options.h"

static uint8_t flash[64];
static uint16_t flash_length = 0;
static int writes = 0;
static bool write_ok = true;

bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    assert(id == 0x1002 && key == 1);
    if (flash_length == 0 || flash_length > *length) {
        *length = 0;
        return false;
    }
    memcpy(buffer, flash, flash_length);
    *length = flash_length;
    return true;
}

bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    assert(id == 0x1002 && key == 1 && length == 36);
    writes++;
    if (write_ok) {
        memcpy(flash, buffer, length);
        flash_length = length;
    }
    return write_ok;
}

static void expect(uint8_t slot, uint8_t mode, uint8_t flags, int16_t ppm) {
    const lf_emu_slot_options_t o = lf_emu_options_get(slot);
    assert(o.mode == mode && o.flags == flags && o.learned_ppm == ppm);
}

int main(void) {
    lf_emu_options_load();
    for (uint8_t slot = 0; slot < 8; slot++) {
        expect(slot, LF_EMU_MODE_DEFAULT, 0, 0);
    }
    lf_emu_options_save();
    assert(writes == 0);

    assert(lf_emu_options_set(7, (lf_emu_slot_options_t) {LF_EMU_MODE_TRIM, LF_EMU_LEARNED_VALID | LF_EMU_LATE_START, -120}));
    assert(lf_emu_options_set(0, (lf_emu_slot_options_t) {LF_EMU_MODE_AUTO, 0, 0}));
    assert(!lf_emu_options_set(8, (lf_emu_slot_options_t) {0}));
    assert(!lf_emu_options_set(1, (lf_emu_slot_options_t) {5, 0, 0}));
    assert(!lf_emu_options_set(1, (lf_emu_slot_options_t) {0, 8, 0}));
    assert(!lf_emu_options_set(1, (lf_emu_slot_options_t) {0, LF_EMU_LATE_START | LF_EMU_EARLY_START, 0}));
    assert(lf_emu_options_set(1, (lf_emu_slot_options_t) {0, LF_EMU_EARLY_START, 0}));
    assert(lf_emu_options_set(1, (lf_emu_slot_options_t) {0}));
#if defined(PROJECT_CHAMELEON_LITE)
    assert(!lf_emu_options_set(1, (lf_emu_slot_options_t) {LF_EMU_MODE_DRIVE, 0, 0}));
#else
    assert(lf_emu_options_set(1, (lf_emu_slot_options_t) {LF_EMU_MODE_DRIVE, 0, 0}));
    assert(lf_emu_options_set(1, (lf_emu_slot_options_t) {0}));
#endif
    // A failed write is tried again at the next save, and an unchanged record isn't written again
    write_ok = false;
    lf_emu_options_save();
    write_ok = true;
    lf_emu_options_save();
    lf_emu_options_save();
    assert(writes == 2);
    assert(lf_emu_options_set(0, (lf_emu_slot_options_t) {LF_EMU_MODE_AUTO, 0, 0}));
    lf_emu_options_save();
    assert(writes == 2);

    lf_emu_options_load();
    expect(7, LF_EMU_MODE_TRIM, LF_EMU_LEARNED_VALID | LF_EMU_LATE_START, -120);
    expect(0, LF_EMU_MODE_AUTO, 0, 0);
    expect(1, LF_EMU_MODE_DEFAULT, 0, 0);

    // A record from another version, a short one and one with an invalid mode give the defaults
    flash[0] = 2;
    lf_emu_options_load();
    expect(7, LF_EMU_MODE_DEFAULT, 0, 0);
    flash[0] = 1;
    flash_length = 8;
    lf_emu_options_load();
    expect(7, LF_EMU_MODE_DEFAULT, 0, 0);
    flash_length = 36;
    flash[4] = 9;
    lf_emu_options_load();
    expect(7, LF_EMU_MODE_DEFAULT, 0, 0);
    return 0;
}
"""


class TestLfEmuOptions(unittest.TestCase):
    def test_record(self):
        for device in ("ULTRA", "LITE"):
            with self.subTest(device=device):
                compile_and_run(
                    TEST,
                    sources=("lf_emu_options.c",),
                    cflags=(f"-DPROJECT_CHAMELEON_{device}",),
                    headers=HEADERS,
                )


if __name__ == "__main__":
    unittest.main()
