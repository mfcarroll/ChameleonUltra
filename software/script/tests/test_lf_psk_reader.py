#!/usr/bin/env python3
"""
Host tests for the shared PSK reader.

The cards come from the modulators the emulation uses, and from Proxmark3's own simulation.
"""

import unittest

from lf_host import compile_and_run
from lf_host_card import CFLAGS, LOOP_CFLAGS, READER
from lf_host_psk import PSK, PSK_LOOP, PSK_LOOP_HEADERS, PSK_LOOP_SOURCES, PSK_SOURCES

DEMOD = (
    PSK
    + r"""
// The cycles until the demodulator reports a card, or 0. There is time for five frames after the bit boundary.
static uint32_t read_antenna(const protocol *reader, const antenna_t *a, capture_t c, uint8_t *data) {
    lf_psk_demod_t demod;
    assert(lf_psk_demod_start(&demod, reader));
    const uint32_t limit = (64 + 5u * reader->mod.frame_bits) * reader->mod.bit_cycles;
    for (uint32_t t = 0; t < limit; t++) {
        if (lf_psk_demod_feed(&demod, sample_antenna(a, &c, t), data)) {
            return t + 1;
        }
    }
    return 0;
}

static const uint8_t codings[] = {LF_PSK_1, LF_PSK_2};
static const uint8_t rates[] = {16, 32, 40, 50, 64, 100, 128};
static const uint16_t lengths[] = {64, 96, 128, 224};
// Where the test antenna shows the subcarrier best. The read loop looks for this point.
#define BEST 0.9
"""
)

READ = (
    DEMOD
    + r"""
static uint32_t reads;
static uint32_t failed;
static uint32_t slowest;  // in hundredths of a frame, without the 64 bits that find the bit boundary

static void read_one(const protocol *p, const antenna_t *a, const uint8_t *card, capture_t c) {
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    memset(data, 0xEE, sizeof(data));
    const uint32_t cycles = read_antenna(p, a, c, data);
    reads++;
    if (cycles == 0) {
        failed++;
        fprintf(stderr, "PSK%u RF/%u %u bits start %.1f amplitude %.0f noise %.0f: no card\n", p->mod.coding,
                p->mod.bit_cycles, p->mod.frame_bits, c.start, c.amplitude, c.noise);
        return;
    }
    assert(memcmp(data, card, p->data_size) == 0 && data[p->data_size] == 0xEE);
    const uint32_t frames = 100 * (cycles - 64u * p->mod.bit_cycles) / ((uint32_t)p->mod.frame_bits * p->mod.bit_cycles);
    slowest = frames > slowest ? frames : slowest;
}

int main(void) {
    for (size_t k = 0; k < COUNT(codings); k++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            for (size_t l = 0; l < COUNT(lengths); l++) {
                for (uint8_t inverted = 0; inverted < 2; inverted++) {
                    protocol p = psk_type(codings[k], rates[r], lengths[l]);
                    p.mod.flags |= inverted ? LF_MODF_INVERT : 0;
                    uint8_t card[CARD_DATA_MAX];
                    random_card(card, p.data_size);
                    const antenna_t a = antenna_from_card(&p, card);
                    const uint32_t cycles = a.count / STEPS;
                    // Every start in the loop at RF/16 and RF/32 with 64 bits. The rest start once in every bit position.
                    const bool all = rates[r] <= 32 && lengths[l] == 64;
                    const uint32_t starts = all ? cycles : rates[r];
                    for (uint32_t i = 0; i < starts; i += all ? 1 : 3) {
                        const uint32_t start = all ? i : i + random_below(cycles / rates[r]) * rates[r];
                        read_one(&p, &a, card, (capture_t) {start, BEST, 0, 500, 0, 0});
                    }
                    for (uint8_t i = 0; i < 4; i++) {
                        const uint32_t start = random_below(cycles);
                        // Noise, a weak card, a card at full scale, and a tag that moves
                        read_one(&p, &a, card, (capture_t) {start, BEST, 0, 500, 100, 0});
                        read_one(&p, &a, card, (capture_t) {start, BEST, 0, 20, 4, 0});
                        read_one(&p, &a, card, (capture_t) {start, BEST, 0, 12000, 100, 0});
                        read_one(&p, &a, card, (capture_t) {start, BEST, 0, 500, 20, 0.4});
                    }
                    free(a.value);
                }
            }
        }
    }
    printf("%u reads, %u failed, slowest %u.%02u frames\n", reads, failed, slowest / 100, slowest % 100);
    return failed != 0 || slowest > 410;
}
"""
)

