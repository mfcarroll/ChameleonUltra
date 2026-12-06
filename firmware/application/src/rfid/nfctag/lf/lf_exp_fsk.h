#ifndef LF_EXP_FSK_H
#define LF_EXP_FSK_H

// EXPERIMENT: field test of FSK emulation self-trim (HID Prox, Paradox, ioProx). Each slot has a preset, saved to
// flash, so a tester can compare them at a reader by switching slots, with no computer:
//   0 stock:     LF_MOD drive, no trim (as main)
//   1 drive:     U1 drive (research drvC), no trim
//   2 self-trim: U1 drive, mode 9 (measure the reader, trim to it, phase-anchored restarts, K 26), kept per slot
// plus a flag, LF_EXP_FSK_EXACT_BITS: HID Prox and Paradox bits at exactly RF/50 on average (utils/fsktrim.h),
// instead of 48 carrier cycles for each fc/8 bit (the frame 2 % short). And LF_EXP_FSK_NO_WATCH: bursts with a field
// check after each, as main does, instead of the field watch's play without a break. And LF_EXP_FSK_FAST_START: the
// pulse test's fast start (exp/fsk-selftrim-489-pulse), the field's first frame ~2.1 ms after field-on as a T5577's,
// and the burst watchdog held off while self-trim measures. And LF_EXP_FSK_EMULATE_FIRST: a self-trim slot that
// remembers the reader plays the card at its kept trim from the field's start, with no phase measurement in that field.
// And LF_EXP_FSK_QUICK_LEARN, with self-trim only: frequency without phase. The slot learns the reader's carrier in
// 41 ms (the pulse test's learned trim, exp/fsk-selftrim-489-pulse), plays the card at that trim from then on, and
// never runs mode 9 (so it implies emulate first). Mode 9's phase work stays for the slots without it. And
// LF_EXP_FSK_QUICK_RECHECK, with quick learn only: one measurement at every field's start, so another reader is
// relearned at once, without the 2 s hold.
// Unset slots use LF_EXP_FSK_DEFAULT_PRESET. Command 3120 sets presets and reports what each slot learned.

#include <stdint.h>

#define LF_EXP_FSK_STOCK (0u)
#define LF_EXP_FSK_DRIVE (1u)
#define LF_EXP_FSK_SELFTRIM (2u)
#define LF_EXP_FSK_MODE_MASK (0x03u)
#define LF_EXP_FSK_EXACT_BITS (0x04u)
#define LF_EXP_FSK_NO_WATCH (0x08u)
#define LF_EXP_FSK_FAST_START (0x10u)
#define LF_EXP_FSK_EMULATE_FIRST (0x20u)
#define LF_EXP_FSK_QUICK_LEARN (0x40u)
#define LF_EXP_FSK_QUICK_RECHECK (0x80u)
#define LF_EXP_FSK_DEFAULT_PRESET LF_EXP_FSK_SELFTRIM
#define LF_EXP_FSK_K (26u)  // mode 9's phase, 1/128 carrier cycle (research/lf/caps-fsk-why NOTES-flipk: a board constant)

// The active slot's preset (lf_tag_em.c applies it when an FSK slot's data loads).
uint8_t lf_exp_fsk_preset(uint8_t slot);
// A field was detected while emulating the active slot (LPCOMP handler).
void lf_exp_fsk_note_field(void);
// Command 3120. Request: none (query), or slot u8 (0-7), preset u8 (mode 0-2, | LF_EXP_FSK_EXACT_BITS,
// | LF_EXP_FSK_NO_WATCH, | LF_EXP_FSK_FAST_START, | LF_EXP_FSK_EMULATE_FIRST, | LF_EXP_FSK_QUICK_LEARN with
// self-trim, | LF_EXP_FSK_QUICK_RECHECK with quick learn; 0xFF = unset): saved; the caller reloads the slot if it is the active
// one. Reply: see lf_exp_fsk.c.
uint16_t lf_exp_fsk_command(const uint8_t *req, uint16_t len, uint8_t *out, uint16_t *status);

#endif
