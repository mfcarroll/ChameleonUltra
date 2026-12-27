#pragma once

#include <stdbool.h>
#include <stdint.h>

// How a slot plays its LF waveform. The options belong to the slot, not to its card: they stay if the card or its type
// changes, and go back to the defaults if the slot's LF data is deleted. lf_emu_trim.c reads them.
typedef enum {
    LF_EMU_MODE_DEFAULT = 0,  // what the protocol entry's emu_flags say
    LF_EMU_MODE_STOCK = 1,    // load modulation, no trim
    LF_EMU_MODE_TRIM = 2,     // match the reader's carrier frequency
    LF_EMU_MODE_DRIVE = 3,    // the trim, and drive the antenna. FSK cards only, others play as TRIM. Ultra only
    // STOCK and DRIVE in turns, for FSK cards on an Ultra. PSK cards play as TRIM, and all others as STOCK.
    LF_EMU_MODE_AUTO = 4,
} lf_emu_mode_t;

// learned_ppm holds a measured value
#define LF_EMU_LEARNED_VALID (0x01)
// The first frame starts about 2.1 ms after the field, as a T5577's. A reader that starts to listen after its field comes
// on can miss an earlier frame, and in a short field there may not be a second one.
#define LF_EMU_LATE_START (0x02)
// The first frame starts at once, also if the type has LF_EMU_LATE. Not together with LF_EMU_LATE_START.
#define LF_EMU_EARLY_START (0x04)

typedef struct {
    uint8_t mode;         // lf_emu_mode_t
    uint8_t flags;        // LF_EMU_LEARNED_VALID, LF_EMU_LATE_START, LF_EMU_EARLY_START
    int16_t learned_ppm;  // the reader's carrier against this unit's clock
} lf_emu_slot_options_t;

// Reads the options of all slots from flash. Uses the defaults if there are none.
void lf_emu_options_load(void);
// Writes them to flash if they changed
void lf_emu_options_save(void);

lf_emu_slot_options_t lf_emu_options_get(uint8_t slot);
// Changes them in RAM. The LPCOMP and PWM handlers may call it too, for learned_ppm. Returns false if the slot, the mode or the flags aren't valid on this device.
bool lf_emu_options_set(uint8_t slot, lf_emu_slot_options_t options);
