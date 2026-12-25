#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "protocols/protocols.h"

// Looks for a thin codec's card in demodulated bits, whatever the modulation was
//
// A demodulator doesn't know where its first bit starts. It makes two guesses and demodulates each into a bit stream of
// its own. Each stream keeps its newest frame_bits bits, and every new bit is one more start position to try.

#define LF_FRAME_STREAMS (2)

typedef struct {
    uint8_t bits[LF_FRAME_MAX_BYTES];  // the newest frame_bits bits, packed like a frame
    uint16_t count;                    // valid bits, up to frame_bits
    bool has_candidate;
    bool confirmed;                    // a second frame matched. Stays false for types without three_frames
    uint8_t candidate_frames;                 // frames that count for the candidate, up to 255
    uint16_t candidate_repeats;               // greatest common divisor of the repeats between frames. 0 for one frame
    uint32_t candidate_cycles;                // lf_frame_check_t.cycles when the candidate was last decoded
    uint8_t candidate[LF_PROTOCOL_DATA_MAX];  // a card that one frame decoded to
} lf_frame_stream_t;

typedef struct {
    const protocol *p;
    uint32_t cycles;  // carrier cycles since the read started. The demodulator adds to it
    uint8_t min_frames;  // equal frames that a card needs. lf_frame_check_start() sets 2, and fewer has no effect
    lf_frame_stream_t stream[LF_FRAME_STREAMS];
} lf_frame_check_t;

// p must have a decode function, a frame of 1 to LF_FRAME_MAX_BITS bits and at most LF_PROTOCOL_DATA_MAX bytes of data
void lf_frame_check_start(lf_frame_check_t *c, const protocol *p);

// Forgets a stream's bits after an interruption. Its candidate stays, so `cycles` must still count the time.
void lf_frame_check_break(lf_frame_check_t *c, uint8_t stream);

// Adds one bit to a stream. Returns true once enough frames have decoded to the same card, and writes p->data_size
// bytes to data. Unless min_frames asks for more, two frames in a row are enough. Frames with gaps between them count
// only if their distances, in repeats of the frame, have no common divisor. A card that decodes in exactly every second
// frame is therefore never reported. Types of more than half LF_FRAME_MAX_BITS bits need two frames at any whole number
// of repeats.
// A type with three_frames needs one more equal frame after that, any whole number of repeats later.
// If min_frames is 3 or more, a frame that decodes to another card starts the count again. A card whose frame holds a
// second valid frame, at another start or inverted, is then never reported.
// Every bit calls decode() twice, or once for biphase. A slow decode() can make the reader too slow for the ADC, so it
// should check the fixed bits first.
bool lf_frame_check_bit(lf_frame_check_t *c, uint8_t stream, bool bit, uint8_t *data);

// How long to look for a card of this type, in ms. At least min_ms.
uint32_t lf_frame_timeout_ms(const protocol *p, uint32_t min_ms);
