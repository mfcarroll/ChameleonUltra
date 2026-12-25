"""C code that turns a PSK card's levels into ADC samples, for the PSK reader's tests."""

from lf_host_card import CARDS, LOOP, LOOP_HEADERS, READER, SOURCES

DELAY_HEADER = "#pragma once\n#include <stdint.h>\nvoid bsp_delay_ms(uint16_t nms);\n"

PSK_SOURCES = (*SOURCES, READER + "lf_psk_demod.c")

PSK = (
    r"""
#include "../../reader/lf/lf_psk_demod.h"
"""
    + CARDS
    + r"""
#define COUNT(array) (sizeof(array) / sizeof((array)[0]))

// One loop of a card, as the antenna shows it: STEPS values in every carrier cycle, from -1 to 1
#define STEPS 8
typedef struct {
    float *value;
    uint32_t count;
} antenna_t;

// The antenna smooths the level over a few carrier cycles. There are STEPS levels in every cycle.
static antenna_t antenna_from_levels(const uint8_t *level_steps, uint32_t count) {
    antenna_t a = {.value = malloc(count * sizeof(float)), .count = count};
    double level = 0;
    // The first pass only settles the level
    for (uint32_t i = 0; i < 2 * count; i++) {
        level += ((level_steps[i % count] ? 1 : -1) - level) * 0.062;
        a.value[i % count] = (float)level;
    }
    return a;
}

static antenna_t antenna_from_frame(const lf_modulation_t *mod, const uint8_t *frame) {
    // One entry per PSK bit, as the firmware plays it
    static nrf_pwm_values_wave_form_t entries[6144];
    lf_wave_t w = {.v = entries, .cap = 6144, .ticks_per_cycle = STEPS, .allow_repeats = true};
    assert(lf_wave_render(mod, frame, &w));
    uint8_t *levels = lf_host_wave_levels(&w);
    const antenna_t a = antenna_from_levels(levels, lf_host_wave_ticks(&w));
    free(levels);
    return a;
}

static antenna_t antenna_from_card(const protocol *p, const uint8_t *data) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(p->encode(data, frame));
    return antenna_from_frame(&p->mod, frame);
}

static double gauss(void) {
    static float values[1 << 16];
    static bool ready;
    if (!ready) {
        for (size_t i = 0; i < COUNT(values); i++) {
            double sum = -6;
            for (uint8_t j = 0; j < 12; j++) {
                sum += random_below(1000000) / 1e6;
            }
            values[i] = (float)sum;
        }
        ready = true;
    }
    return values[random_below(COUNT(values))];
}

typedef struct {
    double start;      // the carrier cycle of the loop the read starts at
    double point;      // where in the carrier cycle the ADC samples, from 0 to 1
    double ppm;        // the card's clock relative to the reader's
    double amplitude;  // half the difference between the two levels, in ADC counts
    double noise;      // the noise's standard deviation, in ADC counts
    double step;       // the amplitude changes by this factor, and the level by a quarter of it, every STEP_CYCLES
} capture_t;
#define STEP_CYCLES 10000

static uint16_t sample_antenna(const antenna_t *a, const capture_t *c, double t) {
    const double at = fmod((c->start + (t + c->point) * (1 + c->ppm / 1e6)) * STEPS, a->count);
    const bool stepped = c->step != 0 && (uint32_t)t / STEP_CYCLES % 2;
    const double amplitude = stepped ? c->amplitude * c->step : c->amplitude;
    const double level = 8000 + (stepped ? c->amplitude * c->step / 4 : 0);
    const double value = level + amplitude * a->value[(uint32_t)at] + (c->noise > 0 ? c->noise * gauss() : 0);
    return (uint16_t)(value < 0 ? 0 : value > 16383 ? 16383 : value);
}

static protocol psk_type(uint8_t coding, uint8_t bit_cycles, uint16_t frame_bits) {
    return card_type((lf_modulation_t) {
        .modulation = LF_MODULATION_PSK, .coding = coding, .bit_cycles = bit_cycles, .sub_div_0 = 2,
        .flags = coding == LF_PSK_1 ? 0 : LF_MODF_TWICE, .frame_bits = frame_bits,
    });
}
"""
)

