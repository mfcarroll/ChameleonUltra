#pragma once

// TEST BUILD ONLY. A record of what each slot played at the readers it met, for a tester who reports from a distance. It
// survives sleep and a change of slot. All fields with less than LF_EMU_LOG_NEW_VISIT_MS between them are one visit, so a
// visit is one try at a reader. lf_emu_trim.c calls the hooks if LF_EMU_LOG is defined.

#include <stdbool.h>
#include <stdint.h>

#define LF_EMU_LOG_SLOTS (8)
#define LF_EMU_LOG_VISITS (12)
#define LF_EMU_LOG_NEW_VISIT_MS (1000u)
#define LF_EMU_LOG_AFTER_START (0xFFFF)  // gap_ds: the unit slept or restarted since the last visit

typedef struct {
    uint16_t gap_ds;      // from the end of the visit before, in 0.1 s, to any slot
    uint16_t ms;          // from the first field's start to the last one's end
    uint8_t mode;         // the slot's options at the start of the visit
    uint8_t flags;
    int16_t learned_ppm;  // valid with LF_EMU_LEARNED_VALID in flags
    uint8_t fields;
    uint8_t stock_turns;
    uint8_t drive_turns;
    uint8_t looks;
    uint8_t refused;
    uint8_t reserved;
    uint16_t longest_drive_ms;
    uint16_t drive_ms;    // all driven turns together
    int16_t drive_ppm;    // the trim of the last driven turn
    int16_t look_ppm;     // the last accepted look
    uint16_t ripple;      // the strongest accepted look
} lf_emu_visit_t;

// The time in ms. lf_emu_log_clock.c has it, and a host test brings its own.
uint32_t lf_emu_log_now_ms(void);

void lf_emu_log_field(uint8_t slot, uint8_t mode, uint8_t flags, int16_t learned_ppm);
// What plays from now on. The same again doesn't start a new turn.
void lf_emu_log_play(bool drives, int32_t trim_ppm10);
void lf_emu_log_look(bool ok, int32_t ppm10, uint16_t ripple);
void lf_emu_log_field_lost(void);

void lf_emu_log_clear(void);
// Copies a slot's visits, oldest first, and returns how many. *total counts the ones that were overwritten too.
uint8_t lf_emu_log_get(uint8_t slot, lf_emu_visit_t visits[LF_EMU_LOG_VISITS], uint16_t *total);
