#!/usr/bin/env python3
"""
Host tests for the shared FSK reader.

Each card is rendered by the modulators the emulation uses, turned into ADC samples and read back.
"""

import unittest

from lf_host import compile_and_run
from lf_host_card import (
    CARDS,
    CFLAGS,
    LOOP,
    LOOP_CFLAGS,
    LOOP_HEADERS,
    READER,
    SOURCES,
)

FSK = (
    r"""
#include "../../reader/lf/lf_fsk_demod.h"
"""
    + CARDS
    + r"""
typedef struct {
    double start;      // the carrier cycle of the loop the read starts at
    double clock;      // the card's clock relative to the reader's
    double amplitude;  // half the difference between the two levels, in ADC counts
    double noise;      // the noise's standard deviation, in ADC counts
    double dc;
    bool inverted;
} capture_t;

static double gauss(void) {
    double sum = 0;
    for (uint8_t i = 0; i < 12; i++) {
        sum += random_below(1000000) / 1e6;
    }
    return sum - 6;
}

// The antenna smooths the level over a few carrier cycles
typedef struct {
    double level;
} antenna_t;
static uint16_t sample_air(const air_t *air, const capture_t *c, antenna_t *antenna, uint32_t t) {
    const uint32_t cycle = (uint32_t)fmod(c->start + t * c->clock, air->cycles);
    const double level = air->level[cycle] != c->inverted ? c->amplitude : -c->amplitude;
    antenna->level += (level - antenna->level) * 0.4;
    const double value = c->dc + antenna->level + c->noise * gauss();
    return (uint16_t)(value < 0 ? 0 : value > 16383 ? 16383 : value);
}

// The cycles until the reader reports a card, or 0
static uint32_t read_air(const protocol *reader, const air_t *air, capture_t c, uint8_t *data) {
    lf_fsk_demod_t demod;
    assert(lf_fsk_demod_start(&demod, reader));
    antenna_t antenna = {0};
    uint32_t found = 0;
    for (uint32_t t = 1; t < read_cycles(reader) && !found; t++) {
        found = lf_fsk_demod_feed(&demod, sample_air(air, &c, &antenna, t), data) ? t : 0;
    }
    lf_fsk_demod_stop(&demod);
    return found;
}

static const struct {
    uint8_t div_0;
    uint8_t div_1;
    uint8_t flags;
} subcarriers[] = {
    {8, 10, 0}, {10, 8, 0}, {5, 8, 0}, {8, 5, 0}, {8, 10, LF_MODF_INVERT}, {8, 10, LF_MODF_FSK_EDGE_SET(LF_FSK_CEIL)},
};
static const uint8_t rates[] = {40, 50, 64, 100, 128};
#define COUNT(array) (sizeof(array) / sizeof((array)[0]))

static protocol fsk_type(size_t subcarrier, uint8_t bit_cycles, uint16_t frame_bits) {
    return card_type((lf_modulation_t) {
        .modulation = LF_MODULATION_FSK, .bit_cycles = bit_cycles, .sub_div_0 = subcarriers[subcarrier].div_0,
        .sub_div_1 = subcarriers[subcarrier].div_1, .flags = subcarriers[subcarrier].flags, .frame_bits = frame_bits,
    });
}
"""
)

