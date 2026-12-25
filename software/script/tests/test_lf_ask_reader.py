#!/usr/bin/env python3
"""
Host tests for the shared ASK reader.

Each card is rendered by the modulators the emulation uses, turned into the times between its rising edges and read back.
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

ASK = (
    r"""
#include "../../reader/lf/lf_ask_demod.h"
"""
    + CARDS
    + r"""
typedef struct {
    bool inverted;      // the comparator sees the levels the other way round
    uint32_t start;     // the cycle of the loop the read starts at
    uint8_t jitter;     // each edge moves by up to this many cycles
    uint32_t lose_one;  // loses one edge out of this many. 0: none
} capture_t;

// The cycles until the reader reports a card, or 0
static uint32_t read_air(const protocol *reader, const air_t *air, capture_t c, uint8_t *data) {
    lf_ask_demod_t *demod = malloc(sizeof(*demod));
    assert(lf_ask_demod_start(demod, reader));
    int64_t last = 0;
    uint32_t found = 0;
    for (uint32_t t = 1; t < read_cycles(reader) && !found; t++) {
        const uint8_t now = air->level[(c.start + t) % air->cycles] != c.inverted;
        const uint8_t before = air->level[(c.start + t - 1) % air->cycles] != c.inverted;
        if (!now || before || (c.lose_one && random_below(c.lose_one) == 0)) {
            continue;
        }
        const int64_t edge = (int64_t)t + (c.jitter ? (int64_t)random_below(2u * c.jitter + 1) - c.jitter : 0);
        if (edge > last && lf_ask_demod_feed(demod, (uint16_t)(edge - last), data)) {
            found = t;
        }
        last = edge > last ? edge : last;
    }
    free(demod);
    return found;
}

static const uint8_t rates[] = {8, 16, 32, 40, 50, 64, 100, 128};
static const struct {
    uint8_t coding;
    uint8_t flags;
} codings[] = {
    {LF_ASK_MANCHESTER, 0},
    {LF_ASK_MANCHESTER, LF_MODF_INVERT},
    {LF_ASK_MANCHESTER, LF_MODF_TERMINATOR},
    {LF_ASK_BIPHASE, LF_MODF_TWICE},
    {LF_ASK_BIPHASE, LF_MODF_TWICE | LF_MODF_INVERT},
};
#define COUNT(array) (sizeof(array) / sizeof((array)[0]))

static protocol ask_type(size_t coding, uint8_t bit_cycles, uint16_t frame_bits) {
    return card_type((lf_modulation_t) {
        .modulation = LF_MODULATION_ASK, .coding = codings[coding].coding, .bit_cycles = bit_cycles,
        .flags = codings[coding].flags, .frame_bits = frame_bits,
    });
}
"""
)

READ = (
    ASK
    + r"""
static const uint16_t lengths[] = {64, 96, 128, 224};

// Reads one card from a list of start offsets, in both polarities
static uint32_t reads;
static uint32_t slowest;  // in hundredths of a frame
static void read_all(const protocol *p, uint32_t step, uint8_t jitter) {
    uint8_t card[CARD_DATA_MAX];
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    random_card(card, p->data_size);
    const air_t air = air_from_card(p, card);
    for (uint32_t start = 0; start < air.cycles; start += step) {
        for (uint8_t inverted = 0; inverted < 2; inverted++) {
            memset(data, 0xEE, sizeof(data));
            const uint32_t cycles = read_air(p, &air, (capture_t) {inverted, start, jitter, 0}, data);
            if (cycles == 0 || memcmp(data, card, p->data_size) != 0) {
                printf("coding %u flags %u RF/%u %u bits start %u inverted %u jitter %u: %s\n", p->mod.coding,
                       p->mod.flags, p->mod.bit_cycles, p->mod.frame_bits, start, inverted, jitter,
                       cycles ? "wrong card" : "no card");
                exit(1);
            }
            assert(data[p->data_size] == 0xEE);
            const uint32_t frames = 100 * cycles / ((uint32_t)p->mod.frame_bits * p->mod.bit_cycles);
            slowest = frames > slowest ? frames : slowest;
            reads++;
        }
    }
    free(air.level);
}

