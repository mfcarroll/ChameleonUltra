"""C code that turns a PSK card's levels into ADC samples, for the PSK reader's tests."""

from lf_host_card import CARDS, READER, SOURCES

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
