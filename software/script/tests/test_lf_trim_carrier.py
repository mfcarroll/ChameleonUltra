#!/usr/bin/env python3
"""
Host tests of the trim against a reader whose carrier is off from this unit's clock.

The model reader samples the emulated card once per cycle of its own carrier. Run this file with --table to print each
type's step, worst residual and fade spacing, and with --phase to print how strongly it sees the bursts of a PSK card.
"""

import sys
import unittest

from lf_host import compile_and_run
from test_lf_emu_trim import HEADERS
from test_lf_wave_golden import PROTOCOL_CFLAGS, TYPES, make_inputs
from test_lf_wave_trim import ALL_SOURCES, CARDS, factory_data, raw_record

READER = r"""
#define MAX_CYCLES (1 << 16)

// One frame as the antenna plays it in a loop, and as the card means it: one level per carrier cycle, in its middle
static edges_t played, nominal;
static uint8_t meant[MAX_CYCLES];
static uint32_t cycles;
static double carrier_hz;

static void load(void) {
    uint8_t ticks;
    const nrf_pwm_sequence_t *seq = lf_protocol_load(card_protocol, card_data, &ticks);
    assert(seq != NULL);
    read_edges(&nominal, seq);
    cycles = nominal.ticks / ticks;
    assert(cycles <= MAX_CYCLES);
    carrier_hz = (card_mod.flags & LF_MODF_CARRIER_134) ? 134200 : 125000;
    uint32_t edge = 0;
    for (uint32_t c = 0; c < cycles; c++) {
        while (edge < nominal.n && 2 * nominal.at[edge] <= (2 * c + 1) * ticks) {
            edge++;
        }
        meant[c] = nominal.first ^ (edge & 1);
    }
    played = nominal;

    // The same frame at 16 MHz, still without a trim
    static nrf_pwm_values_wave_form_t v[LF_WAVE_MAX_ENTRIES];
    lf_wave_t w = {.v = v, .cap = LF_WAVE_MAX_ENTRIES, .ticks_per_cycle = lf_wave_ticks_per_cycle(&card_mod, true)};
    assert(lf_wave_render(&card_mod, card_frame, &w));
    nominal.n = nominal.ticks = 0;
    add_sequence(&nominal, v, w.n, w.repeats);
    assert(nominal.n == played.n);
    played = nominal;
}

static void trim(int32_t ppm10) {
    uint8_t ticks;
    read_edges(&played, lf_protocol_render(ppm10, &ticks));
    assert(ticks == lf_wave_ticks_per_cycle(&card_mod, true) && played.n == nominal.n);
}

// Ticks per cycle of a reader's carrier
static double reader_cycle(double ppm) {
    return 16e6 / (carrier_hz * (1 + ppm * 1e-6));
}

// How far the frame is from the reader's carrier, in ppm. > 0: the frame is too long
static double residual(double ppm) {
    return (played.ticks / (cycles * reader_cycle(ppm)) - 1) * 1e6;
}

// The furthest that any edge gets from its place on the reader's carrier, in ticks
static double worst_edge(double ppm, uint32_t frames, bool per_frame) {
    double worst = 0;
    for (uint32_t f = 0; f < frames; f++) {
        for (uint32_t i = 0; i < played.n; i++) {
            const double place = ((double)f * nominal.ticks + nominal.at[i]) / nominal.ticks * cycles * reader_cycle(ppm);
            const double off = fabs((double)f * played.ticks + played.at[i] - place) / (per_frame ? f + 1 : 1);
            if (off > worst) {
                worst = off;
            }
        }
    }
    return worst;
}

// The reader's samples, `start` of a cycle after the frame's start
static double sample_cycle, sample_start;
static uint8_t *samples;
static uint32_t sample_count;

static void take_samples(double ppm, double start, double seconds) {
    sample_cycle = reader_cycle(ppm);
    sample_start = start;
    sample_count = (uint32_t)(seconds * carrier_hz);
    samples = realloc(samples, sample_count);
    double frame = 0;
    uint32_t edge = 0;
    for (uint32_t k = 0; k < sample_count; k++) {
        const double t = (k + start) * sample_cycle;
        while (true) {
            if (edge < played.n && frame + played.at[edge] <= t) {
                edge++;
            } else if (edge == played.n && frame + played.ticks <= t) {
                frame += played.ticks;
                edge = 0;
            } else {
                break;
            }
        }
        samples[k] = played.first ^ (edge & 1);
    }
}

// A fade: the samples cross an edge of the subcarrier, and the reader sees the card one cycle earlier or later than
// before. Returns the times of up to `max` fades, in seconds.
static uint32_t find_fades(double *times, uint32_t max) {
    const double ppm = residual((16e6 / (sample_cycle * carrier_hz) - 1) * 1e6);
    const int32_t direction = ppm > 0 ? -1 : 1;
    // Long enough to see which of two shifts fits, and short against the time between fades
    const double between = ppm == 0 ? INFINITY : 1e6 / fabs(ppm);
    const uint32_t window = between / 4 < cycles ? (uint32_t)(between / 4) : cycles;
    uint32_t found = 0;
    int64_t shift = 0;
    for (uint32_t k = 0; k + window <= sample_count && found < max; k++) {
        const int64_t base = (int64_t)k + shift + 4096ll * cycles;
        if (samples[k] == meant[base % cycles]) {
            continue;
        }
        int32_t better = 0;
        for (uint32_t i = 0; i < window; i++) {
            better += (samples[k + i] == meant[(base + i + direction) % cycles]) -
                      (samples[k + i] == meant[(base + i) % cycles]);
        }
        if (better > 0) {
            shift += direction;
            times[found++] = k * sample_cycle / 16e6;
        }
    }
    return found;
}
"""

