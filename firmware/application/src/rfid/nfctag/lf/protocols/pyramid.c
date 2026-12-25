#include "pyramid.h"

#include <stdlib.h>
#include <string.h>

#include "tag_base_type.h"

// FSK2a, RF/50. A stored bit value of 0 is sent as fc/8 (high sub-carrier) and
// 1 as fc/10. Verified against a real Farpointe tag captured with this device:
// the leading preamble zeros are fc/8 and the bit values match the tag exactly.
//
// Unlike HID/ioProx, which emit a fixed integer number of sub-carrier cycles
// per bit, Pyramid REQUIRES exact RF/50 bit-period alignment: its frame opens
// with a 15-bit run of zeros (all fc/8). An fc/8 cycle does not divide the
// 50-tick bit period, so a fixed 6 cycles (48 ticks) runs 2 ticks short per
// bit; across the preamble that accumulates past a full bit and a reader (e.g.
// Proxmark, which demods at a fixed RF/50 clock) drops a preamble bit and fails
// to match. LF_FSK_CEIL instead emits whole sub-carrier cycles until the
// cumulative carrier cycle count reaches each bit's exact (i+1)*50 boundary.
// fc/10 is always 5 cycles (10|50); fc/8 self-corrects between 6 and 7 cycles
// (avg 6.25 = 50 ticks), so bit boundaries never drift.

static void *pyramid_codec_alloc(void) {
    pyramid_codec_t *d = (pyramid_codec_t *)malloc(sizeof(pyramid_codec_t));
    if (!d) return NULL;
    memset(d, 0, sizeof(*d));
    // RF/50 FSK demod, same modulation / bitrate as HID Prox. Enable the
    // running DC baseline tracker: the raw 14-bit ADC DC otherwise swamps the
    // fc/8 Goertzel bin and pins every bit to 0.
    d->modem = fsk_alloc(FSK_BITRATE_HID);
    if (d->modem) {
        d->modem->dc_block = true;
    }
    return d;
}

static void pyramid_codec_free(void *codec) {
    pyramid_codec_t *d = (pyramid_codec_t *)codec;
    if (!d) return;
    if (d->modem) {
        fsk_free(d->modem);
        d->modem = NULL;
    }
    free(d);
}

static uint8_t *pyramid_get_data(void *codec) {
    return ((pyramid_codec_t *)codec)->data;
}

// The slot data is the frame
static bool pyramid_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, PYRAMID_DATA_SIZE);
    return true;
}

// A valid 26-bit frame (preamble + Wiegand + parity + CRC-8/Maxim)
static const uint8_t pyramid_factory_data[PYRAMID_DATA_SIZE] = {
    0x00, 0x01, 0x01, 0x4A, 0x3E, 0x01, 0x01, 0x01,
    0x01, 0x01, 0x01, 0x4A, 0xE3, 0x5E, 0x7F, 0x4F,
};

// ---------------------------------------------------------------------------
// Reader / decoder
//
// FSK demod (fsk_feed) yields one raw bit per RF/50 window; bits accumulate in
// a ring buffer. We scan for the 24-bit Pyramid preamble {0x15 zeros, 1, 0x7
// zeros, 1} and validate a candidate 128-bit frame three ways before accepting
// it: 24-bit preamble, odd parity on every 8-bit group (bits 8..127), and a
// CRC-8/Maxim trailer over the 13 payload bytes. With all three gates a false
// positive is effectively impossible, so a single frame match is enough.
// ---------------------------------------------------------------------------

// 24-bit preamble: fifteen 0s, a 1, seven 0s, a 1 (matches Proxmark detectPyramid)
static const uint8_t PYRAMID_PREAMBLE[24] = {
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1,
    0, 0, 0, 0, 0, 0, 0, 1,
};

// Reads n bits MSB-first from bits[off] into an integer.
static uint32_t bits_to_u32(const uint8_t *bits, uint16_t off, uint8_t n) {
    uint32_t v = 0;
    for (uint8_t i = 0; i < n; i++) {
        v = (v << 1) | (bits[off + i] & 1u);
    }
    return v;
}

// CRC-8/Maxim (Dallas 1-Wire): poly 0x31 reflected (0x8C), init 0x00.
static uint8_t pyramid_crc8_maxim(const uint8_t *data, uint8_t len) {
    uint8_t crc = 0;
    for (uint8_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (uint8_t b = 0; b < 8; b++) {
            crc = (crc & 1u) ? (uint8_t)((crc >> 1) ^ 0x8Cu) : (uint8_t)(crc >> 1);
        }
    }
    return crc;
}

