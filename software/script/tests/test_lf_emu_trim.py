#!/usr/bin/env python3
"""
Host tests for lf_emu_trim.c, the policy that trims a card to its reader, with the real options record.

The first program scripts every look. The second one gives looks the error that the estimator had in its own test, and
measures how far off the trim is.
"""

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

PRELUDE = r"""
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include "fds_util.h"
#include "lf_carrier_look.h"
#include "lf_emu_options.h"
#include "lf_emu_trim.h"
#include "protocols/protocols.h"

#define SLOT 7
static int writes;
bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return false;
}
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    writes++;
    return true;
}

static const lf_modulation_t PSK = {.modulation = LF_MODULATION_PSK};
static int looks;
// Where the crest search looked, and whether it finds one
static int crests;
static int32_t crest_ppm10;
static bool crest_found = true;
bool lf_carrier_find_crest(int32_t ppm10) {
    crests++;
    crest_ppm10 = ppm10;
    return crest_found;
}
static int32_t playing;
static bool trimmed;

static void load(uint8_t emu_flags, const lf_modulation_t *mod) {
    lf_emu_plan_t plan;
    trimmed = lf_emu_trim_on_load(SLOT, emu_flags, mod, &plan);
    playing = trimmed ? plan.trim_ppm10 : 0;
}
static void options(uint8_t mode, bool learned, int16_t ppm) {
    assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {mode, learned ? LF_EMU_LEARNED_VALID : 0, ppm}));
}
static bool learned(int16_t *ppm) {
    const lf_emu_slot_options_t o = lf_emu_options_get(SLOT);
    *ppm = o.learned_ppm;
    return o.flags & LF_EMU_LEARNED_VALID;
}
static void field_on(void) {
    lf_emu_plan_t plan;
    if (lf_emu_trim_on_field(&plan)) {
        assert(plan.trim_ppm10 != playing);
        playing = plan.trim_ppm10;
    }
}
static void burst_end(void) {
    lf_emu_plan_t plan;
    if (lf_emu_trim_on_burst_end(&plan)) {
        assert(plan.trim_ppm10 != playing);
        playing = plan.trim_ppm10;
    }
}
"""

