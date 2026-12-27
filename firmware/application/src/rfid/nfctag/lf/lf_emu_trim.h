#pragma once

// Decides how a slot matches its waveform to the reader's carrier frequency (LF_EMU_MODE_TRIM), and when it drives the
// antenna with it (LF_EMU_MODE_DRIVE, LF_EMU_MODE_AUTO). lf_tag_em.c plays the card and calls the hooks below. The hooks
// measure the carrier, so they need the PWM stopped, as lf_carrier_look.h says.

#include <stdbool.h>
#include <stdint.h>

#include "utils/lf_modulation.h"

typedef struct {
    int32_t trim_ppm10;  // for lf_protocol_render()
} lf_emu_plan_t;

typedef struct {
    uint8_t mode;         // what the loaded card plays as. Never LF_EMU_MODE_DEFAULT
    bool drives;          // the card drives the antenna, or did at the end of the last field
    bool had_stock;       // LF_EMU_MODE_AUTO: the current or last field had a stock turn
    bool had_drive;       // LF_EMU_MODE_AUTO: it had a turn that drove the antenna
    int32_t trim_ppm10;   // the trim that plays now
    uint16_t fields;      // fields since the card was loaded
    uint16_t looks;       // long looks in them
    uint16_t refused;     // long looks without a usable answer
    uint16_t checks;      // short checks of a learned reader
    uint16_t differed;    // checks that found another reader
} lf_emu_trim_status_t;

// Whether this firmware can play a mode of lf_emu_mode_t
bool lf_emu_mode_supported(uint8_t mode);

// The loader calls this after every load. mod is the loaded card's description, or NULL for a type without one, which
// can't be trimmed. Returns true if the card plays trimmed. The loader must then render *plan before anything plays.
bool lf_emu_trim_on_load(uint8_t slot, uint8_t emu_flags, const lf_modulation_t *mod, lf_emu_plan_t *plan);
// Whether the loaded card plays trimmed
bool lf_emu_trim_active(void);
// Whether its bursts start at a phase of the carrier
bool lf_emu_trim_phased(void);
// Whether the player must drive the antenna. It can change after lf_emu_trim_on_field() and lf_emu_trim_on_burst_end().
bool lf_emu_trim_drives(void);
// Before a field's first burst. Returns true if the player must render *plan first.
bool lf_emu_trim_on_field(lf_emu_plan_t *plan);
// Before a field's first burst, after the render: how long the player must wait for LF_EMU_LATE_START
uint16_t lf_emu_trim_start_wait_us(void);
// Before every burst or loop, after the render. If it returns true, the player must start it with
// lf_carrier_start_burst() and *offset.
bool lf_emu_trim_on_burst(uint8_t *offset);
// Between two bursts, or in a pause of a driven card, once the field check has passed. Returns true if the player must
// render *plan first.
bool lf_emu_trim_on_burst_end(lf_emu_plan_t *plan);
// For a player that doesn't stop between bursts. It calls this once per burst time. If this returns true, the player must
// stop, check the field and call lf_emu_trim_on_burst_end().
bool lf_emu_trim_burst_passed(void);
// For LF_EMU_MODE_AUTO. A player that doesn't stop between bursts calls this for every ms it has played, and one that plays
// bursts calls it after each. seen: the field was there. If this returns true, the turn is over: the player must finish
// its two frames, stop, check the field and call lf_emu_trim_on_burst_end().
bool lf_emu_trim_turn_over(uint16_t ms, bool seen);
// Whether the loaded card takes turns
bool lf_emu_trim_takes_turns(void);
// The slot has seen no field for a while, or the unit leaves emulation. The next field starts the turns from the beginning. If the last turn drove the
// antenna, that field still has to render the waveform without the trim first.
void lf_emu_trim_on_quiet(void);
// After the last burst. Keeps what the field taught in the slot's options, in RAM.
void lf_emu_trim_on_field_lost(void);

// TEST BUILD ONLY: bit 6 of the slot's flags. A driven card also switches the load.
bool lf_emu_trim_load_in_step(void);
// TEST BUILD ONLY: bit 5, with bit 6. A driven card also follows the reader's phase (lf_drive_phase.h).
bool lf_emu_trim_tracks_phase(void);

void lf_emu_trim_status(lf_emu_trim_status_t *s);