# What Proxmark3's CmdPSKsimTAG() plays for the frame fa2c0123456789df, one bit per carrier cycle: as PSK1 at RF/32, and
# as `lf simpsk -2` at RF/16. The PSK2 frame has an odd number of ones, so it is there twice.
PM3_PSK1 = (
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa55555555aaaaaaaa555555555555555555555555aaaaaaaa55555555aaaaaaaaaaaaaaaa"
    "555555555555555555555555555555555555555555555555555555555555555555555555aaaaaaaa5555555555555555aaaaaaaa55555555"
    "5555555555555555aaaaaaaaaaaaaaaa55555555aaaaaaaa555555555555555555555555aaaaaaaa55555555aaaaaaaa55555555aaaaaaaa"
    "aaaaaaaa5555555555555555aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa555555555555555555555555aaaaaaaa5555555555555555aaaaaaaa"
    "aaaaaaaaaaaaaaaa55555555aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
)
PM3_PSK2 = (
    "aaaa5555aaaa5555aaaaaaaa5555555555555555aaaaaaaa5555aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa555555555555aaaaaaaa"
    "aaaaaaaa5555aaaaaaaa5555555555555555aaaaaaaa55555555aaaa555555555555aaaa5555aaaa5555555555555555aaaaaaaaaaaa5555"
    "aaaa55555555aaaa5555aaaa5555aaaa5555aaaa5555aaaa55555555aaaaaaaaaaaaaaaa55555555aaaa5555555555555555555555555555"
    "555555555555aaaaaaaaaaaa5555555555555555aaaa55555555aaaaaaaaaaaaaaaa55555555aaaaaaaa5555aaaaaaaaaaaa5555aaaa5555"
    "aaaaaaaaaaaaaaaa555555555555aaaa5555aaaaaaaa5555aaaa5555aaaa5555"
)

PM3 = (
    DEMOD
    + f'static const char *const levels[] = {{"{PM3_PSK1}", "{PM3_PSK2}"}};\n'
    + r"""
int main(void) {
    static const uint8_t card[] = {0x01, 0x23, 0x45, 0x67, 0x89};
    static const uint8_t bit_cycles[] = {32, 16};
    uint32_t reads = 0;
    for (size_t k = 0; k < COUNT(codings); k++) {
        const uint32_t cycles = (uint32_t)strlen(levels[k]) * 4;
        uint8_t *steps = malloc(cycles * STEPS);
        for (uint32_t i = 0; i < cycles * STEPS; i++) {
            const uint32_t cycle = i / STEPS;
            steps[i] = (levels[k][cycle / 4] == 'a' ? 0xA : 0x5) >> (3 - cycle % 4) & 1;
        }
        const antenna_t a = antenna_from_levels(steps, cycles * STEPS);
        const protocol p = psk_type(codings[k], bit_cycles[k], 64);
        for (uint32_t start = 0; start < cycles; start++) {
            uint8_t data[LF_PROTOCOL_DATA_MAX];
            assert(read_antenna(&p, &a, (capture_t) {start, BEST, 0, 500, 50, 0}, data));
            assert(memcmp(data, card, sizeof(card)) == 0);
            reads++;
        }
        free(a.value);
        free(steps);
    }
    printf("Proxmark3's levels: %u reads\n", reads);
    return 0;
}
"""
)

