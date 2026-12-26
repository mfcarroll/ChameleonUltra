#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "nrf_pwm.h"
#include "tag_base_type.h"
#include "utils/lf_modulation.h"

// The largest slot data of any LF type, in whole words. The LF slot buffer has this size.
#define LF_PROTOCOL_DATA_MAX (40)

typedef void *(*codec_alloc)(void);
typedef void (*codec_free)(void* codec);
typedef uint8_t *(*codec_get_data)(void* codec);

typedef void (*decoder_start)(void* codec, uint8_t format);
typedef bool (*decoder_feed)(void* codec, uint16_t val);

typedef nrf_pwm_sequence_t *(*modulator)(void* d, uint8_t* buf);

typedef struct {
    decoder_start start;
    decoder_feed feed;
} decoder_t;

// Turns slot data into one frame, most significant bit first. The caller passes LF_FRAME_MAX_BYTES bytes of zeros.
// Returns false if the data isn't valid for this type.
typedef bool (*lf_encode_t)(const uint8_t *data, uint8_t *frame);
// Turns one frame, aligned at its first bit, into slot data. Returns false if the frame isn't this type or a check
// fails. lf_protocol_search() calls it for every rotation, in both polarities except for biphase, so check every fixed
// bit and checksum.
// The frame has mod.frame_bits bits, whatever describe() would say. A shorter card fills the rest with its next frame.
typedef bool (*lf_decode_t)(const uint8_t *frame, uint8_t *data);
// Fills in the air description from the slot data, for a type whose air format depends on its data
typedef bool (*lf_describe_t)(const uint8_t *data, lf_modulation_t *mod);

// emu_flags: what a type's emulation does unless the slot's options say otherwise. No type sets one yet, and LF_EMU_AUTO
// doesn't do anything.
#define LF_EMU_TRIM (0x01)   // match the reader's carrier frequency
#define LF_EMU_DRIVE (0x02)  // LF_EMU_MODE_DRIVE. A Lite plays the card as if this flag weren't there
#define LF_EMU_AUTO (0x04)   // pick by what the reader does
#define LF_EMU_LATE (0x08)   // LF_EMU_LATE_START, in every mode but LF_EMU_MODE_STOCK

typedef struct {
    tag_specific_type_t tag_type;
    const size_t data_size;
    codec_alloc alloc;
    codec_free free;
    codec_get_data get_data;
    decoder_t decoder;
    modulator modulator;

    // The fields below are for thin codecs. An entry with `encode` set needs no `modulator`.
    lf_modulation_t mod;
    lf_encode_t encode;
    lf_decode_t decode;
    lf_describe_t describe;       // NULL if `mod` always applies
    const uint8_t *factory_data;  // data_size bytes for a new slot
    uint32_t t55xx_block0;        // 0: derived from `mod`. Never includes the password bit
    uint8_t emu_flags;            // LF_EMU_*
    // The shared ASK and FSK readers report a card after three equal frames instead of two. Set it if one wrong bit can
    // turn a frame into another valid card. Noise can cause the same error in two frames. Leave it out for PSK, where the
    // reader always waits for three.
    bool three_frames;
    uint8_t timeout_frames;  // how many frames a read may last, if that is longer than the read timeout. 0: 8 frames
} protocol;

// The thin codec in lf_protocol_list.h with this type, or NULL
const protocol *lf_protocol_find(tag_specific_type_t type);

// Whether encode() accepts this data and its waveform fits the shared buffer
bool lf_protocol_valid(const protocol *p, const uint8_t *data);

// Writes this data's waveform into the shared buffer (see lf_wave.h). Returns NULL if the data isn't valid, and then the
// buffer keeps what it held. ticks_per_cycle gets the PWM ticks per carrier cycle, which decide the base clock.
const nrf_pwm_sequence_t *lf_protocol_load(const protocol *p, const uint8_t *data, uint8_t *ticks_per_cycle);

// Writes the waveform of the last successful lf_protocol_load() into the shared buffer again, at a 16 MHz base clock and in
// time with a reader's carrier. trim_ppm10 is that carrier as lf_wave_trim_ticks() takes it. With LF_MODF_CARRIER_134, 0
// means a reader at 134.2 kHz, and lf_protocol_load() plays 0.19 % faster than that. If the reader's carrier isn't known,
// pass 0. Returns NULL if nothing was loaded. Stop the PWM first. Call this only while the slot still plays that thin codec.
// After lf_tag_data_clear() or a load of another kind of type, it would play the earlier card.
const nrf_pwm_sequence_t *lf_protocol_render(int32_t trim_ppm10, uint8_t *ticks_per_cycle);

// The air description of the last successful lf_protocol_load(). frame_bits is 0 before the first one.
const lf_modulation_t *lf_protocol_loaded(void);

// Writes block 0 and the frame, 32 bits to a block. blks needs room for 8 blocks. Returns the number of blocks, or 0 if
// this data can't go on a T5577.
uint8_t lf_protocol_t55xx_blocks(const protocol *p, const uint8_t *data, uint32_t *blks);

// Block 0 for this description, without the password bit. Returns 0 if a T5577 can't produce it.
uint32_t lf_modulation_to_t55xx(const lf_modulation_t *m);

// How a T5577 with this block 0 sends its data in regular-read mode. Returns false if lf_modulation_t can't describe it.
//   - With maxblock 0 the frame is block 0 itself.
//   - With extended mode's sequence start marker the frame is the bits 10, the data blocks, the bits 01 and the data
//     blocks again. More than three data blocks don't fit a frame.
//   - Extended mode's inverse data returns false for NRZ, Manchester, PSK2 and PSK3. Clear that bit and invert the
//     data blocks instead.
//   - The bits for the password, answer-on-request, OTP, fast downlink and init delay have no effect.
// lf_wave_render() can still refuse the description: a terminator with biphase or PSK, a rate that isn't a multiple of
// the PSK subcarrier, a rate too fast for the PWM, or FSK that is too long for the buffer.
bool lf_modulation_from_t55xx(uint32_t block0, lf_modulation_t *m);

// The thin codec at this position in lf_protocol_list.h, or NULL past the end
const protocol *lf_protocol_at(uint8_t index);

// Whether a frame that plays in a loop with this air format is a card of type p. `data` then gets the card, and playing
// it as type p sends the same bits. A type with LF_MODF_CARRIER_134 also matches a frame without that flag. `frame` has
// mod->frame_bits bits.
// The signal can still differ, and `differences` gets the flags that say how. LF_MODF_INVERT means that the two levels
// are swapped. Any other flag, such as LF_MODF_TERMINATOR, is one that only one of the two has. The FSK edge rule isn't
// reported.
bool lf_protocol_identify(const protocol *p, const lf_modulation_t *mod, const uint8_t *frame, uint8_t *data,
                          uint8_t *differences);

// Looks for one frame in a window of nbits demodulated bits, at every start position. It tries both polarities, except
// for biphase, where the demodulator knows the polarity. The bits are packed like a frame. A window of twice the frame's
// length always holds a whole frame.
bool lf_protocol_search(const protocol *p, const uint8_t *bits, uint16_t nbits, uint8_t *data);