READ = (
    FSK
    + r"""
static const uint16_t lengths[] = {64, 96, 128, 224};
static uint32_t reads;
static uint32_t failed;
static uint32_t slowest;  // in hundredths of a frame

static void read_one(const protocol *p, const air_t *air, const uint8_t *card, capture_t c) {
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    memset(data, 0xEE, sizeof(data));
    const uint32_t cycles = read_air(p, air, c, data);
    reads++;
    if (cycles == 0) {
        failed++;
        fprintf(stderr, "fc/%u fc/%u flags %u RF/%u %u bits start %.1f noise %.0f clock %.4f: no card\n", p->mod.sub_div_0,
               p->mod.sub_div_1, p->mod.flags, p->mod.bit_cycles, p->mod.frame_bits, c.start, c.noise, c.clock);
        return;
    }
    assert(memcmp(data, card, p->data_size) == 0 && data[p->data_size] == 0xEE);
    const uint32_t frames = 100 * cycles / ((uint32_t)p->mod.frame_bits * p->mod.bit_cycles);
    slowest = frames > slowest ? frames : slowest;
}

int main(void) {
    for (size_t s = 0; s < COUNT(subcarriers); s++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            for (size_t l = 0; l < COUNT(lengths); l++) {
                const protocol p = fsk_type(s, rates[r], lengths[l]);
                uint8_t card[CARD_DATA_MAX];
                random_card(card, p.data_size);
                const air_t air = air_from_card(&p, card);
                // Every start within a bit, in both polarities. The first case also starts at every bit.
                const bool all = s == 0 && rates[r] == 50 && lengths[l] == 96;
                for (uint32_t start = 0; start < (all ? air.cycles : rates[r]); start += all ? 1 : 3) {
                    read_one(&p, &air, card, (capture_t) {start, 1.0, 1000, 0, 8000, start % 2});
                }
                // Noise, a weak card, and a clock that is 0.05% off
                // At RF/40, a bit is too short to tell fc/5 from fc/8 in much noise
                const double noise = rates[r] < 50 ? 100 : 333;
                for (uint8_t i = 0; i < 4; i++) {
                    const double start = random_below(air.cycles * 10) / 10.0;
                    read_one(&p, &air, card, (capture_t) {start, 1.0, 1000, noise, 8000, i % 2});
                    read_one(&p, &air, card, (capture_t) {start, 1.0, 20, 5, 12000, i % 2});
                    read_one(&p, &air, card, (capture_t) {start, i % 2 ? 1.0005 : 0.9995, 1000, 200, 8000, i % 2});
                }
                free(air.level);
            }
        }
    }
    printf("%u reads, %u failed, slowest %u.%02u frames\n", reads, failed, slowest / 100, slowest % 100);
    return failed != 0;
}
"""
)

NOISE = (
    FSK
    + r"""
int main(void) {
    uint32_t tries = 0;
    uint32_t wrong = 0;
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    for (size_t s = 0; s < COUNT(subcarriers); s++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            const protocol reader = fsk_type(s, rates[r], 96);
            for (size_t other = 0; other < COUNT(rates); other++) {
                // Another rate, another length at the same rate, random bits, and an ASK card
                protocol types[] = {
                    fsk_type((s + other) % COUNT(subcarriers), rates[other], 64),
                    fsk_type(s, rates[r], other % 2 ? 64 : 224),
                    fsk_type(s, rates[r], 96),
                    card_type((lf_modulation_t) {
                        .modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 96,
                    }),
                };
                for (size_t t = 0; t < COUNT(types); t++) {
                    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
                    uint8_t card[CARD_DATA_MAX];
                    random_card(card, types[t].data_size);
                    if (t == 2) {
                        random_card(frame, sizeof(frame));
                    } else {
                        types[t].encode(card, frame);
                    }
                    const air_t air = air_from_frame(&types[t].mod, frame);
                    const double start = random_below(air.cycles);
                    wrong += read_air(&reader, &air, (capture_t) {start, 1.0, 1000, 100, 8000, false}, data) != 0;
                    tries++;
                    free(air.level);
                }
                // No card: noise around a steady level
                uint8_t steady = 0;
                const air_t none = {&steady, 1};
                wrong += read_air(&reader, &none, (capture_t) {0, 1.0, 0, 50, 8000, false}, data) != 0;
                tries++;
            }
        }
    }
    printf("other cards and noise: %u of %u reported\n", wrong, tries);
    return wrong != 0;
}
"""
)