OTHERS = (
    DEMOD
    + r"""
// Without a checksum, only the reader keeps a misread bit out of the card
static bool weak_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != card_preamble) {
        return false;
    }
    memcpy(data, frame + 2, 96 / 8 - 3);
    return true;
}

// A card with one valid frame. Some random cards hold the preamble a second time, at another start or inverted.
static void random_unique_card(const protocol *p, uint8_t *card) {
    uint32_t frames;
    do {
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        random_card(card, p->data_size);
        p->encode(card, frame);
        frames = 0;
        for (uint16_t start = 0; start < p->mod.frame_bits; start++) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t turned[LF_FRAME_MAX_BYTES] = {0};
                uint8_t data[LF_PROTOCOL_DATA_MAX];
                for (uint16_t i = 0; i < p->mod.frame_bits; i++) {
                    lf_bit_set(turned, i, lf_bit_get(frame, (start + i) % p->mod.frame_bits) != inverted);
                }
                frames += p->decode(turned, data);
            }
        }
    } while (frames != 1);
}

static uint32_t tries;
static uint32_t wrong;

static void read_other(const protocol *reader, const antenna_t *a, double amplitude, double noise) {
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    const capture_t c = {random_below(a->count / STEPS), random_below(8) / 8.0, 0, amplitude, noise, 0};
    wrong += read_antenna(reader, a, c, data) != 0;
    tries++;
}

int main(void) {
    for (size_t k = 0; k < COUNT(codings); k++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            protocol reader = psk_type(codings[k], rates[r], 96);
            reader.decode = weak_decode;
            for (size_t other = 0; other < COUNT(rates); other++) {
                const protocol types[] = {
                    // Another rate, another length, the other coding, random bits, then ASK and FSK
                    psk_type(codings[k], rates[(r + 1 + other % (COUNT(rates) - 1)) % COUNT(rates)], 96),
                    psk_type(codings[k], rates[r], other % 2 ? 64 : 224),
                    psk_type(codings[1 - k], rates[r], 96),
                    psk_type(codings[k], rates[r], 96),
                    card_type((lf_modulation_t) {
                        .modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = rates[other],
                        .frame_bits = 96,
                    }),
                    card_type((lf_modulation_t) {
                        .modulation = LF_MODULATION_FSK, .bit_cycles = 50, .sub_div_0 = 8, .sub_div_1 = 10,
                        .frame_bits = 96,
                    }),
                };
                for (size_t t = 0; t < COUNT(types); t++) {
                    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
                    uint8_t card[CARD_DATA_MAX];
                    random_card(card, types[t].data_size);
                    types[t].encode(card, frame);
                    if (t == 3) {
                        random_card(frame, sizeof(frame));
                    }
                    const antenna_t a = antenna_from_frame(&types[t].mod, frame);
                    read_other(&reader, &a, 500, 100);
                    free(a.value);
                }
                float steady[STEPS] = {0};
                read_other(&reader, &(antenna_t) {steady, STEPS}, 0, 50);
            }
        }
    }
    printf("other cards and noise: %u of %u reported\n", wrong, tries);

    // A type's own cards without a checksum, up to noise at which some reads fail
    uint32_t right = 0;
    uint32_t misread = 0;
    for (uint32_t i = 0; i < 1500; i++) {
        protocol p = psk_type(codings[i % 2], 32, 96);
        p.decode = weak_decode;
        uint8_t card[CARD_DATA_MAX];
        random_unique_card(&p, card);
        const antenna_t a = antenna_from_card(&p, card);
        uint8_t data[LF_PROTOCOL_DATA_MAX];
        const capture_t c = {random_below(a.count / STEPS), BEST, 0, 500, 50 * (1 + i % 5), 0};
        if (read_antenna(&p, &a, c, data)) {
            const bool same = memcmp(data, card, p.data_size) == 0;
            right += same;
            misread += !same;
        }
        free(a.value);
    }
    printf("no checksum: %u right, %u wrong of 1500\n", right, misread);
    return wrong != 0 || misread != 0 || right < 1300;
}
"""
)