CHECK = r"""
static const double offsets[] = {-150, -108.6, -36, 0, 36, 150, 2090, 10400, -10448};

int main(void) {
    static double times[4096];
    while (next_card()) {
        const bool psk = card_mod.modulation == LF_MODULATION_PSK;
        load();
        for (size_t o = 0; psk && o < sizeof(offsets) / sizeof(offsets[0]); o++) {
            // Without a trim, a fade comes every carrier cycle / offset. At 134.2 kHz the waveform itself is also off.
            load();
            const double untrimmed = fabs(residual(offsets[o]));
            const bool same = untrimmed < 0.001;
            const double each = same ? INFINITY : 1e6 / (untrimmed * carrier_hz);
            take_samples(offsets[o], 0.5, same ? 1 : each < 0.1 ? 1 : 10 * each);
            const uint32_t n = find_fades(times, 4096);
            if (same) {
                assert(n == 0);
            } else {
                assert(n >= 9);
                const double spacing = (times[n - 1] - times[0]) / (n - 1);
                assert(fabs(spacing / each - 1) < 0.015);
                if (offsets[o] == -108.6 && carrier_hz == 125000) {
                    assert(fabs(spacing - 0.07366) < 0.0003);
                    assert(fabs(times[0] - 0.07366 / 2) < 0.001);
                }
            }
        }
        for (size_t o = 0; o < sizeof(offsets) / sizeof(offsets[0]); o++) {
            const int32_t ppm10 = (int32_t)lround(offsets[o] * 10);
            const uint32_t frames = (uint32_t)(carrier_hz / cycles) + 1;
            trim(ppm10);
            if (psk) {
                // A quarter of a subcarrier period, for 1 s
                assert(worst_edge(offsets[o], frames, false) < card_mod.sub_div_0 * reader_cycle(offsets[o]) / 4);
                take_samples(offsets[o], 0.5, 1);
                assert(find_fades(times, 1) == 0);
            } else {
                assert(worst_edge(offsets[o], frames, true) <= 2);
            }
            // The wrong value
            for (int32_t error = -50; psk && error <= 50; error += 100) {
                trim(ppm10 + error);
                const double off = fabs(residual(offsets[o]));
                // From the middle of a cycle, a fade is half a cycle (64 ticks) away. Each edge can be off by up to
                // plays / 2 + 0.5 ticks, and the search looks up to a frame ahead.
                const double loose = 0.02 + (lf_wave_psk_periods(&card_mod, LF_WAVE_MAX_ENTRIES) / 2.0 + 0.5) / 64;
                assert(off > 1);
                const double fade = 0.5e6 / (off * carrier_hz);
                take_samples(offsets[o], 0.5, 1.2 * fade + 0.1);
                assert(find_fades(times, 1) == 1);
                assert(fabs(times[0] / fade - 1) < loose);
            }
        }
        printf("%s\n", card_name);
    }
    free(samples);
    return 0;
}
"""