# For the read loop: a field, an ADC with a sample point, and a tag. `now` counts carrier cycles since the field started.
PSK_LOOP_SOURCES = (*PSK_SOURCES, READER + "lf_adc_stream.c", READER + "lf_psk_data.c")
PSK_LOOP_HEADERS = {**LOOP_HEADERS, "bsp_delay.h": DELAY_HEADER}
PSK_LOOP = (
    LOOP
    + r"""
#define BATCH 2048
static nrf_saadc_value_t buffers[2][BATCH];
static uint8_t next_buffer;
static lf_adc_callback_t callback;
static uint8_t point;
static uint32_t now;

static const antenna_t *tag;  // NULL: no tag
static const antenna_t *weak_tag[4];  // what the points 24, 56, 88 and 120 show instead of the tag, if set
static const antenna_t *turns[2];     // if set, these tags take turns, one for each choice of a point
static uint32_t starts;
static float no_tag[STEPS];
static const antenna_t none = {no_tag, STEPS};
static uint32_t tag_from;     // the tag starts in this cycle
static uint32_t tag_until;    // and leaves in this one. 0: it stays
static capture_t capture;     // its sample point has no effect here
static uint32_t late_batch;   // the read loop misses the batch with this number. 0: none, UINT32_MAX: every second one
static uint32_t batches;
static uint32_t lost_sample;  // one in so many batches is followed by a sample that the ADC misses. 0: none

void bsp_delay_ms(uint16_t ms) { now += ms * 125; }
void lf_125khz_radio_saadc_phase_set(uint8_t ticks) {
    // The setting only applies when the ADC starts
    assert(callback == NULL && ticks < 128);
    point = ticks;
    // Four starts to choose a point, and one to read at it
    if (turns[0] != NULL && ticks != 0) {
        tag = turns[starts++ / 5 % 2];
    }
}
void lf_125khz_radio_saadc_enable(lf_adc_callback_t cb) {
    assert(field_on && callback == NULL);
    // The time to set up the ADC isn't a whole number of subcarrier periods
    now += 20 + random_below(200);
    callback = cb;
}
void lf_125khz_radio_saadc_disable(void) { callback = NULL; }

static void play_batch(void) {
    nrf_saadc_value_t *buffer = buffers[next_buffer];
    next_buffer = !next_buffer;
    capture.point = point / 128.0;
    const antenna_t *shown = point >= 24 && weak_tag[(point - 24) / 32] != NULL ? weak_tag[(point - 24) / 32] : tag;
    for (uint32_t i = 0; i < BATCH; i++, now++) {
        const bool present = tag != NULL && now >= tag_from && (tag_until == 0 || now < tag_until);
        buffer[i] = (nrf_saadc_value_t)sample_antenna(present ? shown : &none, &capture, now);
    }
    if (lost_sample != 0 && random_below(lost_sample) == 0) {
        now++;
    }
    batches++;
    callback(buffer, BATCH);
}

// Runs once in every pass of the read loop
void bsp_wdt_feed(void) {
    assert(field_on && callback != NULL);
    play_batch();
    if (late_batch == UINT32_MAX || (late_batch != 0 && batches == late_batch)) {
        play_batch();
    }
    timer.time = now / 125;
}

// Reads the tag as the scan command does. Returns the time in ms, or 0 without a card.
static uint32_t scan_tag(const protocol *p, uint8_t *data) {
    now = 0;
    batches = 0;
    starts = 0;
    const uint32_t ms = LF_PSK_CHOICES * lf_frame_timeout_ms(p, 500);
    const bool found = lf_psk_read(p, data, ms < LF_PSK_TIMEOUT_MAX_MS ? ms : LF_PSK_TIMEOUT_MAX_MS);
    assert(!field_on && callback == NULL && point == 0);
    return found ? timer.time : 0;
}
"""
)