RULES = (
    DEMOD
    + r"""
// Feeds whole frames of PSK1 at RF/32 without noise. Returns the number of the first bit at which a card came out.
static uint32_t feed_bits(lf_frame_check_t *c, const uint8_t *frame, uint16_t bits, uint8_t *data) {
    for (uint16_t i = 0; i < bits; i++) {
        c->cycles += c->p->mod.bit_cycles;
        if (lf_frame_check_bit(c, 0, lf_bit_get(frame, i), data)) {
            return i + 1;
        }
    }
    return 0;
}

int main(void) {
    lf_psk_demod_t d;
    protocol p = psk_type(LF_PSK_1, 32, 96);
    assert(lf_psk_demod_supports(&p) && lf_psk_demod_start(&d, &p));
    lf_modulation_t bad[11];
    for (size_t i = 0; i < COUNT(bad); i++) {
        bad[i] = p.mod;
    }
    bad[0].modulation = LF_MODULATION_ASK;
    bad[1].coding = 0;
    bad[2].coding = LF_PSK_3;
    bad[3].bit_cycles = 0;
    bad[4].bit_cycles = LF_PSK_BIT_CYCLES_MIN - 2;
    bad[5].bit_cycles = LF_PSK_BIT_CYCLES_MAX + 2;
    bad[6].bit_cycles = 33;
    bad[7].sub_div_0 = 4;
    bad[8].sub_div_0 = 8;
    bad[9].frame_bits = 0;
    bad[10].frame_bits = LF_FRAME_MAX_BITS + 1;
    for (size_t i = 0; i < COUNT(bad); i++) {
        const protocol refused = {.data_size = p.data_size, .mod = bad[i], .decode = p.decode};
        assert(!lf_psk_demod_supports(&refused) && !lf_psk_demod_start(&d, &refused));
    }
    const protocol too_large = {.data_size = LF_PROTOCOL_DATA_MAX + 1, .mod = p.mod, .decode = p.decode};
    assert(!lf_psk_demod_supports(&too_large));
    const protocol no_decode = {.data_size = p.data_size, .mod = p.mod};
    assert(!lf_psk_demod_supports(&no_decode));

    // The third equal frame confirms a card, also with the bits inverted. A different frame in between doesn't count.
    uint8_t card[CARD_DATA_MAX];
    uint8_t other[CARD_DATA_MAX];
    uint8_t frame[2][LF_FRAME_MAX_BYTES] = {{0}};
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    random_card(card, p.data_size);
    random_card(other, p.data_size);
    p.encode(card, frame[0]);
    p.encode(other, frame[1]);
    assert(lf_psk_demod_start(&d, &p));
    assert(!feed_bits(&d.check, frame[0], 96, data) && !feed_bits(&d.check, frame[0], 96, data));
    for (uint8_t i = 0; i < LF_FRAME_MAX_BYTES; i++) {
        frame[0][i] = (uint8_t)~frame[0][i];
    }
    assert(feed_bits(&d.check, frame[0], 96, data) == 96 && memcmp(data, card, p.data_size) == 0);
    lf_psk_demod_break(&d);
    assert(!feed_bits(&d.check, frame[0], 96, data) && !feed_bits(&d.check, frame[1], 96, data));
    assert(!feed_bits(&d.check, frame[0], 96, data) && !feed_bits(&d.check, frame[1], 96, data));

    // Another card starts the count again
    lf_psk_demod_break(&d);
    assert(!feed_bits(&d.check, frame[0], 96, data) && !feed_bits(&d.check, frame[0], 96, data));
    assert(!feed_bits(&d.check, frame[1], 96, data) && !feed_bits(&d.check, frame[0], 96, data));
    assert(feed_bits(&d.check, frame[0], 96, data) == 96 && memcmp(data, card, p.data_size) == 0);

    // A frame longer than half the maximum needs three frames too
    const protocol longest = psk_type(LF_PSK_2, 32, 224);
    uint8_t long_card[CARD_DATA_MAX];
    uint8_t long_frame[LF_FRAME_MAX_BYTES] = {0};
    random_card(long_card, longest.data_size);
    longest.encode(long_card, long_frame);
    assert(lf_psk_demod_start(&d, &longest));
    assert(!feed_bits(&d.check, long_frame, 224, data) && !feed_bits(&d.check, long_frame, 224, data));
    assert(feed_bits(&d.check, long_frame, 224, data) == 224);

    // The other readers still take two
    lf_frame_check_t check;
    lf_frame_check_start(&check, &p);
    assert(!feed_bits(&check, frame[0], 96, data) && feed_bits(&check, frame[0], 96, data) == 96);
    return 0;
}
"""
)

