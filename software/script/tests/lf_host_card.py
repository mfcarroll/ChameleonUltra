"""C code that the LF reader tests share: made-up card types, a random generator and a source of rendered cards."""

from lf_host import SOURCE_ROOT

READER = "../../reader/lf/"

CARDS = r"""
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"
#include "utils/lf_bits.h"

static uint32_t random_state = 1;
static uint32_t random_below(uint32_t limit) {
    random_state ^= random_state << 13;
    random_state ^= random_state >> 17;
    random_state ^= random_state << 5;
    return random_state % limit;
}

// A made-up card: a preamble of 16 bits, data up to the last 8 bits, and a CRC-8 of the data
static uint16_t card_preamble = 0xFA2C;
#define CARD_DATA_MAX (LF_FRAME_MAX_BYTES - 3)
static uint8_t card_crc(const uint8_t *data, uint8_t size) {
    uint8_t crc = 0x5A;
    for (uint8_t i = 0; i < size; i++) {
        crc ^= data[i];
        for (uint8_t bit = 0; bit < 8; bit++) {
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80) ? 0x07 : 0));
        }
    }
    return crc;
}

#define CARD_CODEC(bits)                                                                          \
    static bool encode_##bits(const uint8_t *data, uint8_t *frame) {                              \
        lf_bits_set(frame, 0, 16, card_preamble);                                                 \
        memcpy(frame + 2, data, bits / 8 - 3);                                                    \
        frame[bits / 8 - 1] = card_crc(data, bits / 8 - 3);                                       \
        return true;                                                                              \
    }                                                                                             \
    static bool decode_##bits(const uint8_t *frame, uint8_t *data) {                              \
        if (lf_bits_get(frame, 0, 16) != card_preamble ||                                         \
                frame[bits / 8 - 1] != card_crc(frame + 2, bits / 8 - 3)) {                       \
            return false;                                                                         \
        }                                                                                         \
        memcpy(data, frame + 2, bits / 8 - 3);                                                    \
        return true;                                                                              \
    }
CARD_CODEC(64)
CARD_CODEC(96)
CARD_CODEC(128)
CARD_CODEC(224)

static protocol card_type(lf_modulation_t mod) {
    const protocol p = {
        .tag_type = TAG_TYPE_UNDEFINED,
        .data_size = mod.frame_bits / 8 - 3,
        .mod = mod,
        .encode = mod.frame_bits == 64 ? encode_64 : mod.frame_bits == 96 ? encode_96
                  : mod.frame_bits == 128 ? encode_128 : encode_224,
        .decode = mod.frame_bits == 64 ? decode_64 : mod.frame_bits == 96 ? decode_96
                  : mod.frame_bits == 128 ? decode_128 : decode_224,
    };
    return p;
}

// One loop of a card's waveform: a level for every carrier cycle
typedef struct {
    uint8_t *level;
    uint32_t cycles;
} air_t;

static air_t air_from_frame(const lf_modulation_t *mod, const uint8_t *frame) {
    static nrf_pwm_values_wave_form_t entries[4096];
    lf_wave_t w = {.v = entries, .cap = 4096, .ticks_per_cycle = 1};
    assert(lf_wave_render(mod, frame, &w));
    return (air_t) {lf_host_wave_levels(&w), lf_host_wave_ticks(&w)};
}

static air_t air_from_card(const protocol *p, const uint8_t *data) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(p->encode(data, frame));
    return air_from_frame(&p->mod, frame);
}

static void random_card(uint8_t *data, uint8_t size) {
    for (uint8_t i = 0; i < size; i++) {
        data[i] = (uint8_t)random_below(256);
    }
}

// The time a read may take, in carrier cycles: lf_frame_timeout_ms() with the default 500 ms
static uint32_t read_cycles(const protocol *p) {
    return lf_frame_timeout_ms(p, 500) * 125;
}
"""

SOURCES = (
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
    READER + "lf_frame_check.c",
)
CFLAGS = (
    "-O2",
    "-fsanitize=address,undefined",
    "-fno-sanitize-recover=all",
    "-Wno-unused-function",
    "-Wno-unused-const-variable",
)

# For a reader's read loop. The test's bsp_wdt_feed() runs once in every pass of the loop, so it can play the interrupts
# and the clock.
LOOP_CFLAGS = (*CFLAGS, f"-I{SOURCE_ROOT}/bsp")
LOOP_HEADERS = {
    "nrfx_pwm.h": "#pragma once\ntypedef struct { int unused; } nrfx_pwm_t;\n",
    "ble_main.h": r"""
#pragma once
#include <stddef.h>
#include <stdint.h>
typedef int16_t nrf_saadc_value_t;
typedef void (*lf_adc_callback_t)(nrf_saadc_value_t *, size_t);
""",
}
LOOP = r"""
#include "bsp_time.h"
#include "bsp_wdt.h"
#include "../../reader/lf/lf_reader_data.h"
#include "../../reader/lf/lf_125khz_radio.h"

static autotimer timer;
static bool field_on;
autotimer *bsp_obtain_timer(uint32_t start_value) {
    timer.time = start_value;
    return &timer;
}
void bsp_return_timer(autotimer *t) { assert(t == &timer); }
void start_lf_125khz_radio(void) { field_on = true; }
void stop_lf_125khz_radio(void) { field_on = false; }
"""