int main(void) {
    for (size_t coding = 0; coding < COUNT(codings); coding++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            if (codings[coding].coding == LF_ASK_BIPHASE && rates[r] % 2) {
                continue;
            }
            for (size_t l = 0; l < COUNT(lengths); l++) {
                const protocol p = ask_type(coding, rates[r], lengths[l]);
                read_all(&p, p.mod.frame_bits != 96 ? 37 : p.mod.bit_cycles <= 32 ? 1 : 11, 0);
                // An interval has two edges, and each can move by just under an eighth of a bit. That is 0 cycles at
                // RF/8, so this says nothing about RF/8 on real edges.
                read_all(&p, 37, (uint8_t)((rates[r] - 1) / 8));
            }
        }
    }
    // The terminator holds the level right before the frame, so the frame's first two bits decide its last interval
    static const uint16_t preambles[] = {0xBA2C, 0x7A2C, 0x3A2C};
    for (size_t i = 0; i < COUNT(preambles); i++) {
        card_preamble = preambles[i];
        const protocol p = ask_type(2, 32, 96);
        read_all(&p, 7, 0);
        read_all(&p, 7, 3);
    }
    // Proxmark3 holds one level for 8 bit times before each frame, and plays its terminator before that
    for (uint32_t i = 0; i < 128; i++) {
        card_preamble = (uint16_t)((i % 8) << 13 | 0x1A2C);
        const protocol p = ask_type(i & 8 ? 2 : 0, i & 16 ? 64 : 32, 96);
        uint8_t card[CARD_DATA_MAX];
        random_card(card, p.data_size);
        const air_t played = air_from_card(&p, card);
        const uint32_t silence = 8u * p.mod.bit_cycles;
        const uint32_t split = p.mod.flags ? 4u * p.mod.bit_cycles : 0;
        air_t air = {malloc(played.cycles + silence), played.cycles + silence};
        // The rendered terminator is in front of the frame. The loop turns it into: terminator, silence, frame.
        memcpy(air.level, played.level, split);
        memset(air.level + split, (i >> 5) & 1, silence);
        memcpy(air.level + split + silence, played.level + split, played.cycles - split);
        for (uint32_t start = 0; start < air.cycles; start += 13) {
            for (uint8_t inverted = 0; inverted < 2; inverted++) {
                uint8_t data[LF_PROTOCOL_DATA_MAX];
                const uint32_t cycles = read_air(&p, &air, (capture_t) {inverted, start, 3, 0}, data);
                if (cycles == 0 || memcmp(data, card, p.data_size) != 0) {
                    fprintf(stderr, "silence: case %u start %u inverted %u: %s\n", i, start, inverted,
                            cycles ? "wrong card" : "no card");
                    exit(1);
                }
                reads++;
            }
        }
        free(air.level);
        free(played.level);
    }
    printf("%u reads, slowest %u.%02u frames\n", reads, slowest / 100, slowest % 100);
    return 0;
}
"""
)

NOISE = (
    ASK
    + r"""
static uint32_t wrong;
static uint32_t right;
static uint32_t tries;

static void try_read(const protocol *reader, const air_t *air, capture_t c, const uint8_t *card) {
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    tries++;
    if (read_air(reader, air, c, data)) {
        if (card != NULL && memcmp(data, card, reader->data_size) == 0) {
            right++;
        } else {
            wrong++;
        }
    }
}

