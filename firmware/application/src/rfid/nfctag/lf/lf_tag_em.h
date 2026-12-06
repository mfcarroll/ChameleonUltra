#pragma once

#include <stdbool.h>

#include "rfid_main.h"
#include "tag_emulation.h"

#define LF_EM410X_TAG_ID_SIZE 5
#define LF_EM410X_ELECTRA_TAG_ID_SIZE 13
#define LF_IOPROX_TAG_ID_SIZE 16
#define LF_HIDPROX_TAG_ID_SIZE 13
#define LF_VIKING_TAG_ID_SIZE 4
#define LF_PAC_TAG_ID_SIZE 8
#define LF_JABLOTRON_TAG_ID_SIZE 5
#define LF_IDTECK_TAG_ID_SIZE 8
#define LF_PYRAMID_TAG_ID_SIZE 16

void lf_tag_125khz_sense_switch(bool enable);
int lf_tag_data_loadcb(tag_specific_type_t type, tag_data_buffer_t *buffer);
void lf_tag_data_clear(void);
int lf_tag_em410x_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_em410x_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_hidprox_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_hidprox_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_ioprox_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_ioprox_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_viking_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_viking_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_pac_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_pac_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_jablotron_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_jablotron_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_idteck_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_idteck_data_factory(uint8_t slot, tag_specific_type_t tag_type);
int lf_tag_pyramid_data_savecb(tag_specific_type_t type, tag_data_buffer_t *buffer);
bool lf_tag_pyramid_data_factory(uint8_t slot, tag_specific_type_t tag_type);
bool is_lf_field_exists(void);
bool lf_field_watch_adc_busy(void);

// FSK quick learn (lf_fsk_preset.h): the measurement a field's start asked for, in the main loop.
void lf_tag_em_quick_process(void);
// Forget what every slot learned, and the field records.
void lf_tag_em_quick_clear(void);
// Command 3130. Request: none, 0xC1 to clear (with the field records), or 0x0F s16 to add an offset in ppm x10 to
// every quick-learn trim from the next field on, for a bench sweep of how far off a reader still reads (RAM only).
// Reply (big-endian): version u8 (2), active slot u8, then per slot (8 x 27 bytes): preset u8, learned u8, have_last
// u8, learned ppm x10 s32, last ppm x10 s32, last SNR x10 s16, measures u16, fails u16, fields lost while measured
// u16, fields played on a guess u16, rechecks that matched u16, rechecks that found another reader u16, rechecks with
// no line u16; then field records written since the clear u32, and 8 records of 20 bytes, oldest first: slot u8,
// flags u8, last result ppm x10 s32, ms u16, watch windows u16, sure u16, empty u16, lowest window max u16, highest
// u16, end u8, results u8. ppm: the reader against 125 kHz on this unit's crystal. Up to 382 bytes.
uint16_t lf_tag_em_quick_status(const uint8_t *req, uint16_t len, uint8_t *o);

typedef struct {
    uint8_t drive_req, drive_act;  // 0 LF_MOD, 1 U1
    int16_t trim_req, trim_act;    // ticks per frame
    uint32_t frame_ticks;
} lf_tag_em_fsk_state_t;
void lf_tag_em_fsk_state(lf_tag_em_fsk_state_t *st);

// Command 3132, research builds (exp/u1-field-diag): what the field line does while the emulator plays, and the knobs
// for a U1 field test. Request (big-endian): none or 0x00, status; 0x01 check_ms u16, settle u8 (0 passive, 1 dump),
// dump_us u16, rise_us u16, trace u8 (bit 0 U1 checks, bit 1 LF_MOD checks), alt u8, hold u8 (RAM only); 0x02 from
// u32, up to 64 watch windows from that number; 0x03 index u32, one field-check trace; 0xC1, clear the records.
// Status reply: version u8 (1), the knobs as set (10 bytes), windows written u32, traces written u32, the records'
// clock in ms u32, field records written u32 (3130), U1 driving now u8, emulating u8. Windows reply: version, written
// u32, first u32, count u8, then 14 bytes each: ms u32, flags u8 (1 wide setting, 2 U1, 4 LF_MOD held, 8 first window
// of a play), field record number u8 (low byte), min s16, max s16, mean s16, spread u16. Trace reply: version,
// written u32, index u32, ms u32, settle u8, U1 u8, present u8, field u8, why u8 (the 3130 end codes), hold u8,
// dump_us u16, rise_us u16, n u16, then n samples s16 at 50 kHz from the PWM's stop, at the wide setting (n 0: not
// kept). Up to 2073 bytes. No credential data.
uint16_t lf_tag_em_u1_diag(const uint8_t *req, uint16_t len, uint8_t *o, uint16_t *status);