READ_LOOP = (
    PSK
    + PSK_LOOP
    + r"""
int main(void) {
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    uint8_t card[CARD_DATA_MAX];
    uint32_t reads = 0;
    static const lf_modulation_t types[] = {
        {LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 64}, {LF_MODULATION_PSK, LF_PSK_2, 16, 2, 0, LF_MODF_TWICE, 64},
        {LF_MODULATION_PSK, LF_PSK_1, 32, 2, 0, 0, 96}, {LF_MODULATION_PSK, LF_PSK_2, 32, 2, 0, LF_MODF_TWICE, 224},
        {LF_MODULATION_PSK, LF_PSK_2, 128, 2, 0, LF_MODF_TWICE, 224},
    };
    for (size_t t = 0; t < COUNT(types); t++) {
        const protocol p = card_type(types[t]);
        random_card(card, p.data_size);
        const antenna_t a = antenna_from_card(&p, card);
        const uint32_t cycles = a.count / STEPS;
        const uint32_t frame_ms = p.mod.frame_bits * p.mod.bit_cycles / 125;
        const uint32_t bits_ms = 64 * p.mod.bit_cycles / 125;
        tag = &a;
        // Every phase between the tag's subcarrier and the sample points. The read takes the time for the four points
        // twice, and twice the bit boundary and at most four frames, in whole batches.
        for (uint32_t i = 0; i < 32; i++) {
            capture = (capture_t) {random_below(cycles) + i / 16.0, 0, 0, 500, 50, 0};
            memset(data, 0, sizeof(data));
            const uint32_t ms = scan_tag(&p, data);
            assert(ms != 0 && memcmp(data, card, p.data_size) == 0);
            assert(ms < 2 * (80 + bits_ms + 4 * frame_ms + 2 * 17));
            reads++;
        }
        // A batch that the loop is late for, while it measures the points or after that. The card still comes.
        for (late_batch = 1; late_batch < 9; late_batch++) {
            assert(scan_tag(&p, data) && memcmp(data, card, p.data_size) == 0);
        }
        // Every second batch lost: a card needs more than one batch in a row
        late_batch = UINT32_MAX;
        assert(!scan_tag(&p, data));
        late_batch = 0;
        // One batch in ten is followed by a sample that the ADC misses. The phases after it are inverted. A frame that is
        // many batches long rarely arrives whole, so this leaves those types out.
        lost_sample = p.mod.frame_bits * p.mod.bit_cycles <= 2 * BATCH ? 10 : 0;
        for (uint32_t i = 0; i < 8; i++) {
            assert(scan_tag(&p, data) && memcmp(data, card, p.data_size) == 0);
        }
        lost_sample = 0;
        // A card with its own clock, like another Chameleon. Its strongest point keeps moving. A longer frame doesn't fit
        // between two of the times when the ADC can't see the card.
        for (int ppm = -150; ppm <= 150 && p.mod.frame_bits * p.mod.bit_cycles <= BATCH; ppm += 20) {
            capture = (capture_t) {random_below(cycles), 0, ppm, 500, 50, 0};
            assert(scan_tag(&p, data) && memcmp(data, card, p.data_size) == 0);
        }
        capture.ppm = 0;
        // A tag that comes after the points were measured
        for (tag_from = 1000; tag_from < 30000; tag_from += 3000) {
            assert(scan_tag(&p, data) && memcmp(data, card, p.data_size) == 0);
        }
        tag_from = 0;
        // No tag. The read uses all of its time.
        tag = NULL;
        assert(!scan_tag(&p, data) && timer.time > 1500 && timer.time < 4600);
        free(a.value);
    }
    printf("read loop: %u reads\n", reads);

    // A type that this reader can't read leaves the field off
    now = 0;
    const protocol psk3 = psk_type(LF_PSK_3, 32, 64);
    assert(!lf_psk_read(&psk3, data, 500) && now == 0);
    return 0;
}
"""
)