int main(void) {
    // Lost edges: a read may fail, but it may not report another card
    for (uint32_t round = 0; round < 400; round++) {
        const protocol p = ask_type(round % COUNT(codings), round % 2 ? 64 : 32, 96);
        uint8_t card[CARD_DATA_MAX];
        random_card(card, p.data_size);
        const air_t air = air_from_card(&p, card);
        try_read(&p, &air, (capture_t) {round & 2, random_below(air.cycles), 3, 200}, card);
        free(air.level);
    }
    assert(wrong == 0);
    printf("lost edges: %u of %u read\n", right, tries);
    assert(right * 10 >= tries * 9);

    // Cards of every other rate, coding and length, and frames of random bits
    right = tries = 0;
    for (size_t coding = 0; coding < COUNT(codings); coding++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            for (size_t other = 0; other < COUNT(codings); other++) {
                for (size_t s = 0; s < COUNT(rates); s++) {
                    const protocol reader = ask_type(coding, rates[r], 96);
                    protocol p = ask_type(other, rates[s], 64);
                    uint8_t card[CARD_DATA_MAX];
                    random_card(card, p.data_size);
                    air_t air = air_from_card(&p, card);
                    try_read(&reader, &air, (capture_t) {false, random_below(air.cycles), 1, 0}, NULL);
                    free(air.level);
                    // The reader's own rate and coding, with random bits
                    uint8_t frame[LF_FRAME_MAX_BYTES];
                    random_card(frame, sizeof(frame));
                    air = air_from_frame(&reader.mod, frame);
                    try_read(&reader, &air, (capture_t) {true, random_below(air.cycles), 1, 0}, NULL);
                    free(air.level);
                }
            }
        }
    }
    printf("other cards: %u of %u reported\n", wrong, tries);
    assert(wrong == 0);

    // Edges at random times
    tries = 0;
    for (size_t coding = 0; coding < COUNT(codings); coding++) {
        for (size_t r = 0; r < COUNT(rates); r++) {
            const protocol reader = ask_type(coding, rates[r], 64);
            lf_ask_demod_t demod;
            assert(lf_ask_demod_start(&demod, &reader));
            uint8_t data[LF_PROTOCOL_DATA_MAX];
            for (uint32_t i = 0; i < 50000; i++) {
                const uint16_t interval = i % 1000 == 0 ? (uint16_t)random_below(65536)
                                          : (uint16_t)(rates[r] * 3 / 4 + random_below(rates[r] * 7 / 4u));
                wrong += lf_ask_demod_feed(&demod, interval, data);
                tries++;
            }
        }
    }
    printf("random edges: %u cards in %u edges\n", wrong, tries);
    assert(wrong == 0);
    return 0;
}
"""
)

LONGER = (
    ASK
    + r"""
// A card of 128 bits whose first half is a whole 64-bit card, as EM410x Electra is for EM410x
int main(void) {
    const protocol reader = ask_type(0, 64, 64);
    lf_modulation_t longer = reader.mod;
    longer.frame_bits = 128;
    for (uint32_t i = 0; i < 1000; i++) {
        uint8_t card[CARD_DATA_MAX];
        uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
        uint8_t data[LF_PROTOCOL_DATA_MAX];
        random_card(card, reader.data_size);
        reader.encode(card, frame);
        random_card(frame + 8, 8);
        const air_t air = air_from_frame(&longer, frame);
        const uint32_t start = random_below(air.cycles);
        assert(!read_air(&reader, &air, (capture_t) {i & 1, start, 7, 0}, data));
        assert(!read_air(&reader, &air, (capture_t) {i & 1, start, 7, 100}, data));
        free(air.level);
    }
    return 0;
}
"""
)

CARRIER_134 = (
    ASK
    + r"""
// What a 125 kHz reader sees of a card that a Chameleon plays with LF_MODF_CARRIER_134: a level for every cycle of the
// reader's carrier, which lasts 128 ticks of 16 MHz
static air_t air_from_134(const protocol *p, const uint8_t *card) {
    static nrf_pwm_values_wave_form_t entries[1024];
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    lf_wave_t w = {.v = entries, .cap = 1024, .ticks_per_cycle = lf_wave_ticks_per_cycle(&p->mod, false)};
    assert(p->encode(card, frame) && lf_wave_render(&p->mod, frame, &w));
    const uint32_t ticks = lf_host_wave_ticks(&w);
    assert(ticks % 128 == 0);
    uint8_t *levels = lf_host_wave_levels(&w);
    for (uint32_t t = 0; t < ticks / 128; t++) {
        levels[t] = levels[t * 128];
    }
    return (air_t) {levels, ticks / 128};
}

