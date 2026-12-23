#pragma once

// FSK emulation presets (HID Prox, ioProx), one per slot, saved to flash, so a tester can compare them at a reader by
// switching slots, with no computer:
//   0 stock:       LF_MOD drive, no trim
//   1 drive:       U1 drive (LF_ANT_DRIVER), no trim
//   2 quick learn: U1 drive, at a trim learned from the reader's carrier in 40 ms (lf_tag_em.c), kept per slot
//   3 auto:        quick learn, with fields taking turns between U1 and LF_MOD (lf_tag_em.c). Some readers read U1
//                  only (further off), some LF_MOD only (the HID wall reader close in), and the CU can't tell which
//                  it faces.
// plus flags. LF_FSK_EXACT_BITS: HID Prox bits at exactly RF/50 and ioProx at RF/64 with fc/10 for a 1, as a T5577,
// on average (utils/fsktrim.h). Without it both play main's waveform, tick for tick. LF_FSK_NO_WATCH: bursts
// with a field check after each, instead of the field watch's play without a break. U1 always plays two-frame bursts,
// so the flag changes nothing in modes 1 and 2 on the Ultra (lf_tag_em.c). LF_FSK_FAST_START: the field's
// first frame about 2.1 ms after field-on, as a T5577's. LF_FSK_RECHECK, with quick learn: one 20 ms measurement at a
// field's start, so another reader is relearned at once.
// The bit values are the research presets' (command 3120 on test/fsk-selftrim-watch-faststart), so a slot set up there
// keeps its meaning: 0x20 (emulate first) and 0x40 (quick learn) are what mode 2 always does here. On the Lite, which
// has no U1, modes 1 and 2 drive LF_MOD.
// A slot with no preset set plays its type's default: for HID Prox auto, quick learn with the recheck, exact bits and
// fast start (U1 read best at the HID doors of 2026-12-05, LF_MOD at the HID wall reader close in, 2026-12-10; on the
// Lite exact bits and fast start), for ioProx stock until a reader has tried the rest.

#include <stdint.h>

#define LF_FSK_STOCK (0u)
#define LF_FSK_DRIVE (1u)
#define LF_FSK_QUICK (2u)
#define LF_FSK_AUTO (3u)
#define LF_FSK_MODE_MASK (0x03u)
#define LF_FSK_EXACT_BITS (0x04u)
#define LF_FSK_NO_WATCH (0x08u)
#define LF_FSK_FAST_START (0x10u)
#define LF_FSK_EMULATE_FIRST (0x20u)  // accepted with mode 2, which always does it
#define LF_FSK_QUICK_LEARN (0x40u)    // accepted with mode 2, which always does it
#define LF_FSK_RECHECK (0x80u)
#if defined(PROJECT_CHAMELEON_ULTRA)
#define LF_FSK_DEFAULT_HIDPROX \
    (LF_FSK_AUTO | LF_FSK_EXACT_BITS | LF_FSK_FAST_START | LF_FSK_QUICK_LEARN | LF_FSK_RECHECK)  // 0xd7
#else
#define LF_FSK_DEFAULT_HIDPROX (LF_FSK_STOCK | LF_FSK_EXACT_BITS | LF_FSK_FAST_START)  // 0x14
#endif
#define LF_FSK_DEFAULT_OTHER LF_FSK_STOCK
#define LF_FSK_DEFAULT_FSK2A_LOOP (LF_FSK_STOCK | LF_FSK_NO_WATCH)  // as exp/fsk2a-raw-loop plays it

// The preset a slot with none set plays, by its LF type.
uint8_t lf_fsk_default_preset(uint8_t slot);

// A slot's preset (lf_tag_em.c applies the active slot's when an FSK slot's data loads).
uint8_t lf_fsk_preset(uint8_t slot);
// A field was detected while emulating the active slot.
void lf_fsk_note_field(void);
// Command 3120. Request: none (query), 0xC1 (clear what the slots learned and saw), or slot u8 (0-7), preset u8 (0xFF:
// unset): saved; the caller reloads the slot if it is the active one. Reply: see lf_fsk_preset.c.
uint16_t lf_fsk_preset_command(const uint8_t *req, uint16_t len, uint8_t *out, uint16_t *status);