# The points where the tag's signal is weak show another card in every frame, as captures of a real tag did
WEAK_POINT = (
    PSK
    + PSK_LOOP
    + r"""
int main(void) {
    const protocol p = psk_type(LF_PSK_1, 32, 64);
    uint8_t card[CARD_DATA_MAX];
    uint8_t wrong[CARD_DATA_MAX];
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    random_card(card, p.data_size);
    random_card(wrong, p.data_size);
    const antenna_t a = antenna_from_card(&p, card);
    antenna_t weak = antenna_from_card(&p, wrong);
    for (uint32_t i = 0; i < weak.count; i++) {
        weak.value[i] *= 0.5f;
    }
    tag = &a;
    uint32_t reads = 0;
    uint32_t right = 0;
    for (uint8_t strong = 24; strong < 128; strong += 32) {
        for (size_t i = 0; i < COUNT(weak_tag); i++) {
            weak_tag[i] = 24 + 32 * i == strong ? NULL : &weak;
        }
        // Without a tag, noise picks the point
        for (tag_from = 0; tag_from < 60000; tag_from += 1500) {
            // The start puts the subcarrier's peak at the strong point
            const double start = 1 + random_below(a.count / STEPS) + 0.9 - strong / 128.0;
            capture = (capture_t) {start, 0, 0, 500, 20, 0};
            if (scan_tag(&p, data)) {
                assert(memcmp(data, card, p.data_size) == 0);
                right++;
            }
            reads++;
        }
    }
    // Another card each time the reader chooses a point: no two choices in a row give the same one
    memset(weak_tag, 0, sizeof(weak_tag));
    tag_from = 0;
    turns[0] = &a;
    turns[1] = &weak;
    assert(!scan_tag(&p, data) && starts > 10);
    // Nor do they if every second choice sees no card
    turns[1] = &none;
    assert(!scan_tag(&p, data) && starts > 10);
    turns[0] = NULL;
    tag = &a;

    // A short visit. Only the first point is strong, and each of the others shows a wrong card of its own.
    uint32_t short_reads = 0;
    antenna_t wrong_tag[3];
    for (size_t i = 0; i < COUNT(wrong_tag); i++) {
        random_card(wrong, p.data_size);
        wrong_tag[i] = antenna_from_card(&p, wrong);
        for (uint32_t k = 0; k < wrong_tag[i].count; k++) {
            wrong_tag[i].value[k] *= 0.5f;
        }
        weak_tag[1 + i] = &wrong_tag[i];
    }
    weak_tag[0] = NULL;
    for (uint32_t i = 0; i < 400; i++) {
        tag_from = random_below(60000);
        tag_until = tag_from + (100 + i % 41 * 10) * 125;
        capture.start = 1 + random_below(a.count / STEPS) + 0.9 - 24 / 128.0;
        if (scan_tag(&p, data)) {
            assert(memcmp(data, card, p.data_size) == 0);
            short_reads++;
        }
    }
    for (size_t i = 0; i < COUNT(wrong_tag); i++) {
        free(wrong_tag[i].value);
    }
    printf("short visits: %u right of 400, 0 wrong\n", short_reads);
    assert(short_reads > 0);
    printf("weak points: %u right of %u, 0 wrong\n", right, reads);
    free(a.value);
    free(weak.value);
    return right != reads;
}
"""
)

