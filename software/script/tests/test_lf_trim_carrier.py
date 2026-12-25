#!/usr/bin/env python3
"""
Host tests of the trim against a reader whose carrier is off from this unit's clock.

The model reader samples the emulated card once per cycle of its own carrier. Run this file with --table to print each
type's step, worst residual and fade spacing.
"""

import sys
import unittest

from lf_host import compile_and_run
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


# Raw records in the shapes of types whose PSK entries hold more than one period, of the longest FSK type, and of two
# cards for 134.2 kHz readers
SHAPES = {
    "psk1_96": (3, 1, 32, 2, 0, 0, 96),
    "psk2_224_twice": (3, 2, 32, 2, 0, 2, 224),
    "fsk2a_224": (2, 0, 50, 8, 10, 0, 224),
    "diphase_134": (1, 2, 32, 0, 0, 1 | 2 | 8, 128),
    "psk1_134": (3, 1, 32, 2, 0, 8, 64),
}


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


def run(program, lines):
    return compile_and_run(
        CARDS + READER + program,
        sources=ALL_SOURCES,
        cflags=(*PROTOCOL_CFLAGS, "-O2", "-Wno-unused-function"),
        stdin="\n".join(lines) + "\n",
    )


class TestTrimCarrier(unittest.TestCase):
    def test_reader(self):
        lines = cards(2)
        self.assertEqual(
            [line.split()[1] for line in lines], run(CHECK, lines).splitlines()
        )


if __name__ == "__main__":
    if "--table" in sys.argv:
        table = run(TABLE, cards(1)).splitlines()
        for i, name in enumerate(SHAPES, len(table) - len(SHAPES)):
            table[i] = table[i].replace("lf_raw", name, 1)
        print("\n".join(table))
    else:
        unittest.main()