int main(void) {
    static const uint16_t lengths[] = {64, 96, 128};
    for (size_t coding = 0; coding < COUNT(codings); coding++) {
        for (uint32_t i = 0; i < 600; i++) {
            protocol p = ask_type(coding, i & 1 ? 64 : 32, lengths[i % 3]);
            p.mod.flags |= LF_MODF_CARRIER_134;
            uint8_t card[CARD_DATA_MAX];
            uint8_t data[LF_PROTOCOL_DATA_MAX];
            random_card(card, p.data_size);
            // Another Chameleon, and a card that takes its clock from the field
            const air_t airs[] = {air_from_134(&p, card), air_from_card(&p, card)};
            for (size_t a = 0; a < COUNT(airs); a++) {
                const capture_t c = {i & 2, random_below(airs[a].cycles), 1, 0};
                assert(read_air(&p, &airs[a], c, data) && memcmp(data, card, p.data_size) == 0);
                free(airs[a].level);
            }
        }
    }

    // A card of twice the length that starts with a whole card
    protocol reader = ask_type(0, 32, 64);
    reader.mod.flags |= LF_MODF_CARRIER_134;
    protocol longer = ask_type(0, 32, 128);
    longer.mod.flags |= LF_MODF_CARRIER_134;
    longer.encode = reader.encode;
    for (uint32_t i = 0; i < 200; i++) {
        uint8_t card[CARD_DATA_MAX];
        uint8_t data[LF_PROTOCOL_DATA_MAX];
        random_card(card, reader.data_size);
        const air_t airs[] = {air_from_134(&longer, card), air_from_card(&longer, card)};
        for (size_t a = 0; a < COUNT(airs); a++) {
            assert(!read_air(&reader, &airs[a], (capture_t) {i & 1, random_below(airs[a].cycles), 1, 0}, data));
            free(airs[a].level);
        }
    }
    return 0;
}
"""
)

RULES = (
    ASK
    + r"""
// A codec without a checksum that accepts two preambles, to see what the reader itself guards against
static bool weak_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 16) != 0xA5C3 && lf_bits_get(frame, 0, 16) != 0xA5C7) {
        return false;
    }
    memcpy(data, frame, 8);
    return true;
}

static bool describe_short(const uint8_t *data, lf_modulation_t *mod) {
    (void)data;
    mod->frame_bits = 40;
    return true;
}

static protocol weak_type(size_t data_size) {
    const protocol p = {
        .data_size = data_size,
        .mod = {.modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 64},
        .decode = weak_decode,
    };
    return p;
}

static uint32_t feed_frame(lf_frame_check_t *c, const char *bytes, uint8_t *data) {
    for (uint16_t i = 0; i < 64; i++) {
        c->cycles += 32;
        if (lf_frame_check_bit(c, 0, lf_bit_get((const uint8_t *)bytes, i), data)) {
            return i + 1;
        }
    }
    return 0;
}