SCRIPTED = r"""
#if defined(PROJECT_CHAMELEON_LITE)
#define DRIVES false
#else
#define DRIVES true
#endif
static int checks;
static const lf_modulation_t ASK = {.modulation = LF_MODULATION_ASK};
static const lf_modulation_t FSK = {.modulation = LF_MODULATION_FSK};
// The reader in the field, and what the measurement makes of it
static double reader;
static uint16_t ripple = 1700;
static uint8_t status = LF_CARRIER_OK;
static bool adc_free = true;

bool lf_carrier_look(lf_carrier_result_t *r) {
    looks++;
    *r = (lf_carrier_result_t) {.ppm10 = (int32_t)lround(reader * 10), .ripple = ripple, .status = status};
    return adc_free;
}
bool lf_carrier_check(int32_t learned_ppm10, bool *differs) {
    checks++;
    *differs = fabs(reader - learned_ppm10 / 10.0) > 75;
    return adc_free;
}

// A field that lasts `ms`. The card first checks for it after a burst of 500 ms.
static void field(double ppm, int ms) {
    reader = ppm;
    field_on();
    for (int t = 500; t <= ms; t += 500) {
        burst_end();
    }
    lf_emu_trim_on_field_lost();
}
static void reset(uint8_t mode, bool is_learned, int16_t ppm, const lf_modulation_t *mod) {
    looks = checks = 0;
    ripple = 1700;
    status = LF_CARRIER_OK;
    adc_free = true;
    options(mode, is_learned, ppm);
    lf_emu_options_save();
    writes = 0;
    load(0, mod);
}

// LF_EMU_MODE_AUTO. HID Prox: a frame of 38.4 ms
static const lf_modulation_t HID = {.modulation = LF_MODULATION_FSK, .bit_cycles = 50, .frame_bits = 96};
// Plays the turn to its end, in the watch's ticks of 50 ms, and returns the ms
static int play_turn(void) {
    int ms = 50;
    while (!lf_emu_trim_turn_over(50, !lf_emu_trim_drives())) {
        ms += 50;
        assert(ms < 5000);
    }
    return ms;
}

static void turns(void) {
    lf_emu_trim_status_t s;
    static const lf_modulation_t *const others[] = {&ASK, &PSK};
    for (int i = 0; i < 2; i++) {
        reset(LF_EMU_MODE_AUTO, true, 36, others[i]);
        assert(!trimmed && !lf_emu_trim_takes_turns() && !lf_emu_trim_turn_over(1000, true));
    }
    reset(LF_EMU_MODE_AUTO, false, 0, &HID);
    lf_emu_trim_status(&s);
    assert(trimmed == DRIVES && lf_emu_trim_takes_turns() == DRIVES);
    assert(s.mode == (DRIVES ? LF_EMU_MODE_AUTO : LF_EMU_MODE_STOCK) && !s.had_stock && !s.had_drive);
    if (!DRIVES) {
        field(-72, 5000);
        assert(looks == 0 && !lf_emu_trim_drives());
        return;
    }
    // The type's flag does the same
    reset(LF_EMU_MODE_DEFAULT, false, 0, &HID);
    load(LF_EMU_AUTO, &HID);
    assert(trimmed && lf_emu_trim_takes_turns());

    // A reader that holds its field. Stock goes first, at once, without a look or a trim. A look comes before each driven
    // turn. From the second look on, stock plays with the trim too. The turns grow. The player adds the rest of the last two
    // frames.
    reset(LF_EMU_MODE_AUTO, false, 0, &HID);
    reader = -72;
    field_on();
    static const int lengths[] = {150, 600, 300, 600, 600, 1250, 600, 1900, 600, 1900};
    for (int i = 0; i < 10; i++) {
        const bool drive = i % 2;
        uint8_t offset;
        lf_emu_trim_status(&s);
        assert(lf_emu_trim_drives() == drive && s.drives == drive && s.had_stock && s.had_drive == (i > 0));
        assert(playing == (drive || i >= 4 ? -720 : 0) && looks == (i + 1) / 2 && checks == 0);
        assert(lf_emu_trim_on_burst(&offset) == drive && !lf_emu_trim_burst_passed());
        // A check of the field within the turn doesn't end it
        burst_end();
        assert(lf_emu_trim_drives() == drive);
        const int ms = play_turn();
        if (ms != lengths[i]) printf("turn %d: %d ms\n", i, ms), fflush(stdout);
        assert(ms == lengths[i]);
        burst_end();
    }
    lf_emu_trim_on_field_lost();
    int16_t ppm;
    assert(learned(&ppm) && ppm == -72);

    // A reader that pulses: the turns pass from field to field. The drive's only grow with LF_EMU_AUTO_CARRY. A field in
    // which the watch saw nothing, such as an idle poll, doesn't use up the stock turn.
    reset(LF_EMU_MODE_AUTO, false, 0, &HID);
    static const int grown[] = {600, 600, 1250, 1900, 1900};
    for (int i = 0; i < 5; i++) {
        for (int poll = 0; poll < 3; poll++) {
            field_on();
            assert(!lf_emu_trim_drives());
            assert(!lf_emu_trim_turn_over(50, poll == 2));
            lf_emu_trim_on_field_lost();
        }
        field_on();
        lf_emu_trim_status(&s);
        assert(lf_emu_trim_drives() && s.had_drive && !s.had_stock && playing == -720);
        assert(play_turn() == (LF_EMU_AUTO_CARRY ? grown[i] : 600));
        lf_emu_trim_on_field_lost();
        lf_emu_trim_status(&s);
        assert(s.drives && s.had_drive && !s.had_stock);  // of the last field
    }
    // After a quiet time, a short stock turn again
    field_on();
    lf_emu_trim_turn_over(50, true);
    lf_emu_trim_on_field_lost();
    lf_emu_trim_on_quiet();
    field_on();
    assert(!lf_emu_trim_drives() && play_turn() == 150);
    lf_emu_trim_on_field_lost();

    // A known reader: the first look of a field is enough for the trim in the stock turn after it. The next field needs its
    // own look. Another reader's look doesn't confirm the known one.
    for (int other = 0; other < 2; other++) {
        reset(LF_EMU_MODE_AUTO, true, -72, &HID);
        reader = other ? -900 : -72;
        field_on();
        assert(playing == 0);
        play_turn();
        burst_end();
        assert(lf_emu_trim_drives() && playing == (other ? -9000 : -720));
        play_turn();
        burst_end();
        assert(!lf_emu_trim_drives() && playing == (other ? 0 : -720));
        lf_emu_trim_on_field_lost();
        lf_emu_trim_on_quiet();
        field_on();
        assert(!lf_emu_trim_drives() && playing == 0);
        lf_emu_trim_on_field_lost();
    }

    // Without an answer the slot drives only at a reader that it knows
    for (int known = 0; known < 2; known++) {
        reset(LF_EMU_MODE_AUTO, known, known ? 36 : 0, &HID);
        reader = -72;
        status = LF_CARRIER_NO_LINE;
        field_on();
        for (int i = 0; i < 3; i++) {
            play_turn();
            burst_end();
            assert(lf_emu_trim_drives() == (known && i % 2 == 0) && playing == (known && i % 2 == 0 ? 360 : 0));
        }
        // The first answer starts the drive, in the next turn that can have it
        if (known) {
            play_turn();
            burst_end();
        }
        play_turn();
        status = LF_CARRIER_OK;
        burst_end();
        assert(lf_emu_trim_drives() && playing == -720);
    }
    // A reader known only from a weak look in this field
    reset(LF_EMU_MODE_AUTO, false, 0, &HID);
    ripple = 300;
    reader = -300;
    field_on();
    for (int i = 0; i < 3; i++) {
        play_turn();
        burst_end();
        assert(playing == (i % 2 ? 0 : -3000));
        if (i == 0) status = LF_CARRIER_NO_LINE;
    }
    // The slot's late start counts for the stock turn
    reset(LF_EMU_MODE_AUTO, false, 0, &HID);
    assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {LF_EMU_MODE_AUTO, LF_EMU_LATE_START, 0}));
    load(0, &HID);
    field_on();
    assert(lf_emu_trim_start_wait_us() == 2100);
}

int main(void) {
    turns();
    int16_t ppm;
    lf_emu_trim_status_t s;
    lf_emu_options_load();

    // Which slots play trimmed. The slot's mode wins over the type's flag.
    static const struct {
        uint8_t mode, emu_flags;
        bool trimmed;
    } modes[] = {
        {LF_EMU_MODE_DEFAULT, 0, false}, {LF_EMU_MODE_DEFAULT, LF_EMU_TRIM, true},
        {LF_EMU_MODE_STOCK, LF_EMU_TRIM, false}, {LF_EMU_MODE_TRIM, 0, true},
        // A PSK card can't take turns, so it plays as stock
        {LF_EMU_MODE_DEFAULT, LF_EMU_AUTO, false}, {LF_EMU_MODE_AUTO, LF_EMU_TRIM, false},
    };
    for (size_t i = 0; i < sizeof(modes) / sizeof(modes[0]); i++) {
        options(modes[i].mode, true, 36);
        load(modes[i].emu_flags, &PSK);
        assert(trimmed == modes[i].trimmed && playing == (trimmed ? 360 : 0));
        lf_emu_trim_status(&s);
        assert(s.mode == (trimmed ? LF_EMU_MODE_TRIM : LF_EMU_MODE_STOCK));
    }
    for (uint8_t mode = 0; mode <= 5; mode++) {
        assert(lf_emu_mode_supported(mode) == (mode <= LF_EMU_MODE_AUTO && (DRIVES || mode != LF_EMU_MODE_DRIVE)));
    }

    // Stock never measures. Neither do a type without a description and a 134.2 kHz card, whatever the mode.
    const lf_modulation_t fdx_b = {.modulation = LF_MODULATION_ASK, .flags = LF_MODF_CARRIER_134};
    reset(LF_EMU_MODE_STOCK, false, 0, &PSK);
    field(-108.6, 20000);
    reset(LF_EMU_MODE_TRIM, false, 0, NULL);
    field(-108.6, 20000);
    reset(LF_EMU_MODE_TRIM, false, 0, &fdx_b);
    field(-108.6, 20000);
    assert(looks == 0 && checks == 0 && playing == 0 && !learned(&ppm));

    // PSK measures before its first frame, whatever is stored
    reset(LF_EMU_MODE_TRIM, true, 36, &PSK);
    reader = -72;
    field_on();
    assert(looks == 1 && checks == 0 && playing == -720);
    // One look isn't stored. The second one agrees, and the card stops measuring.
    lf_emu_trim_on_field_lost();
    assert(learned(&ppm) && ppm == 36);
    field(-72, 20000);
    assert(looks == 2 && playing == -720 && learned(&ppm) && ppm == -72);
    // Flash is written at the save only, and once
    assert(writes == 0);
    lf_emu_options_save();
    lf_emu_options_save();
    assert(writes == 1);
    for (int i = 0; i < 50; i++) {
        field(-72 + i % 3, 400);
    }
    lf_emu_options_save();
    assert(writes == 1 && learned(&ppm) && ppm == -72);
    // A new load starts from the stored value
    load(0, &PSK);
    assert(trimmed && playing == -720);

    // Within one field, the second look is at the first burst's end
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    field(-72, 499);
    assert(looks == 1 && !learned(&ppm));
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    field(-72, 500);
    assert(looks == 2 && learned(&ppm) && ppm == -72);

    // A refused look, or no SAADC: the stored value, or no trim
    for (int refusal = 0; refusal < 5; refusal++) {
        for (int have = 0; have < 2; have++) {
            reset(LF_EMU_MODE_TRIM, have, have ? 36 : 0, &PSK);
            status = refusal;
            adc_free = refusal != LF_CARRIER_OK;
            field(-72, 400);
            assert(looks == 1 && playing == (have ? 360 : 0) && learned(&ppm) == have && ppm == (have ? 36 : 0));
        }
    }
    // It tries again after each of the first 8 bursts, then after every tenth, and takes the first good answer
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    status = LF_CARRIER_NO_LINE;
    field(-72, 4000);
    assert(looks == 9);
    field(-72, 20000);
    assert(looks == 9 + 9 + 4);
    lf_emu_trim_status(&s);
    assert(s.fields == 2 && s.looks == 22 && s.refused == 22);
    field_on();
    status = LF_CARRIER_OK;
    burst_end();
    assert(playing == -720);

    // Two readers 2000 ppm apart in turn: every field plays its own reader, for every modulation
    const lf_modulation_t *const kinds[] = {&PSK, &FSK, &ASK};
    for (size_t k = 0; k < 3; k++) {
        reset(LF_EMU_MODE_TRIM, true, 36, kinds[k]);
        for (int i = 0; i < 40; i++) {
            field(i % 2 ? 2036 : 36, 100);
            assert(playing == (i % 2 ? 20360 : 360));
        }
    }

    // ASK and FSK play a learned reader after the short check, and only measure another one
    reset(LF_EMU_MODE_TRIM, true, 36, &FSK);
    for (int i = 0; i < 20; i++) {
        field(36, 50 + 5 * i);  // pulses
    }
    assert(looks == 0 && checks == 20 && playing == 360);
    field(10400, 87);
    assert(looks == 1 && checks == 21 && playing == 104000);
    // One look doesn't make a reader known. The next field looks again and confirms it, and the one after that checks.
    assert(learned(&ppm) && ppm == 36);
    field(10400, 87);
    lf_emu_trim_status(&s);
    assert(looks == 2 && checks == 21 && s.differed == 1 && learned(&ppm) && ppm == 10400);
    field(10400, 87);
    assert(looks == 2 && checks == 22 && playing == 104000);
    // The check can't run: the learned reader
    adc_free = false;
    field(36, 87);
    assert(looks == 2 && playing == 104000);

    // A PSK card in pulses learns from field to field
    for (int ms = 50; ms <= 160; ms += 10) {
        reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
        field(-72, ms);
        field(-72, ms);
        assert(looks == 2 && playing == -720 && learned(&ppm) && ppm == -72);
    }

    // A weak look plays in its field and is never stored, however many there are
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    ripple = 399;
    for (int i = 0; i < 30; i++) {
        field(-300, 5000);
        assert(playing == -3000 && !learned(&ppm));
    }
    reset(LF_EMU_MODE_TRIM, true, 36, &PSK);
    ripple = 100;
    field(-300, 5000);
    assert(playing == -3000 && learned(&ppm) && ppm == 36);
    // If it agrees with the learned reader, the learned value counts for more. The trim then stays the same, since a
    // change of less than 1 ppm isn't worth a render.
    field(66, 400);
    assert(playing == 360);
    // Weak looks close to the learned reader don't end the measuring, since it could be another reader
    reset(LF_EMU_MODE_TRIM, true, 36, &PSK);
    ripple = 100;
    field(66, 4000);
    assert(looks == 9);
    // A ripple of 400 is stored, but takes seven looks to be good enough
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    ripple = 400;
    field(-300, 5 * 500);
    assert(looks == 6 && !learned(&ppm));
    field(-300, 400);
    assert(looks == 7 && learned(&ppm) && ppm == -300);

    // Every PSK burst starts at a phase, at the frequency that plays. The two offsets alternate, in a field and from field
    // to field, and are a quarter of a carrier cycle (32 ticks) apart.
    uint8_t offset, last = 0;
    reset(LF_EMU_MODE_TRIM, true, 36, &PSK);
    crests = 0;
    for (int f = 0; f < 6; f++) {
        reader = f < 3 ? 36 : -72;
        field_on();
        for (int b = 0; b <= f; b++) {
            assert(lf_emu_trim_on_burst(&offset) && crest_ppm10 == playing);
            assert(last == 0 || abs(offset - last) == 32);
            last = offset;
            burst_end();
        }
        lf_emu_trim_on_field_lost();
    }
    assert(crests == 21);
    // Without a crest, the burst starts at once
    crest_found = false;
    assert(!lf_emu_trim_on_burst(&offset) && crests == 22);
    crest_found = true;
    // Stock doesn't search, and neither do ASK and FSK
    reset(LF_EMU_MODE_STOCK, false, 0, &PSK);
    field_on();
    assert(!lf_emu_trim_on_burst(&offset));
    for (size_t k = 1; k < 3; k++) {
        reset(LF_EMU_MODE_TRIM, false, 0, kinds[k]);
        field_on();
        assert(!lf_emu_trim_on_burst(&offset));
    }
    assert(crests == 22);

    // A wrong first look: the next one replaces it, and the wrong one is never stored
    reset(LF_EMU_MODE_TRIM, true, -19, &PSK);
    reader = 30;
    field_on();
    assert(playing == 300);
    reader = -19;
    burst_end();
    assert(playing == -190);
    lf_emu_trim_on_field_lost();
    assert(learned(&ppm) && ppm == -19);

    // The drive. Only an FSK card has it, and only from the first measurement of a field that gives the reader.
    for (size_t k = 0; DRIVES && k < 3; k++) {
        reset(LF_EMU_MODE_DRIVE, false, 0, kinds[k]);
        lf_emu_trim_status(&s);
        assert(trimmed && s.mode == (kinds[k] == &FSK ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_TRIM));
        assert(!lf_emu_trim_drives());
        field_on();
        assert(lf_emu_trim_drives() == (kinds[k] == &FSK) && lf_emu_trim_phased() == (kinds[k] == &PSK));
    }
    // The type's flag does the same for a slot in the default mode. A Lite ignores it.
    reset(LF_EMU_MODE_DEFAULT, false, 0, &FSK);
    load(LF_EMU_DRIVE, &FSK);
    lf_emu_trim_status(&s);
    assert(trimmed == DRIVES && s.mode == (DRIVES ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_STOCK));
    reset(LF_EMU_MODE_STOCK, false, 0, &FSK);
    load(LF_EMU_DRIVE, &FSK);
    assert(!trimmed && !lf_emu_trim_drives());
    if (DRIVES) {
        // A look at the start, one after 0.5 s, and then one at every fourth pause. The player pauses every 2 s.
        reset(LF_EMU_MODE_DRIVE, false, 0, &FSK);
        crests = 0;
        reader = -72;
        field_on();
        assert(lf_emu_trim_drives() && playing == -720 && looks == 1);
        assert(lf_emu_trim_on_burst(&offset) && offset == 64 && crests == 1);
        assert(lf_emu_trim_burst_passed());
        burst_end();
        assert(looks == 2);
        for (int i = 0; i < 40; i++) {
            assert(!lf_emu_trim_burst_passed());
        }
        for (int i = 1; i <= 4; i++) {
            burst_end();
            assert(looks == 2 + i / 4 && checks == (i < 4 ? i : 3) && playing == -720 && !lf_emu_trim_burst_passed());
        }
        // Another reader, 60 ppm away. The next look finds it, and it gets its second look 0.5 s later.
        reader = -12;
        for (int i = 1; i <= 4; i++) {
            burst_end();
            assert(looks == 3 + i / 4 && playing == (i < 4 ? -720 : -120));
        }
        assert(lf_emu_trim_burst_passed());
        burst_end();
        assert(looks == 5 && !lf_emu_trim_burst_passed());
        // One that is further away. The check finds it at the first pause.
        reader = 500;
        burst_end();
        assert(looks == 6 && playing == 5000);
        reader = -12;
        burst_end();
        burst_end();
        assert(looks == 8 && playing == -120);
        checks = 0;
        // No SAADC at a pause: the card drives on
        adc_free = false;
        burst_end();
        assert(looks == 8 && lf_emu_trim_drives() && playing == -120);
        adc_free = true;
        checks = 0;
        lf_emu_trim_on_field_lost();
        assert(learned(&ppm) && ppm == -12);
        // Another reader 60 ppm away in a new field. The short check would take it for the known one.
        reader = 48;
        field_on();
        assert(looks == 9 && checks == 0 && playing == 480 && lf_emu_trim_drives() && lf_emu_trim_burst_passed());
        // No answer, or no SAADC: the learned trim, without the drive
        reset(LF_EMU_MODE_DRIVE, true, 36, &FSK);
        reader = 2036;
        status = LF_CARRIER_NO_LINE;
        field_on();
        assert(playing == 360 && !lf_emu_trim_drives());
        status = LF_CARRIER_OK;
        burst_end();
        assert(playing == 20360 && lf_emu_trim_drives());
        // A refused look later in the field doesn't end the drive
        status = LF_CARRIER_NO_LINE;
        burst_end();
        assert(lf_emu_trim_drives());
        adc_free = false;
        field_on();
        assert(!lf_emu_trim_drives());
        // Pulses of 80 ms: known after two
        reset(LF_EMU_MODE_DRIVE, false, 0, &FSK);
        for (int i = 0; i < 5; i++) {
            field(20681.0 / 10, 80);
            assert(looks == i + 1 && checks == 0);
        }
        assert(learned(&ppm) && ppm == 2068);
    }

    // The late start. The wait makes up what the measurements leave of 2.1 ms.
    static const struct {
        uint8_t mode, flags, emu_flags;
        const lf_modulation_t *mod;
        bool known;
        uint16_t wait;
    } starts[] = {
        {LF_EMU_MODE_STOCK, 0, 0, &FSK, false, 0},
        {LF_EMU_MODE_STOCK, 0, LF_EMU_LATE, &FSK, false, 0},  // the slot's mode wins over the type's flags
        {LF_EMU_MODE_STOCK, LF_EMU_LATE_START, 0, &FSK, false, 2100},
        {LF_EMU_MODE_STOCK, LF_EMU_LATE_START, 0, &PSK, false, 2100},
        {LF_EMU_MODE_DEFAULT, LF_EMU_LATE_START, 0, &ASK, false, 2100},
        {LF_EMU_MODE_DEFAULT, 0, LF_EMU_LATE, &FSK, false, 2100},
        {LF_EMU_MODE_DEFAULT, 0, 0, &FSK, false, 0},
        // The slot's start wins over the type's, and the trim keeps the type's
        {LF_EMU_MODE_DEFAULT, LF_EMU_EARLY_START, LF_EMU_LATE, &FSK, false, 0},
        {LF_EMU_MODE_TRIM, 0, LF_EMU_LATE, &FSK, true, 500},
        {LF_EMU_MODE_TRIM, LF_EMU_EARLY_START, LF_EMU_LATE, &FSK, true, 0},
        {LF_EMU_MODE_TRIM, 0, 0, &FSK, true, 0},
        {LF_EMU_MODE_TRIM, LF_EMU_LATE_START, 0, &FSK, true, 500},  // after the short check
        {LF_EMU_MODE_TRIM, LF_EMU_LATE_START, 0, &FSK, false, 0},   // after a look
        {LF_EMU_MODE_TRIM, LF_EMU_LATE_START, 0, &PSK, true, 0},
        {DRIVES ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_TRIM, LF_EMU_LATE_START, 0, &FSK, true, DRIVES ? 0 : 500},
    };
    for (size_t i = 0; i < sizeof(starts) / sizeof(starts[0]); i++) {
        reset(starts[i].mode, false, 0, &FSK);
        const uint8_t flags = starts[i].flags | (starts[i].known ? LF_EMU_LEARNED_VALID : 0);
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {starts[i].mode, flags, starts[i].known ? 36 : 0}));
        load(starts[i].emu_flags, starts[i].mod);
        reader = 36;
        for (int f = 0; f < 2; f++) {
            field_on();
            assert(f > 0 || lf_emu_trim_start_wait_us() == starts[i].wait);
            lf_emu_trim_on_field_lost();
        }
        // What the field teaches doesn't change the flag
        assert((lf_emu_options_get(SLOT).flags & LF_EMU_LATE_START) == (starts[i].flags & LF_EMU_LATE_START));
    }
    // Without the SAADC, neither the check nor the look can run, and they take no time
    for (uint8_t mode = LF_EMU_MODE_TRIM; mode <= (DRIVES ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_TRIM); mode++) {
        reset(mode, true, 36, &FSK);
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {mode, LF_EMU_LEARNED_VALID | LF_EMU_LATE_START, 36}));
        load(0, &FSK);
        adc_free = false;
        field_on();
        assert(lf_emu_trim_start_wait_us() == 2100);
        // The type's late start, which HID Prox has, counts in this mode too. The slot can turn it off.
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {mode, LF_EMU_LEARNED_VALID, 36}));
        load(LF_EMU_LATE, &FSK);
        field_on();
        assert(lf_emu_trim_start_wait_us() == 2100);
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {mode, LF_EMU_LEARNED_VALID | LF_EMU_EARLY_START, 36}));
        load(LF_EMU_LATE, &FSK);
        field_on();
        assert(lf_emu_trim_start_wait_us() == 0);
    }
    // HID Prox in the default mode. A Lite doesn't measure, so its card waits for all of the 2.1 ms.
    for (int now = 0; now < 2; now++) {
        reset(LF_EMU_MODE_DEFAULT, false, 0, &FSK);
        assert(lf_emu_options_set(SLOT, (lf_emu_slot_options_t) {0, now ? LF_EMU_EARLY_START : 0, 0}));
        load(LF_EMU_DRIVE | LF_EMU_LATE, &FSK);
        field_on();
        assert(looks == DRIVES && lf_emu_trim_start_wait_us() == (DRIVES || now ? 0 : 2100));
    }

    // A Flipper: the first look of each field is 14 or 35 ppm high. Later ones give the reader.
    for (size_t k = 0; k < 2; k++) {
        if (kinds[k] == &FSK && !DRIVES) continue;
        for (double high = 14; high <= 35; high += 21) {
            reset(kinds[k] == &FSK ? LF_EMU_MODE_DRIVE : LF_EMU_MODE_TRIM, false, 0, kinds[k]);
            for (int f = 0; f < 6; f++) {
                reader = -19 + high;
                field_on();
                // Only a slot that has never seen a later look plays the first one
                assert(abs(playing - (f == 0 ? (int)lround(reader * 10) : -190)) <= 10);
                reader = -19;
                for (int b = 0; b < 2; b++) {
                    if (lf_emu_trim_burst_passed()) burst_end();
                    assert(abs(playing + 190) <= 10);
                }
                lf_emu_trim_on_field_lost();
            }
            assert(learned(&ppm) && ppm == -19);
        }
    }
    // A reader that polls with short fields only gives first looks. They agree, so the slot learns them.
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    field(-5, 80);
    field(-5, 80);
    assert(playing == -50 && learned(&ppm) && ppm == -5);
    // Another reader 30 ppm away plays with the known one's trim until the field's next look
    reset(LF_EMU_MODE_TRIM, true, 36, &PSK);
    reader = 66;
    field_on();
    assert(playing == 360);
    burst_end();
    assert(playing == 660);

    // Another reader, further away, is only known from first looks. The next first look close to it counts at once.
    reset(LF_EMU_MODE_TRIM, true, -19, &PSK);
    field(500, 80);
    assert(playing == 5000);
    field(520, 80);
    assert(playing == 5200);

    // If its fields are too short for a second look, the third first look counts. A drive slot, a trimmed PSK slot, and a slot
    // that takes turns.
    static const struct { uint8_t mode; const lf_modulation_t *mod; } near[] = {
        {LF_EMU_MODE_TRIM, &PSK}, {LF_EMU_MODE_DRIVE, &FSK}, {LF_EMU_MODE_AUTO, &HID},
    };
    for (size_t k = 0; k < (DRIVES ? 3 : 1); k++) {
        reset(near[k].mode, true, -139, near[k].mod);
        reader = -108.6;
        while (looks < 6) {
            field_on();
            lf_emu_trim_turn_over(50, true);
            lf_emu_trim_turn_over(50, true);
            if (lf_emu_trim_drives() || near[k].mod == &PSK) assert(playing == (looks < 3 ? -1390 : -1086));
            lf_emu_trim_on_field_lost();
        }
        assert(learned(&ppm) && ppm == -109);
    }
    // A later look starts the count again
    reset(LF_EMU_MODE_TRIM, true, -19, &PSK);
    for (int f = 0; f < 9; f++) {
        reader = 10;
        field_on();
        assert(playing == -190);
        if (f % 2 == 1) {
            reader = -19;
            burst_end();
        }
        lf_emu_trim_on_field_lost();
    }

    // The limits of the range fit the record
    reset(LF_EMU_MODE_TRIM, false, 0, &PSK);
    field(-32000, 500);
    assert(playing == -320000 && learned(&ppm) && ppm == -32000);
    return 0;
}
"""