// The same checks as pyramid_scan(), on a whole frame
static bool pyramid_decode(const uint8_t *frame, uint8_t *data) {
    if (frame[0] != 0x00 || frame[1] != 0x01 || frame[2] != 0x01 || pyramid_crc8_maxim(frame + 2, 13) != frame[15]) {
        return false;
    }
    for (uint8_t i = 3; i < PYRAMID_DATA_SIZE; i++) {
        if ((__builtin_popcount(frame[i]) & 1u) == 0u) {
            return false;
        }
    }
    memcpy(data, frame, PYRAMID_DATA_SIZE);
    return true;
}

static void pyramid_reset_bits(pyramid_codec_t *d) {
    d->bit_len = 0;
}

static inline void pyramid_push_bit(pyramid_codec_t *d, uint8_t bit) {
    if (d->bit_len < PYRAMID_MAX_BITS) {
        d->bits[d->bit_len++] = bit;
        return;
    }
    // Buffer full: drop the oldest bit and append the new one
    memmove(d->bits, d->bits + 1, PYRAMID_MAX_BITS - 1);
    d->bits[PYRAMID_MAX_BITS - 1] = bit;
}

// Validates and unpacks the 128-bit frame whose preamble starts at idx.
// Requires idx + 128 <= bit_len. On success packs the raw 16 bytes into d->data.
static bool pyramid_try_decode(pyramid_codec_t *d, uint16_t idx) {
    const uint8_t *b = d->bits;

    // Odd parity on every 8-bit group of bits 8..127 (15 groups, 7 data + 1 parity)
    for (uint16_t g = idx + 8; g < idx + 128; g += 8) {
        uint32_t grp = bits_to_u32(b, g, 8);
        if ((__builtin_popcount(grp) & 1u) == 0u) {
            return false;  // group must have odd parity
        }
    }

    // CRC-8/Maxim over the 13 payload bytes (bits 16..119) vs trailer (bits 120..127)
    uint8_t cs[13];
    for (uint8_t i = 0; i < 13; i++) {
        cs[i] = (uint8_t)bits_to_u32(b, (uint16_t)(idx + 16 + i * 8), 8);
    }
    uint8_t checksum = (uint8_t)bits_to_u32(b, (uint16_t)(idx + 120), 8);
    if (pyramid_crc8_maxim(cs, 13) != checksum) {
        return false;
    }

    // Valid: pack the raw 128-bit frame MSB-first into the 16-byte output
    for (uint8_t i = 0; i < PYRAMID_DATA_SIZE; i++) {
        d->data[i] = (uint8_t)bits_to_u32(b, (uint16_t)(idx + i * 8), 8);
    }
    return true;
}

// Scans the bit buffer for a valid frame anchored on the 24-bit preamble.
static bool pyramid_scan(pyramid_codec_t *d) {
    if (d->bit_len < PYRAMID_RAW_BITS) return false;

    for (uint16_t i = 0; (uint16_t)(i + PYRAMID_RAW_BITS) <= d->bit_len; i++) {
        bool pre_ok = true;
        for (uint8_t k = 0; k < sizeof(PYRAMID_PREAMBLE); k++) {
            if ((d->bits[i + k] & 1u) != PYRAMID_PREAMBLE[k]) {
                pre_ok = false;
                break;
            }
        }
        if (!pre_ok) continue;
        if (pyramid_try_decode(d, i)) {
            return true;
        }
    }
    return false;
}

static void pyramid_decoder_start(void *codec, uint8_t format_hint) {
    (void)format_hint;
    pyramid_codec_t *d = (pyramid_codec_t *)codec;
    d->bit_len = 0;
    memset(d->bits, 0, sizeof(d->bits));
    memset(d->data, 0, sizeof(d->data));
}

static bool pyramid_decoder_feed(void *codec, uint16_t val) {
    pyramid_codec_t *d = (pyramid_codec_t *)codec;
    if (!d || !d->modem) return false;

    bool bit = false;
    if (!fsk_feed(d->modem, val, &bit)) {
        return false;
    }

    pyramid_push_bit(d, (uint8_t)(bit ? 1u : 0u));

    if (d->bit_len >= PYRAMID_RAW_BITS) {
        if (pyramid_scan(d)) {
            pyramid_reset_bits(d);
            return true;
        }
    }
    return false;
}

const protocol pyramid = {
    .tag_type = TAG_TYPE_FARPOINTE_PYRAMID,
    .data_size = PYRAMID_DATA_SIZE,
    .alloc = (codec_alloc)pyramid_codec_alloc,
    .free = (codec_free)pyramid_codec_free,
    .get_data = (codec_get_data)pyramid_get_data,
    .mod = {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .flags = LF_MODF_FSK_EDGE_SET(LF_FSK_CEIL),
        .frame_bits = PYRAMID_RAW_BITS,
    },
    .encode = pyramid_encode,
    .factory_data = pyramid_factory_data,
    .decoder = {
        .start = (decoder_start)pyramid_decoder_start,
        .feed  = (decoder_feed)pyramid_decoder_feed,
    },
    .decode = pyramid_decode,
};