TABLE = r"""
int main(void) {
    double times[2];
    printf("type,cycles,entries,plays,step,worst,at,spacing,first_fade_5ppm\n");
    while (next_card()) {
        load();
        uint8_t ticks;
        const nrf_pwm_sequence_t *seq = lf_protocol_render(0, &ticks);
        const uint32_t entries = seq->length / 4, plays = seq->repeats + 1;
        // Every trim from -200 to 200 ppm, by the length of the frame that comes out
        uint32_t step = 0, before = 0;
        double worst = 0;
        int32_t at = 0;
        double first = INFINITY;
        for (int32_t ppm10 = -2000; ppm10 <= 2000; ppm10++) {
            trim(ppm10);
            if (before != 0 && played.ticks != before && (step == 0 || before - played.ticks < step)) {
                step = before - played.ticks;
            }
            before = played.ticks;
            if (fabs(residual(ppm10 / 10.0)) > fabs(worst)) {
                worst = residual(ppm10 / 10.0);
                at = ppm10;
            }
            // The soonest fade with a value 5 ppm off, from the middle of a cycle
            for (int32_t error = -50; error <= 50; error += 100) {
                const double fade = 0.5e6 / (fabs(residual((ppm10 + error) / 10.0)) * carrier_hz);
                first = fade < first ? fade : first;
            }
        }
        trim(at);
        take_samples(at / 10.0, 0.5, 2 * 8.0 / fabs(worst));
        assert(find_fades(times, 2) == 2);
        printf("%s,%u,%u,%u,%.2f,%.2f,%.1f,%.2f,%.2f\n", card_name, cycles, entries, plays, 1e6 * step / nominal.ticks,
               fabs(worst), at / 10.0, times[1] - times[0], first);
    }
    free(samples);
    return 0;
}
"""