int main(void) {
    protocol p = weak_type(8);
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    lf_frame_check_t c;
    static const char good[] = "\xA5\xC3\x01\x02\x03\x04\x05\x06";
    static const char bad[] = "\xA5\xC3\x01\x02\x03\x04\x05\x07";
    static const char empty[] = "\x00\x00\x00\x00\x00\x00\x00\x00";

    // One frame isn't enough, and neither are two different ones
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, bad, data) && !feed_frame(&c, empty, data));
    // The second good frame is
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, good, data) && feed_frame(&c, good, data) == 64 && memcmp(data, good, 8) == 0);
    // A type with three_frames needs a third
    protocol weak = p;
    weak.three_frames = true;
    lf_frame_check_start(&c, &weak);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, good, data) && feed_frame(&c, good, data) == 64);
    lf_frame_check_start(&c, &weak);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, good, data));
    assert(!feed_frame(&c, bad, data) && !feed_frame(&c, empty, data) && feed_frame(&c, good, data) == 64);
    // Two equal wrong frames only delay the right card
    lf_frame_check_start(&c, &weak);
    assert(!feed_frame(&c, bad, data) && !feed_frame(&c, bad, data));
    for (uint8_t i = 0; i < 5; i++) {
        assert(!feed_frame(&c, good, data));
    }
    assert(feed_frame(&c, good, data) == 64 && memcmp(data, good, 8) == 0);
    // Both streams decode every frame but the first, which only stream 1 has. Its copy comes half a bit after stream 0's.
    lf_frame_check_start(&c, &weak);
    uint8_t repeats = 0;
    for (bool found = false; !found; repeats++) {
        assert(repeats < 3);
        for (uint16_t i = 0; i < 64 && !found; i++) {
            const bool bit = lf_bit_get((const uint8_t *)good, i);
            c.cycles += 16;
            found = repeats > 0 && lf_frame_check_bit(&c, 0, bit, data);
            c.cycles += 16;
            found = found || lf_frame_check_bit(&c, 1, bit, data);
        }
    }
    assert(repeats == 3);
    // After a wrong one, it takes one more, right behind it or an odd number of repeats later
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, bad, data));
    assert(!feed_frame(&c, good, data) && feed_frame(&c, good, data) == 64);
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, bad, data) && !feed_frame(&c, good, data));
    assert(!feed_frame(&c, bad, data) && !feed_frame(&c, bad, data) && feed_frame(&c, good, data) == 64);
    // A type of more than 112 bits is read from two frames with a wrong one between them
    protocol longest = p;
    longest.mod.frame_bits = 128;
    lf_frame_check_start(&c, &longest);
    assert(!feed_frame(&c, good, data) && !feed_frame(&c, empty, data));
    assert(!feed_frame(&c, bad, data) && !feed_frame(&c, empty, data));
    assert(!feed_frame(&c, good, data) && feed_frame(&c, empty, data) == 64 && memcmp(data, good, 8) == 0);
    // An interruption between two frames doesn't matter
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, good, data));
    lf_frame_check_break(&c, 0);
    assert(feed_frame(&c, good, data) == 64);
    // The time between two frames must be one repeat. A longer card of another type can hold this frame.
    for (uint16_t gap = 1; gap < 64; gap++) {
        lf_frame_check_start(&c, &p);
        assert(!feed_frame(&c, good, data));
        c.cycles += gap * 32;
        // 8 more bits are the silence in a Proxmark3 simulation
        const bool near = gap <= 2 || (gap >= 6 && gap <= 10);
        assert((feed_frame(&c, good, data) == 64) == near);
    }
    // Several repeats of the longer card must not add up to one either. 72 bits is Proxmark3's repeat. A card of 128
    // bits is EM410x Electra, which starts with an EM410x frame.
    for (uint16_t gap = 11; gap <= 160; gap++) {
        lf_frame_check_start(&c, &p);
        for (uint8_t i = 0; i < 12; i++) {
            assert(!feed_frame(&c, good, data));
            c.cycles += gap * 32;
        }
    }
    // The card's own length counts, if describe() says that it is shorter
    protocol short_card = p;
    short_card.describe = describe_short;
    lf_frame_check_start(&c, &short_card);
    assert(!feed_frame(&c, good, data));
    c.cycles -= 24 * 32;
    assert(feed_frame(&c, good, data) == 64);
    // With the terminator, each frame comes 4 bits later. Some cards of these types don't send it.
    protocol term = p;
    term.mod.flags = LF_MODF_TERMINATOR;
    for (uint16_t gap = 0; gap < 64; gap++) {
        lf_frame_check_start(&c, &term);
        assert(!feed_frame(&c, good, data));
        c.cycles += gap * 32;
        assert((feed_frame(&c, good, data) == 64) == (gap <= 14));
    }

    // Eight frames, or the caller's time if that is longer
    assert(lf_frame_timeout_ms(&p, 500) == 500);
    p.mod.bit_cycles = 128;
    p.mod.frame_bits = 224;
    assert(lf_frame_timeout_ms(&p, 500) == 8 * 224 * 128 / 125);
    p.timeout_frames = 30;
    assert(lf_frame_timeout_ms(&p, 500) == 30 * 224 * 128 / 125);
    p.mod.bit_cycles = 32;
    p.mod.frame_bits = 64;

    // A wrong candidate gives way
    lf_frame_check_start(&c, &p);
    assert(!feed_frame(&c, bad, data));
    uint8_t frames = 0;
    while (!feed_frame(&c, good, data)) {
        frames++;
    }
    assert(frames < 6 && memcmp(data, good, 8) == 0);

    // Both streams see the same frame. That is one frame, not two.
    lf_frame_check_start(&c, &p);
    for (uint16_t i = 0; i < 64; i++) {
        c.cycles += 32;
        assert(!lf_frame_check_bit(&c, 0, lf_bit_get((const uint8_t *)good, i), data));
        assert(!lf_frame_check_bit(&c, 1, lf_bit_get((const uint8_t *)good, i), data));
    }

    // Types this reader can't read
    lf_ask_demod_t d;
    p.mod.coding = LF_ASK_NRZ;
    assert(!lf_ask_demod_start(&d, &p));
    p.mod.coding = LF_ASK_MANCHESTER;
    assert(lf_ask_demod_start(&d, &p));
    const protocol largest = weak_type(LF_PROTOCOL_DATA_MAX);
    const protocol too_large = weak_type(LF_PROTOCOL_DATA_MAX + 1);
    assert(lf_ask_demod_start(&d, &largest) && !lf_ask_demod_start(&d, &too_large));
    p.mod.bit_cycles = 0;
    assert(!lf_ask_demod_start(&d, &p));
    p.mod.bit_cycles = 32;
    p.mod.frame_bits = LF_FRAME_MAX_BITS + 1;
    assert(!lf_ask_demod_start(&d, &p));
    p.mod.frame_bits = 64;
    p.decode = NULL;
    assert(!lf_ask_demod_start(&d, &p));
    p.decode = weak_decode;
    p.mod.modulation = LF_MODULATION_FSK;
    assert(!lf_ask_demod_start(&d, &p));
    return 0;
}
"""
)

READ_LOOP = (
    ASK
    + LOOP
    + r"""