WEAK = (
    FSK
    + r"""
// Without a checksum, only the reader keeps a misread bit out of the card
static bool weak_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != card_preamble) {
        return false;
    }
    memcpy(data, frame + 2, 96 / 8 - 3);
    return true;
}

int main(void) {
    uint32_t wrong = 0;
    uint32_t reads = 0;
    uint32_t missed = 0;
    for (size_t s = 0; s < 3; s += 2) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            protocol p = fsk_type(s, rates[r], 96);
            p.decode = weak_decode;
            for (uint8_t i = 0; i < 4; i++) {
                uint8_t card[CARD_DATA_MAX];
                uint8_t data[LF_PROTOCOL_DATA_MAX];
                random_card(card, p.data_size);
                const air_t air = air_from_card(&p, card);
                for (uint32_t start = 0; start < rates[r]; start++) {
                    const uint32_t offset = random_below(96) * rates[r];
                    const double noise = i % 2 ? 100 : 0;
                    const uint32_t found = read_air(&p, &air, (capture_t) {offset + start, 1.0, 1000, noise, 8000, 0}, data);
                    reads++;
                    missed += found == 0;
                    wrong += found && memcmp(data, card, p.data_size) != 0;
                }
                free(air.level);
            }
        }
    }
    fprintf(stderr, "no checksum: %u reads, %u wrong, %u missed\n", reads, wrong, missed);
    return wrong != 0 || missed != 0;
}
"""
)

THREE_FRAMES = (
    WEAK[: WEAK.index("int main(void)")]
    + r"""
// A T5577's subcarrier runs on across the bit boundaries, so its phase in a bit differs from frame to frame. One of the
// two streams often misses the first frame.
static uint32_t read_t5577(const protocol *p, const uint8_t *frame, uint32_t start, double phase, uint8_t *data) {
    lf_fsk_demod_t demod;
    assert(lf_fsk_demod_start(&demod, p));
    double antenna = 0;
    uint32_t found = 0;
    for (uint32_t t = 1; t < read_cycles(p) && !found; t++) {
        double level = 1;
        if (t >= start) {
            const uint32_t bit = (t - start) / p->mod.bit_cycles % p->mod.frame_bits;
            level = phase < 0.5 ? 1 : -1;
            phase = fmod(phase + 1.0 / (lf_bit_get(frame, bit) ? p->mod.sub_div_1 : p->mod.sub_div_0), 1);
        }
        antenna += (level - antenna) * 0.4;
        found = lf_fsk_demod_feed(&demod, (uint16_t)(8000 + 1000 * antenna + 100 * gauss()), data) ? t : 0;
    }
    lf_fsk_demod_stop(&demod);
    return found;
}

int main(void) {
    protocol p = fsk_type(0, 50, 96);
    p.decode = weak_decode;
    p.three_frames = true;
    uint32_t missed = 0;
    for (uint32_t start = 400; start < 450; start++) {
        for (uint8_t i = 0; i < 20; i++) {
            uint8_t card[CARD_DATA_MAX];
            uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
            uint8_t data[LF_PROTOCOL_DATA_MAX];
            random_card(card, p.data_size);
            assert(p.encode(card, frame));
            const uint32_t found = read_t5577(&p, frame, start, i / 20.0, data);
            assert(!found || memcmp(data, card, p.data_size) == 0);
            missed += found == 0;
        }
    }
    fprintf(stderr, "three frames: %u of 1000 missed\n", missed);
    return missed != 0;
}
"""
)

RULES = (
    FSK
    + r"""
int main(void) {
    lf_fsk_demod_t d;
    protocol p = fsk_type(0, 50, 96);
    assert(lf_fsk_demod_start(&d, &p));
    lf_fsk_demod_stop(&d);
    lf_fsk_demod_stop(&d);
    lf_modulation_t bad[8];
    for (size_t i = 0; i < COUNT(bad); i++) {
        bad[i] = p.mod;
    }
    bad[0].modulation = LF_MODULATION_ASK;
    bad[1].bit_cycles = 0;
    bad[2].bit_cycles = 129;
    bad[3].sub_div_0 = 0;
    bad[4].sub_div_1 = 0;
    bad[5].sub_div_1 = bad[5].sub_div_0;
    bad[6].frame_bits = 0;
    bad[7].frame_bits = LF_FRAME_MAX_BITS + 1;
    for (size_t i = 0; i < COUNT(bad); i++) {
        p.mod = bad[i];
        assert(!lf_fsk_demod_start(&d, &p));
        lf_fsk_demod_stop(&d);
    }
    const protocol too_large = {.data_size = LF_PROTOCOL_DATA_MAX + 1, .mod = fsk_type(0, 50, 96).mod, .decode = decode_96};
    assert(!lf_fsk_demod_start(&d, &too_large));
    lf_fsk_demod_stop(&d);
    protocol no_decode = fsk_type(0, 50, 96);
    no_decode.decode = NULL;
    assert(!lf_fsk_demod_start(&d, &no_decode));
    lf_fsk_demod_stop(&d);
    return 0;
}
"""
)