PHASE = r"""
#include "fds_util.h"
#include "lf_carrier_look.h"
#include "lf_emu_options.h"
#include "lf_emu_trim.h"

// The level a Proxmark3 sees of a PSK card at fc/2, every 8 ticks from the switching phase that cancels. Measured on 80
// reads of an untrimmed card, whose phase slides through the whole cycle.
static const double curve[17] = {0.05, 0.33, 0.72, 1.00, 0.97, 0.92, 0.87, 0.84, 0.80,
                                 0.77, 0.73, 0.69, 0.64, 0.59, 0.50, 0.34, 0.05};
// That phase at the Proxmark3, in ticks after the crest that lf_carrier_find_crest() gives. Measured on one
// Ultra.
#define PROXMARK_NULL (56)
// Reads with less than this failed
#define READABLE (0.25)

static double level(double ticks) {
    const double at = (ticks / 128 - floor(ticks / 128)) * 16;
    const int i = (int)at;
    return curve[i] + (at - i) * (curve[i + 1] - curve[i]);
}

static double gauss(void) {
    const double u = (rand() + 1.0) / (RAND_MAX + 2.0), v = rand() / (double)RAND_MAX;
    return sqrt(-2 * log(u)) * cos(2 * M_PI * v);
}

bool fds_read_sync(uint16_t id, uint16_t key, uint16_t *length, uint8_t *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return false;
}
bool fds_write_sync(uint16_t id, uint16_t key, uint16_t length, void *buffer) {
    (void)id; (void)key; (void)length; (void)buffer;
    return true;
}
bool lf_carrier_look(lf_carrier_result_t *r) { (void)r; return false; }
bool lf_carrier_check(int32_t learned_ppm10, bool *differs) { (void)learned_ppm10; (void)differs; return false; }

// The reader's carrier crests at the unit's tick 0 and every `period` ticks. The unit finds a crest to about a tick.
static double now, period;
static int32_t reader_ppm10;
static lf_carrier_crest_t crest;
bool lf_carrier_find_crest(int32_t ppm10) {
    now += 16000;
    crest.at = (uint32_t)llround(round(now / period) * period + gauss());
    crest.period_q16 = (uint32_t)lround(128 / (1 + ppm10 / 1e7) * 65536);
    return true;
}

// Plays bursts at a reader. Fills in the level it sees in each part of each burst, for each phase that could be its null.
// aligned: start as the firmware does, else at any time.
enum { BURSTS = 20, PARTS = 17 };
static float levels[128][BURSTS][PARTS];
static void play(bool aligned) {
    const uint32_t burst = (8000000 + played.ticks - 1) / played.ticks * played.ticks;
    for (int b = 0; b < BURSTS; b++) {
        now += 32000 + rand() % 4096;  // the field check
        uint8_t offset;
        assert(lf_emu_trim_on_burst(&offset));
        now += 2000 + rand() % 512;  // the arithmetic
        // As lf_carrier_start_burst()
        const double start = aligned ? (double)lf_carrier_next(&crest, offset - lf_carrier_drift(&crest, played.ticks, burst / played.ticks) / 2,
                                                               (uint32_t)now + 1024)
                                     : now + rand() % 128;
        for (int p = 0; p < PARTS; p++) {
            // The part's phase, from the whole frames before it
            const double cycles_on = floor((double)p / (PARTS - 1) * burst / played.ticks * cycles);
            const double at = start + cycles_on * played.ticks / cycles;
            for (int null = 0; null < 128; null++) {
                levels[null][b][p] = (float)level(at - floor(at / period) * period - null);
            }
        }
        now = start + burst;
        if (now > 2e9) {
            now -= floor(now / period) * period;  // the count starts again
        }
    }
}

static double lowest_in(const float *part) {
    double lowest = 1;
    for (int p = 0; p < PARTS; p++) {
        lowest = fmin(lowest, part[p]);
    }
    return lowest;
}
// Whether a read of half a burst, about 250 ms, has an unreadable level in its middle. first: the part it starts at.
static bool bad_read(const float *part, int first) { return part[first + PARTS / 4] < READABLE; }
static bool dead(const float *part) {
    bool all = true;
    for (int first = 0; first <= PARTS / 2; first++) {
        all = all && bad_read(part, first);
    }
    return all;
}

int main(int argc, char **argv) {
    (void)argv;
    // The trim's, three times its rms error in a strong field
    const int error_ppm = 3;
    lf_emu_options_load();
    srand(1);
    if (argc > 1) {
        printf("type,lowest level at a Proxmark3,bad reads there,bad reads if bursts start at any time,"
               "over all nulls: dead bursts,two dead bursts in a row\n");
    }
    while (next_card()) {
        if (card_mod.modulation != LF_MODULATION_PSK || (card_mod.flags & LF_MODF_CARRIER_134)) {
            continue;
        }
        load();
        double lowest = 1;
        int reads = 0, bad = 0, bad_random = 0, bursts = 0, dead_bursts = 0, pairs = 0;
        for (int32_t ppm = -150; ppm <= 150; ppm += 25) {
            for (int error = -error_ppm; error <= error_ppm; error += error_ppm) {
                // The 0.7 ppm gives each reader another remainder of the ticks in a frame
                reader_ppm10 = 10 * ppm + 7;
                period = 128 / (1 + reader_ppm10 / 1e7);
                assert(lf_emu_options_set(0, (lf_emu_slot_options_t) {LF_EMU_MODE_TRIM, LF_EMU_LEARNED_VALID,
                                                                    (int16_t)(ppm + error)}));
                lf_emu_plan_t plan;
                assert(lf_emu_trim_on_load(0, 0, &card_mod, &plan));
                trim(plan.trim_ppm10);
                now = 0;
                play(true);
                for (int b = 0; b < BURSTS; b++) {
                    lowest = fmin(lowest, lowest_in(levels[PROXMARK_NULL][b]));
                    for (int first = 0; first <= PARTS / 2; first++) {
                        reads++;
                        bad += bad_read(levels[PROXMARK_NULL][b], first);
                    }
                    for (int null = 0; null < 128; null++) {
                        bursts++;
                        dead_bursts += dead(levels[null][b]);
                        pairs += b > 0 && dead(levels[null][b]) && dead(levels[null][b - 1]);
                    }
                }
                now = 0;
                play(false);
                for (int b = 0; b < BURSTS; b++) {
                    for (int first = 0; first <= PARTS / 2; first++) {
                        bad_random += bad_read(levels[PROXMARK_NULL][b], first);
                    }
                }
            }
        }
        if (argc > 1) {
            printf("%s,%.2f,%d of %d,%.3f,%.3f,%d\n", card_name, lowest, bad, reads, (double)bad_random / reads,
                   (double)dead_bursts / bursts, pairs);
            continue;
        }
        // At the Proxmark3, no part of any burst is weak
        assert(lowest > 1.5 * READABLE && bad == 0);
        // Whatever phase is a reader's null, it never sees two unreadable bursts in a row
        assert(pairs == 0);
        // Bursts that start at any time: 21 of 360 reads were weak from start to end on the bench
        assert(bad_random > 0.04 * reads && bad_random < 0.12 * reads);
        printf("%s\n", card_name);
    }
    return 0;
}
"""