static RIO_CALLBACK_S edge_cb;
static bool counting;
void register_rio_callback(RIO_CALLBACK_S cb) { edge_cb = cb; }
void unregister_rio_callback(void) { edge_cb = NULL; }
void lf_125khz_radio_gpiote_enable(void) { counting = true; }
void lf_125khz_radio_gpiote_disable(void) { counting = false; }

static uint32_t cleared_at;
static uint32_t now;
uint32_t get_lf_counter_value(void) { return now - cleared_at; }
void clear_lf_counter_value(void) { cleared_at = now; }

static air_t air;
static uint32_t burst;  // carrier cycles until the read loop runs again. It then runs 200 times
static uint32_t pass;
void bsp_wdt_feed(void) {
    assert(field_on && counting);
    for (uint32_t i = 0; pass % 200 == 0 && i < burst; i++) {
        now++;
        if (air.level != NULL && air.level[now % air.cycles] && !air.level[(now - 1) % air.cycles]) {
            edge_cb();
        }
    }
    pass++;
    timer.time = now / 125;
}

static bool read_card(const protocol *p, const uint8_t *card, uint32_t cycles) {
    uint8_t *data = malloc(p->data_size);
    now = cleared_at = random_below(1000);
    burst = cycles;
    const bool found = lf_ask_read(p, data, 500);
    assert(!field_on && !counting && edge_cb == NULL);
    assert(!found || memcmp(data, card, p->data_size) == 0);
    free(data);
    return found;
}

int main(void) {
    const protocol p = ask_type(0, 32, 96);
    uint8_t card[CARD_DATA_MAX];
    random_card(card, p.data_size);
    air = air_from_card(&p, card);
    assert(read_card(&p, card, 1));
    // Up to 125 edges wait at once
    assert(read_card(&p, card, 4000));
    // More edges than fit, every time. The 128 that fit hold one frame, and the next burst confirms it.
    assert(read_card(&p, card, 20000));
    // Intervals of more than 255 cycles
    const protocol slow = ask_type(0, 128, 96);
    const air_t fast_air = air;
    air = air_from_card(&slow, card);
    assert(read_card(&slow, card, 1));
    free(air.level);
    air = fast_air;
    // No card in the field
    free(air.level);
    air.level = NULL;
    assert(!read_card(&p, card, 1) && timer.time == 501);
    // A type that this reader can't read leaves the field off
    assert(!read_card(&(protocol) {.mod = p.mod}, card, 1));
    return 0;
}
"""
)


EDGES = (
    ASK
    + r"""
