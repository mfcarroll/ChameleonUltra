#!/usr/bin/env python3
"""
Host tests for lf_emu_log.c, the test build's record of visits to a reader, called by the real lf_emu_trim.c.
"""

import unittest

from lf_host import compile_and_run
from test_lf_emu_trim import HEADERS

PROGRAM = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "fds_util.h"
#include "lf_carrier_look.h"
#include "lf_emu_log.h"
#include "lf_emu_options.h"
#include "lf_emu_trim.h"
#include "protocols/protocols.h"

bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return false;
}
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return true;
}
static uint32_t now;
uint32_t lf_emu_log_now_ms(void) { return now; }
static bool answers = true;
bool lf_carrier_find_crest(int32_t ppm10) { (void)ppm10; return true; }
bool lf_carrier_look(lf_carrier_result_t *r) {
    *r = (lf_carrier_result_t) {.ppm10 = 20700, .ripple = 700, .status = answers ? LF_CARRIER_OK : LF_CARRIER_NO_LINE};
    return true;
}
bool lf_carrier_check(int32_t ppm10, bool *differs) { (void)ppm10; *differs = false; return true; }

static const lf_modulation_t HID = {.modulation = LF_MODULATION_FSK, .bit_cycles = 50, .frame_bits = 96};
static void load(uint8_t slot, uint8_t mode, uint8_t flags) {
    lf_emu_plan_t plan;
    assert(lf_emu_options_set(slot, (lf_emu_slot_options_t) {mode, flags, 0}));
    lf_emu_trim_on_load(slot, 0, mode == LF_EMU_MODE_STOCK ? NULL : &HID, &plan);
}

// The reader is on for `on` ms of every `period`, for `ms`. The card's player, as lf_tag_em.c: a stock turn ends with the
// field, and a driven one sees the field only when it stops.
static void visit(int on, int period, int ms) {
    lf_emu_plan_t plan;
    const uint32_t start = now, end = now + ms;
#define FIELD(t) ((t) < end && (t - start) % period < (uint32_t)on)
    bool in_field = false;
    uint32_t since_check = 0;
    for (; now < end + 2500; now += 50) {
        if (!in_field) {
            if (!FIELD(now)) {
                // the next pulse can start between two ticks
                uint32_t t = now;
                while (t < now + 50 && !FIELD(t)) t++;
                if (t == now + 50) continue;
                now = t;
            }
            lf_emu_trim_on_field(&plan);
            in_field = true;
            since_check = 0;
            continue;
        }
        since_check += 50;
        const bool drives = lf_emu_trim_drives();
        const bool over = lf_emu_trim_turn_over(50, !drives && FIELD(now)) || (drives && since_check >= 2000);
        if ((!drives && !FIELD(now)) || over) {
            since_check = 0;
            if (FIELD(now)) {
                lf_emu_trim_on_burst_end(&plan);
            } else {
                lf_emu_trim_on_field_lost();
                in_field = false;
            }
        }
    }
    assert(!in_field);
}

int main(void) {
    lf_emu_visit_t v[LF_EMU_LOG_VISITS];
    uint16_t total;
    assert(lf_emu_log_get(0, v, &total) == 0 && total == 0);

    // The printer: 126 ms on, 190 off, 10 s a visit, 5 s apart
    static const struct { uint8_t mode, flags; const char *name; } slots[] = {
        {LF_EMU_MODE_DRIVE, 0, "drive"}, {LF_EMU_MODE_AUTO, 0x80, "auto, carry-over"},
        {LF_EMU_MODE_AUTO, 0, "auto"}, {LF_EMU_MODE_STOCK, 0, "stock"},
    };
    for (int s = 0; s < 4; s++) {
        load(s, slots[s].mode, slots[s].flags);
        for (int i = 0; i < 3; i++) {
            visit(126, 316, 10000);
            now += 5000;
        }
        assert(lf_emu_log_get(s, v, &total) == 3 && total == 3);
        printf("%-17s fields %3d stock %2d drive %2d longest %4d all %5d of %5d ms, %d ppm\n", slots[s].name, v[1].fields,
               v[1].stock_turns, v[1].drive_turns, v[1].longest_drive_ms, v[1].drive_ms, v[1].ms, v[1].drive_ppm);
        assert(v[0].gap_ds == (s == 0 ? LF_EMU_LOG_AFTER_START : v[0].gap_ds) && v[1].gap_ds >= 50 && v[1].gap_ds < 80);
        assert(v[0].mode == slots[s].mode && (v[0].flags & 0x80) == slots[s].flags);
        assert(v[1].ms > 9000 && v[1].ms < 12600);
        assert((v[1].drive_turns > 0) == (s != 3) && (v[1].stock_turns > 0) == (s != 0));
        if (s != 3) {
            assert(!(v[0].flags & LF_EMU_LEARNED_VALID) && v[0].learned_ppm == 0);
            assert((v[2].flags & LF_EMU_LEARNED_VALID) && v[2].learned_ppm == 2070);
            assert(v[1].drive_ppm == 2070 && v[1].look_ppm == 2070 && v[1].ripple == 700 && v[1].looks && !v[1].refused);
        }
        assert(v[1].longest_drive_ms <= v[1].drive_ms && v[1].drive_ms <= v[1].ms);
    }
    // Another slot's visits stay
    assert(lf_emu_log_get(0, v, &total) == 3);

    // No answer: the turns stay stock, and the log says so
    answers = false;
    load(4, LF_EMU_MODE_AUTO, 0x80);
    visit(126, 316, 3000);
    assert(lf_emu_log_get(4, v, &total) == 1 && v[0].drive_turns == 0 && v[0].looks == v[0].refused && v[0].looks > 0);

    // The ring keeps the last visits, oldest first
    answers = true;
    load(5, LF_EMU_MODE_STOCK, 0);
    for (int i = 0; i < 30; i++) {
        visit(100, 100, 1000 + 100 * i);
    }
    assert(lf_emu_log_get(5, v, &total) == LF_EMU_LOG_VISITS && total == 30);
    for (int i = 1; i < LF_EMU_LOG_VISITS; i++) {
        assert(v[i].ms > v[i - 1].ms);
    }
    // and does so across the counter's end
    for (int i = 0; i < 70000; i++) {
        lf_emu_log_field(5, 0, 0, (int16_t)(i % 1000));
        lf_emu_log_field_lost();
        now += 2000;
    }
    assert(lf_emu_log_get(5, v, &total) == LF_EMU_LOG_VISITS);
    for (int i = 0; i < LF_EMU_LOG_VISITS; i++) {
        assert(v[i].learned_ppm == 999 - (LF_EMU_LOG_VISITS - 1) + i);
    }
    lf_emu_log_clear();
    assert(lf_emu_log_get(0, v, &total) == 0 && lf_emu_log_get(5, v, &total) == 0 && total == 0);
    assert(lf_emu_log_get(8, v, &total) == 0);
    return 0;
}
"""


class TestLfEmuLog(unittest.TestCase):
    def test_visits(self):
        out = compile_and_run(
            PROGRAM,
            sources=("lf_emu_trim.c", "lf_emu_options.c", "lf_emu_log.c"),
            cflags=(
                "-DPROJECT_CHAMELEON_ULTRA",
                "-DLF_EMU_LOG",
                "-Wno-attributes",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ),
            headers=HEADERS,
        )
        if __name__ == "__main__":
            print(out)


if __name__ == "__main__":
    unittest.main()