# Raw records in the shapes of types whose PSK entries hold more than one period, of the longest FSK type, and of two
# cards for 134.2 kHz readers
SHAPES = {
    "psk1_96": (3, 1, 32, 2, 0, 0, 96),
    "psk2_224_twice": (3, 2, 32, 2, 0, 2, 224),
    "fsk2a_224": (2, 0, 50, 8, 10, 0, 224),
    "diphase_134": (1, 2, 32, 0, 0, 1 | 2 | 8, 128),
    "psk1_134": (3, 1, 32, 2, 0, 8, 64),
}


POLICY = ("lf_emu_trim.c", "lf_emu_options.c", "utils/lf_carrier.c", "utils/line_fit.c")


def cards(count):
    """Cards of every type in the golden files, then the thin codecs' cards for new slots"""
    lines = [
        f"golden {name} {data.hex()}"
        for name, _, size in TYPES
        for data in make_inputs(name, size)[4 : 4 + count]
    ]
    known = {name for name, _, _ in TYPES}
    factory = factory_data()
    lines += [
        f"thin {name} {data.hex()}"
        for name, data in factory.items()
        if name not in known
    ]
    return lines + [f"thin lf_raw {raw_record(*s).hex()}" for s in SHAPES.values()]


def run(program, lines, sources=(), args=()):
    return compile_and_run(
        CARDS + READER + program,
        sources=(*ALL_SOURCES, *sources),
        args=args,
        headers=HEADERS,
        cflags=(*PROTOCOL_CFLAGS, "-O2", "-Wno-unused-function"),
        stdin="\n".join(lines) + "\n",
    )


class TestTrimCarrier(unittest.TestCase):
    def test_reader(self):
        lines = cards(2)
        self.assertEqual(
            [line.split()[1] for line in lines], run(CHECK, lines).splitlines()
        )

    def test_phase(self):
        names = run(PHASE, cards(1), POLICY).splitlines()
        self.assertIn("indala_224" if "indala_224" in names else "lf_raw", names)
        self.assertGreaterEqual(len(names), 3)


if __name__ == "__main__":
    if "--phase" in sys.argv:
        print(run(PHASE, cards(1), POLICY, ["table"]), end="")
    elif "--table" in sys.argv:
        table = run(TABLE, cards(1)).splitlines()
        for i, name in enumerate(SHAPES, len(table) - len(SHAPES)):
            table[i] = table[i].replace("lf_raw", name, 1)
        print("\n".join(table))
    else:
        unittest.main()