// The bits that stream i has after one interval, as a number with a 1 in front. 1 if the interval is refused.
static uint32_t bits_after(size_t coding, uint8_t half_bits, uint8_t i) {
    const protocol p = ask_type(coding, 32, 64);
    lf_ask_demod_t d;
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    assert(lf_ask_demod_start(&d, &p));
    assert(!lf_ask_demod_feed(&d, half_bits * 16, data));
    // The reader uses an interval once it has the next one
    assert(!lf_ask_demod_feed(&d, UINT16_MAX, data));
    const lf_frame_stream_t *s = &d.check.stream[i];
    return (1u << s->count) | (lf_bits_get(s->bits, 32, 32) & ((1u << s->count) - 1));
}

int main(void) {
    // Stream 0 starts at a bit boundary and stream 1 in the middle of a bit. Rows: 0 to 6 half bits.
    static const uint32_t manchester[7][2] = {{1, 1}, {1, 1}, {3, 2}, {6, 3}, {1, 6}, {6, 3}, {3, 6}};
    static const uint32_t terminator[7][2] = {{1, 1}, {1, 1}, {3, 2}, {6, 3}, {7, 6}, {14, 3}, {3, 6}};
    static const uint32_t biphase[7][2] = {{1, 1}, {1, 1}, {3, 3}, {5, 2}, {4, 1}, {1, 1}, {1, 1}};
    static const uint32_t inverted[7][2] = {{1, 1}, {1, 1}, {2, 2}, {6, 3}, {7, 1}, {1, 1}, {1, 1}};
    for (uint8_t h = 0; h < 7; h++) {
        for (uint8_t i = 0; i < 2; i++) {
            assert(bits_after(0, h, i) == manchester[h][i]);
            assert(bits_after(2, h, i) == terminator[h][i]);
            assert(bits_after(3, h, i) == biphase[h][i]);
            assert(bits_after(4, h, i) == inverted[h][i]);
        }
    }

    // A noise spike splits an interval of 3 half bits. The short part joins the interval that it came from.
    static const uint16_t splits[][4] = {{64, 20, 76, 128}, {64, 76, 20, 128}, {64, 46, 50, 128}, {64, 30, 30, 36}};
    const protocol p = ask_type(0, 64, 64);
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    lf_ask_demod_t d;
    for (size_t i = 0; i < COUNT(splits); i++) {
        assert(lf_ask_demod_start(&d, &p));
        for (size_t j = 0; j < 4; j++) {
            assert(!lf_ask_demod_feed(&d, splits[i][j], data));
        }
        assert(!lf_ask_demod_feed(&d, 128, data));
        // 64 and 96 cycles from a bit boundary are the bits 1, 1 and 0
        assert(lf_bits_get(d.check.stream[0].bits, 64 - d.check.stream[0].count, 3) == 6);
    }

    // A card at RF/16 makes short intervals all the time. Joined, they would look like bits at RF/64.
    assert(lf_ask_demod_start(&d, &p));
    for (uint16_t i = 0; i < 1000; i++) {
        assert(!lf_ask_demod_feed(&d, 16, data));
    }
    assert(d.check.stream[0].count < 8 && d.check.stream[1].count < 8);
    return 0;
}
"""
)

SPIKES = (
    ASK
    + r"""
// Proxmark3's biphase simulation, from biphaseSimBit() and CmdASKsimTAG() in its armsrc/lfops.c. It plays the frame a
// second time if the first one ends at the other level.
static air_t pm3_biphase(const protocol *p, const uint8_t *card) {
    const uint32_t clock = p->mod.bit_cycles;
    const uint8_t invert = p->mod.flags & LF_MODF_INVERT ? 1 : 0;
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    assert(p->encode(card, frame));
    air_t air = {malloc(2u * p->mod.frame_bits * clock), 0};
    uint8_t phase = 0;
    do {
        for (uint16_t i = 0; i < p->mod.frame_bits; i++) {
            const uint8_t bit = lf_bit_get(frame, i) ^ invert;
            memset(air.level + air.cycles, phase, clock / 2);
            memset(air.level + air.cycles + clock / 2, bit ^ phase, clock / 2);
            phase ^= !bit;
            air.cycles += clock;
        }
    } while (phase && air.cycles == p->mod.frame_bits * clock);
    return air;
}