STREAM = r"""
#include <assert.h>
#include <stddef.h>
#include "../../reader/lf/lf_125khz_radio.h"
#include "../../reader/lf/lf_adc_stream.h"

static lf_adc_callback_t callback;
void lf_125khz_radio_saadc_enable(lf_adc_callback_t cb) { callback = cb; }
void lf_125khz_radio_saadc_disable(void) { callback = NULL; }

static nrf_saadc_value_t batch[2][8] = {{-3, 1, 2, 3, 4, 5, 6, 7}, {10, 11, 12, 13, 14, 15, 16, 17}};
static int fed;
static int losses;
static uint32_t sum;
static int next_batch_at;  // the next batch arrives while the demodulator has this sample. 0: not during the poll
static int card_at;
static bool feed(void *demod, uint16_t sample, uint8_t *data) {
    (void)data;
    assert(demod == batch);
    sum += sample;
    fed++;
    if (fed == next_batch_at) {
        callback(batch[1], 8);
    }
    return fed == card_at;
}
static void lost(void *demod) {
    assert(demod == batch);
    losses++;
}

int main(void) {
    uint8_t data[1];
    lf_adc_stream_t s = {.demod = batch, .feed = feed, .lost = lost};
    lf_adc_stream_start(&s);
    assert(!lf_adc_stream_poll(&s, data) && fed == 0);
    // Each batch once, and a level below zero counts as zero
    callback(batch[0], 8);
    assert(!lf_adc_stream_poll(&s, data) && fed == 8 && sum == 28 && losses == 0);
    assert(!lf_adc_stream_poll(&s, data) && fed == 8);
    // Two batches since the last poll: the first is lost
    callback(batch[0], 8);
    callback(batch[1], 8);
    fed = sum = 0;
    assert(!lf_adc_stream_poll(&s, data) && fed == 8 && sum == 108 && losses == 1);
    // A batch arrives during the poll: the rest of the older one is lost, and the new one is whole
    callback(batch[0], 8);
    fed = losses = 0;
    next_batch_at = 3;
    assert(!lf_adc_stream_poll(&s, data) && fed == 3 && losses == 1);
    fed = next_batch_at = 0;
    assert(!lf_adc_stream_poll(&s, data) && fed == 8 && losses == 1);
    // It stops at a card, and starts again at batch 1
    lf_adc_stream_stop();
    assert(callback == NULL);
    lf_adc_stream_start(&s);
    callback(batch[0], 8);
    fed = losses = 0;
    card_at = 2;
    assert(lf_adc_stream_poll(&s, data) && fed == 2 && losses == 0);
    return 0;
}
"""


def run(source):
    return compile_and_run(source, sources=PSK_SOURCES, cflags=CFLAGS)


class TestLfPskReader(unittest.TestCase):
    def test_reads_every_start_and_polarity(self):
        print(run(READ), end="")

    def test_reads_proxmark3_levels(self):
        print(run(PM3), end="")

    def test_reports_no_wrong_card(self):
        print(run(OTHERS), end="")

    def test_rules(self):
        run(RULES)

    def test_read_loop(self):
        output = compile_and_run(
            READ_LOOP,
            sources=PSK_LOOP_SOURCES,
            cflags=LOOP_CFLAGS,
            headers=PSK_LOOP_HEADERS,
        )
        print(output, end="")

    def test_weak_points(self):
        output = compile_and_run(
            WEAK_POINT,
            sources=PSK_LOOP_SOURCES,
            cflags=LOOP_CFLAGS,
            headers=PSK_LOOP_HEADERS,
        )
        print(output, end="")

    def test_stream(self):
        compile_and_run(
            STREAM,
            sources=(READER + "lf_adc_stream.c",),
            cflags=LOOP_CFLAGS,
            headers=PSK_LOOP_HEADERS,
        )


if __name__ == "__main__":
    unittest.main()