NOISY = r"""
static const double reader = -108.6;
static uint16_t ripple;

static double gauss(void) {
    const double u = (rand() + 1.0) / (RAND_MAX + 2.0), v = rand() / (double)RAND_MAX;
    return sqrt(-2 * log(u)) * cos(2 * M_PI * v);
}
// The estimator's error in test_lf_carrier.py, with a unit's noise: 1.0 ppm rms at a ripple of 1700, 4.3 at 400, 17.6
// at 100
bool lf_carrier_look(lf_carrier_result_t *r) {
    looks++;
    const double error = 1750.0 / ripple;
    *r = (lf_carrier_result_t) {
        .ppm10 = (int32_t)lround((reader + gauss() * error) * 10), .ripple = ripple, .status = LF_CARRIER_OK,
    };
    return true;
}
bool lf_carrier_check(int32_t learned_ppm10, bool *differs) {
    (void)learned_ppm10;
    (void)differs;
    abort();
}

int main(void) {
    enum { UNITS = 2000 };
    static const uint16_t ripples[] = {1700, 800, 400, 200, 100};
    lf_emu_options_load();
    srand(1);
    printf("ripple  first  after 0.5 s  1 s  4 s  10 s  looks in 10 s | known reader, first  4 s | worst stored\n");
    for (size_t k = 0; k < sizeof(ripples) / sizeof(ripples[0]); k++) {
        ripple = ripples[k];
        double sum[21] = {0}, known[9] = {0}, stored = 0;
        looks = 0;
        for (int unit = 0; unit < UNITS; unit++) {
            options(LF_EMU_MODE_TRIM, false, 0);
            load(0, &PSK);
            field_on();
            for (int b = 0; b <= 20; b++) {
                sum[b] += pow(playing / 10.0 - reader, 2);
                burst_end();
            }
            lf_emu_trim_on_field_lost();
            int16_t ppm;
            if (learned(&ppm)) {
                assert(ripple >= 400);
                stored = fmax(stored, fabs(ppm - reader));
            }
        }
        const double per_unit = (double)looks / UNITS;
        for (int unit = 0; unit < UNITS; unit++) {
            options(LF_EMU_MODE_TRIM, true, -109);
            load(0, &PSK);
            field_on();
            for (int b = 0; b <= 8; b++) {
                known[b] += pow(playing / 10.0 - reader, 2);
                burst_end();
            }
        }
#define RMS(sum) sqrt((sum) / UNITS)
        printf("%6u  %5.1f  %11.1f  %3.1f  %3.1f  %4.1f  %13.1f | %19.1f  %3.1f | %12.1f\n", ripple, RMS(sum[0]),
               RMS(sum[1]), RMS(sum[2]), RMS(sum[8]), RMS(sum[20]), per_unit, RMS(known[0]), RMS(known[8]), stored);
        // The plan's goal is 5 ppm. A strong reader gets there at once, and a known one at every ripple.
        assert(ripple < 400 || RMS(sum[8]) < 2.5);
        assert(ripple < 800 || RMS(sum[0]) < 3);
        assert(RMS(known[0]) < 5 && RMS(known[8]) < 5);
        assert(RMS(sum[8]) < RMS(sum[0]) && stored < 10);
    }
    return 0;
}
"""


class TestLfEmuTrim(unittest.TestCase):
    def run_program(self, program, device="ULTRA", carry=0):
        return compile_and_run(
            PRELUDE + program,
            sources=("lf_emu_trim.c", "lf_emu_options.c"),
            cflags=(
                f"-DPROJECT_CHAMELEON_{device}",
                f"-DLF_EMU_AUTO_CARRY={carry}",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
            ),
            headers=HEADERS,
        )

    def test_policy(self):
        for device, carry in (("ULTRA", 0), ("ULTRA", 1), ("LITE", 0)):
            with self.subTest(device=device, carry=carry):
                self.run_program(SCRIPTED, device, carry)

    def test_error_of_the_trim(self):
        table = self.run_program(NOISY)
        if __name__ == "__main__":
            print(table)


if __name__ == "__main__":
    unittest.main()