READ_LOOP = (
    FSK
    + LOOP
    + r"""
#define BATCH 2048
static nrf_saadc_value_t buffers[2][BATCH];
static lf_adc_callback_t callback;
void lf_125khz_radio_saadc_enable(lf_adc_callback_t cb) { callback = cb; }
void lf_125khz_radio_saadc_disable(void) { callback = NULL; }

static air_t air;
static capture_t capture;
static antenna_t antenna;
static uint32_t now;
static uint32_t batches_per_pass;
static bool negative;
static uint32_t lost_batch;  // the number of a batch that never reaches the reader. 0: none
void bsp_wdt_feed(void) {
    assert(field_on && callback != NULL);
    for (uint32_t b = 0; b < batches_per_pass; b++) {
        nrf_saadc_value_t *buffer = buffers[now / BATCH % 2];
        for (uint32_t i = 0; i < BATCH; i++) {
            const uint16_t sample = air.level == NULL ? 0 : sample_air(&air, &capture, &antenna, now);
            buffer[i] = negative ? -3 : (nrf_saadc_value_t)sample;
            now++;
        }
        callback(buffer, BATCH);
        // Two batches in a row, before the read loop runs: the first one is lost
        b -= lost_batch != 0 && now / BATCH == lost_batch;
    }
    timer.time = now / 125;
}

static bool read_card(const protocol *p, const uint8_t *card, uint32_t batches) {
    uint8_t *data = malloc(p->data_size);
    now = 0;
    batches_per_pass = batches;
    const bool found = lf_fsk_read(p, data, 500);
    assert(!field_on && callback == NULL);
    assert(!found || memcmp(data, card, p->data_size) == 0);
    free(data);
    return found;
}

int main(void) {
    const protocol p = fsk_type(0, 50, 96);
    uint8_t card[CARD_DATA_MAX];
    random_card(card, p.data_size);
    air = air_from_card(&p, card);
    capture = (capture_t) {123, 1.0, 1000, 50, 8000, false};
    assert(read_card(&p, card, 1));
    // One batch lost: the read takes at most three frames after it, and it stops as soon as it has the card
    for (lost_batch = 1; lost_batch < 7; lost_batch++) {
        assert(read_card(&p, card, 1));
        assert(now < (lost_batch + 2) * BATCH + 3 * 96 * 50);
    }
    lost_batch = 0;
    // Every other batch lost: no whole frame arrives
    assert(!read_card(&p, card, 2));
    // No card, and samples below zero
    air_t card_air = air;
    air.level = NULL;
    assert(!read_card(&p, card, 1) && timer.time > 500);
    negative = true;
    assert(!read_card(&p, card, 1));
    free(card_air.level);
    // A type that this reader can't read leaves the field off
    assert(!read_card(&(protocol) {.mod = p.mod}, card, 1));
    return 0;
}
"""
)

FSK_SOURCES = (*SOURCES, READER + "lf_fsk_demod.c", "utils/fskdemod.c")


def run(source):
    return compile_and_run(source, sources=FSK_SOURCES, cflags=CFLAGS)


class TestLfFskReader(unittest.TestCase):
    def test_reads_every_start_and_polarity(self):
        print(run(READ), end="")

    def test_reports_no_wrong_card(self):
        print(run(NOISE), end="")

    def test_misread_bits(self):
        run(WEAK)

    def test_reads_three_frames_of_a_t5577(self):
        run(THREE_FRAMES)

    def test_refuses_other_types(self):
        run(RULES)

    def test_read_loop(self):
        compile_and_run(
            READ_LOOP,
            sources=(
                *FSK_SOURCES,
                READER + "lf_adc_stream.c",
                READER + "lf_fsk_data.c",
            ),
            cflags=LOOP_CFLAGS,
            headers=LOOP_HEADERS,
        )


if __name__ == "__main__":
    unittest.main()