// An Ultra's comparator adds an edge about every 5400 carrier cycles, and sometimes two or three in a row
static uint32_t next_spike(uint32_t *in_a_row) {
    if (*in_a_row < 2 && random_below(3) == 0) {
        (*in_a_row)++;
        return 50 + random_below(80);
    }
    *in_a_row = 0;
    return 4800 + random_below(1200);
}

static uint32_t read_with_spikes(const protocol *p, const air_t *air, uint8_t *data) {
    lf_ask_demod_t demod;
    assert(lf_ask_demod_start(&demod, p));
    const uint32_t start = random_below(air->cycles);
    uint32_t in_a_row = 0;
    uint32_t spike = 1 + random_below(5400);
    uint32_t last = 0;
    for (uint32_t t = 1; t < read_cycles(p); t++) {
        bool edge = air->level[(start + t) % air->cycles] && !air->level[(start + t - 1) % air->cycles];
        if (t == spike) {
            edge = true;
            spike += next_spike(&in_a_row);
        }
        if (edge) {
            if (lf_ask_demod_feed(&demod, (uint16_t)(t - last), data)) {
                return t;
            }
            last = t;
        }
    }
    return 0;
}

int main(void) {
    static const uint8_t spike_rates[] = {32, 64};
    static const uint16_t lengths[] = {64, 96, 128};
    for (size_t coding = 0; coding < COUNT(codings); coding++) {
        for (size_t r = 0; r < COUNT(spike_rates); r++) {
            for (size_t l = 0; l < COUNT(lengths); l++) {
                const protocol p = ask_type(coding, spike_rates[r], lengths[l]);
                uint32_t right = 0;
                for (uint32_t i = 0; i < 200; i++) {
                    uint8_t card[CARD_DATA_MAX];
                    uint8_t data[LF_PROTOCOL_DATA_MAX];
                    random_card(card, p.data_size);
                    const air_t air = p.mod.coding == LF_ASK_BIPHASE ? pm3_biphase(&p, card) : air_from_card(&p, card);
                    if (read_with_spikes(&p, &air, data)) {
                        assert(memcmp(data, card, p.data_size) == 0);
                        right++;
                    }
                    free(air.level);
                }
                printf("spikes: coding %u flags %u RF/%u %u bits: %u of 200 read\n", p.mod.coding, p.mod.flags,
                       p.mod.bit_cycles, p.mod.frame_bits, right);
                if (right < 190) {
                    fprintf(stderr, "only %u of 200 read\n", right);
                    return 1;
                }
            }
        }
    }
    return 0;
}
"""
)


def run(source):
    return compile_and_run(
        source, sources=(*SOURCES, READER + "lf_ask_demod.c"), cflags=CFLAGS
    )


class TestLfAskReader(unittest.TestCase):
    def test_reads_every_start_and_polarity(self):
        print(run(READ), end="")

    def test_reports_no_wrong_card(self):
        print(run(NOISE), end="")

    def test_refuses_a_longer_card(self):
        run(LONGER)

    def test_reads_a_chameleon_at_134_khz(self):
        run(CARRIER_134)

    def test_rules(self):
        run(RULES)

    def test_edge_tables(self):
        run(EDGES)

    def test_reads_with_noise_spikes(self):
        print(run(SPIKES), end="")

    def test_read_loop(self):
        compile_and_run(
            READ_LOOP,
            sources=(*SOURCES, READER + "lf_ask_demod.c", READER + "lf_ask_data.c"),
            cflags=LOOP_CFLAGS,
            headers=LOOP_HEADERS,
        )


if __name__ == "__main__":
    unittest.main()
