#!/usr/bin/env python3
"""Host tests for the reader carrier estimator in lf_carrier.c, on made-up and recorded carriers."""

import json
import math
import os
import unittest
import zlib
from pathlib import Path

from lf_host import compile_and_run

SOURCES = ["utils/lf_carrier.c", "utils/line_fit.c"]

# A folder with recordings of a Proxmark's carrier: q95.jsonl (LF divisor 95) and q96.jsonl (divisor 96). Each line is
# {"x": [samples]}, 2048 samples of LF_RSSI from just after field-on. Without the folder, that test is skipped.
RECORDINGS = os.environ.get("LF_CARRIER_RECORDINGS")

# Where harmonics fold onto the carrier's line: nominal Hz, centre in ppm, half width in ppm (see lf_carrier.h)
FOLDS = (
    (125000, 12660, 3000),
    (125000, -27850, 3000),
    (125000, -9850, 1500),
    (134200, 6120, 4500),
    (134200, -29800, 1500),
    (134200, -19035, 1500),
)

HARNESS = r"""
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "utils/lf_carrier.h"

#define PI 3.14159265358979323846
#define UNIT_SAMPLE_HZ (16e6 / LF_CARRIER_SAADC_CC)

static unsigned long long state = 1;
static double uniform(void) {
    state = state * 6364136223846793005ull + 1442695040888963407ull;
    return (double)(state >> 11) / 9007199254740992.0;
}
static double gauss(void) {
    const double u = 1.0 - uniform();
    return sqrt(-2.0 * log(u)) * cos(2.0 * PI * uniform());
}

// The carrier's harmonics in dB, the first to the 11th, as in a recording of a Proxmark
static const double HARMONICS[11] = {0,     -14.6, -29.8, -34.4, -38.9, -43.8,
                                     -47.8, -53.3, -56.5, -54.3, -54.9};

typedef struct {
    double nominal, ppm, unit_ppm, ripple, noise;
    int restart;  // the sample at which the carrier starts again at another phase, 0 for none
    double turns; // how far the phase moves there
    int on;       // samples before this have no carrier
    int off;      // samples from here on have no carrier, 0 for none
    double step;  // a jump of the level halfway
    double hum;   // the amplitude of a 1600 Hz tone
} carrier_t;

// Returns the phase of the carrier's first harmonic at sample 0, in turns
static double make(const carrier_t *c, int16_t *x, int n) {
    const double hz = c->nominal * (1.0 + c->ppm * 1e-6);
    const double sample_hz = UNIT_SAMPLE_HZ * (1.0 + c->unit_ppm * 1e-6);
    const double drift = (uniform() - 0.5) * c->ripple;
    const double start = uniform();
    double phase[11];
    for (int h = 0; h < 11; h++) {
        phase[h] = uniform();
    }
    for (int i = 0; i < n; i++) {
        double turns = start + hz * i / sample_hz;
        if (c->restart && i >= c->restart) {
            turns += c->turns;
        }
        double y = 4000.0 + drift * i / n + c->noise * gauss() + (i >= n / 2 ? c->step : 0.0) +
                   c->hum * sin(2.0 * PI * 1600.0 * i / UNIT_SAMPLE_HZ);
        for (int h = 0; h < 11 && i >= c->on && !(c->off && i >= c->off); h++) {
            y += c->ripple / 2.0 * pow(10.0, HARMONICS[h] / 20.0) * cos(2.0 * PI * ((h + 1) * turns + phase[h]));
        }
        x[i] = (int16_t)lround(y);
    }
    return start + phase[0];
}

// How far, in ticks, lf_carrier_crest() puts a crest from the nearest one of the carrier in x. phase is the carrier's
// phase in turns at sample 0.
static double crest_error(const int16_t *x, double phase, double nominal, double ppm, int32_t ppm10, uint32_t first,
                          bool *found) {
    lf_carrier_crest_t c;
    *found = lf_carrier_crest(x, (uint32_t)nominal, ppm10, first + (LF_CARRIER_CREST_N - 1) * LF_CARRIER_SAADC_CC, &c);
    if (!*found) {
        return 0;
    }
    const double period = 16e6 / (nominal * (1.0 + ppm * 1e-6));
    const double turns = phase + (double)(int32_t)(c.at - first) / period;
    return (turns - round(turns)) * period;
}

static double true_ppm(const carrier_t *c) {
    return ((1.0 + c->ppm * 1e-6) / (1.0 + c->unit_ppm * 1e-6) - 1.0) * 1e6;
}

// The amplitude of the line at hz, in double precision
static double line(const int16_t *x, int n, double hz) {
    double mean = 0, re = 0, im = 0;
    for (int i = 0; i < n; i++) {
        mean += x[i];
    }
    mean /= n;
    for (int i = 0; i < n; i++) {
        const double y = (x[i] - mean) * (0.5 - 0.5 * cos(2.0 * PI * i / (n - 1)));
        re += y * cos(2.0 * PI * hz * i / UNIT_SAMPLE_HZ);
        im += y * sin(2.0 * PI * hz * i / UNIT_SAMPLE_HZ);
    }
    return hypot(re, im);
}

// A long recording's carrier near guess (the alias, in Hz), in ppm of 125 kHz: a search in steps that shrink to 0.01 Hz
static double reference(const int16_t *x, int n, double guess) {
    double at = guess, peak = line(x, n, at);
    for (double step = 25.0; step > 0.01; step /= 2.0) {
        for (int moved = 1; moved;) {
            moved = 0;
            for (int side = -1; side <= 1; side += 2) {
                const double value = line(x, n, at + side * step);
                if (value > peak) {
                    peak = value;
                    at += side * step;
                    moved = 1;
                }
            }
        }
    }
    return ((UNIT_SAMPLE_HZ + at) / 125000.0 - 1.0) * 1e6;
}

int main(int argc, char **argv) {
    static int16_t x[2048];
    static float work[LF_CARRIER_WORK_N];
    lf_carrier_result_t r;
    uint16_t ripple;
    if (argc == 2 && strcmp(argv[1], "next") == 0) {
        // lf_carrier_next(), with crests before and after the count wraps
        for (int i = 0; i < 200000; i++) {
            const double period = 128.0 * (1.0 + (uniform() - 0.5) * 0.06);
            const lf_carrier_crest_t c = {.at = (uint32_t)(uniform() * 4294967296.0),
                                          .period_q16 = (uint32_t)lround(period * 65536)};
            const int32_t offset = (int32_t)(uniform() * 300) - 40;
            const uint32_t ahead = (uint32_t)(uniform() * (i % 2 ? 1000.0 : 200000.0));  // up to 12.5 ms
            const uint32_t at = lf_carrier_next(&c, offset, c.at + ahead);
            const double turns = ((double)(int32_t)(at - c.at) - offset) / period;
            if ((int32_t)(at - c.at - ahead) < 0 || fabs(turns - round(turns)) * period > 1.02 ||
                ((int32_t)ahead > offset && at - c.at - ahead > period + 1)) {
                printf("%f %d %u\n", period, offset, ahead);
                return 1;
            }
            // Each frame is this many ticks off a whole number of cycles. All of them can come to more than half a cycle.
            const uint16_t frames = 2 + (uint16_t)(uniform() * 254);
            const double cycles = 512 + floor(uniform() * 7000);
            const uint32_t length = (uint32_t)llround(period * cycles + uniform() * 2 - 1);
            const double off = (length - period * cycles) * frames;
            if (fabs(lf_carrier_drift(&c, length, frames) - off) > 1.1 + cycles * frames / 131072) {
                printf("%f %f %u\n", period, off, length);
                return 1;
            }
        }
        return 0;
    }
    if (argc == 2 && strcmp(argv[1], "recordings") == 0) {
        // In: 2048 samples for each recording. Out: status, estimate and reference in ppm. The look starts at sample 4,
        // because the firmware throws away the first 4 samples of a field.
        for (int v, n = 0; scanf("%d", &v) == 1;) {
            x[n++] = (int16_t)v;
            if (n == 2048) {
                n = 0;
                lf_carrier_estimate(x + 4, 125000, work, &r);
                const double guess = 125000.0 * (1.0 + r.ppm10 / 1e7) - UNIT_SAMPLE_HZ;
                printf("%d %.1f %.3f\n", r.status, r.ppm10 / 10.0, reference(x + 200, 1848, guess));
            }
        }
        return 0;
    }
    // In, on each line: a seed, mode, nominal, ppm, unit ppm, ripple, noise, restart, turns, on, off, step, hum, learned
    // ppm and a count.
    // Out: the true ppm, then for "look" the status, estimate, ripple and SNR, and for "check" the answer and ripple.
    char mode[8];
    carrier_t c;
    double learned;
    int count;
    while (scanf("%llu %7s %lf %lf %lf %lf %lf %d %lf %d %d %lf %lf %lf %d", &state, mode, &c.nominal, &c.ppm,
                 &c.unit_ppm, &c.ripple, &c.noise, &c.restart, &c.turns, &c.on, &c.off, &c.step, &c.hum, &learned,
                 &count) == 15) {
        for (int k = 0; k < count; k++) {
            if (strcmp(mode, "look") == 0) {
                make(&c, x, LF_CARRIER_LOOK_N);
                const int status = lf_carrier_estimate(x, (uint32_t)c.nominal, work, &r);
                if (status != r.status) {
                    return 1;
                }
                printf("%.3f %d %.1f %u %u\n", true_ppm(&c), r.status, r.ppm10 / 10.0, r.ripple, r.snr_db);
            } else if (strcmp(mode, "crest") == 0) {
                const double phase = make(&c, x, LF_CARRIER_CREST_N);
                bool found;
                const uint32_t first = (uint32_t)(uniform() * 4294967296.0);
                const double error = crest_error(x, phase, c.nominal, true_ppm(&c), (int32_t)lround(learned * 10.0),
                                                 first, &found);
                printf("%.3f %d %.3f\n", true_ppm(&c), found, error);
            } else {
                make(&c, x, LF_CARRIER_CHECK_N);
                const int differs = lf_carrier_differs(x, (uint32_t)c.nominal, (int32_t)lround(learned * 10.0), &ripple);
                printf("%.3f %d %u\n", true_ppm(&c), differs, ripple);
            }
        }
    }
    return 0;
}
"""

OK, WEAK, NO_LINE, UNSTEADY, FAR = range(5)


def case(
    mode,
    nominal,
    ppm,
    ripple,
    noise=2,
    unit_ppm=0,
    restart=0,
    turns=0,
    on=0,
    off=0,
    step=0,
    hum=0,
    learned=0,
    count=1,
):
    fields = (
        f"{mode} {nominal} {ppm} {unit_ppm} {ripple} {noise} {restart} {turns} {on} {off} "
        f"{step} {hum} {learned} {count}"
    )
    # Each case has its own seed, so that a new case leaves the others' samples as they are
    return f"{zlib.crc32(fields.encode())} {fields}"


def run(cases):
    out = compile_and_run(
        HARNESS,
        sources=SOURCES,
        stdin="\n".join(cases),
        cflags=("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover"),
    )
    return [[float(field) for field in line.split()] for line in out.splitlines()]


def rms(errors):
    return math.sqrt(sum(e * e for e in errors) / len(errors))


def folded(nominal, ppm):
    return any(n == nominal and abs(ppm - at) <= width for n, at, width in FOLDS)


class TestLfCarrier(unittest.TestCase):
    def sweep(self, nominal, ripple, noise):
        """Looks at readers from -32,000 to +32,000 ppm. Returns (errors, their count, errors where harmonics fold)."""
        cases = []
        for ppm in range(-31900, 31901, 400):
            for unit_ppm in (-40, 0, 40):
                cases.append(
                    case(
                        "look", nominal, ppm, ripple, noise, unit_ppm=unit_ppm, count=4
                    )
                )
        errors, bad = [], []
        looks = 0
        for want, status, got, _, _ in run(cases):
            in_fold = folded(nominal, want)
            looks += not in_fold
            if status == OK:
                (bad if in_fold else errors).append(got - want)
            elif in_fold:
                self.assertEqual(status, UNSTEADY)
        return errors, looks, bad

    def test_accuracy(self):
        # Nearly clean samples show the method's own error
        for nominal in (125000, 134200):
            for ripple, limit in ((400, 3.5), (100, 30.0)):
                with self.subTest(nominal=nominal, ripple=ripple):
                    errors, looks, bad = self.sweep(nominal, ripple, 2)
                    self.assertEqual(len(errors), looks)
                    self.assertLess(max(map(abs, errors)), limit)
                    self.assertLess(max(map(abs, bad)), 140)

    def test_accuracy_with_a_units_noise(self):
        # A unit's samples have noise of about 12.5 counts rms, whatever the ripple. In 512 samples, no method can get
        # below 0.8, 3.4 and 14 ppm rms at these ripples.
        for nominal in (125000, 134200):
            for ripple, limit, worst, accepted in (
                (1700, 1.5, 6, 1.0),
                (400, 5.0, 20, 1.0),
                (100, 21.0, 80, 0.7),
            ):
                with self.subTest(nominal=nominal, ripple=ripple):
                    errors, looks, _ = self.sweep(nominal, ripple, 12.5)
                    self.assertGreaterEqual(len(errors), accepted * looks)
                    self.assertLess(rms(errors), limit)
                    self.assertLess(max(map(abs, errors)), worst)

    def test_pinned(self):
        # One look or check for each limit. If the arithmetic changes on purpose, check the limits on a unit again.
        jump = {"noise": 0, "restart": 256}
        looks = (
            # The case, then the status, ppm, ripple and SNR
            (case("look", 125000, -108, 50, noise=1), OK, -105.7, 57, 39),
            (case("look", 125000, -108, 100, noise=12), OK, -115.4, 159, 25),
            (case("look", 125000, 2068, 400, noise=12.5), OK, 2066.4, 480, 36),
            # A low tone that is stronger than the carrier
            (case("look", 125000, -108, 400, hum=4000), OK, -109.8, 963, 47),
            # The carrier starts inside the look's first block, or after it
            (case("look", 125000, -108, 400, on=89), NO_LINE, 0, None, 18),
            (case("look", 125000, -108, 400, on=140), WEAK, 0, 12, 0),
            # Two ticks are a larger part of a cycle at 134.2 kHz
            (
                case("look", 134200, -10400, 1700, turns=0.0265, **jump),
                OK,
                -10337.6,
                2167,
                53,
            ),
            (
                case("look", 134200, -10400, 1700, turns=0.029, **jump),
                UNSTEADY,
                None,
                None,
                None,
            ),
            (case("look", 125000, 31970, 1700, noise=0), OK, 31969.9, None, None),
            (case("look", 125000, 32030, 1700, noise=0), FAR, 32030.0, None, None),
        )
        for (_, *want), (_, status, *values) in zip(
            looks, run([look[0] for look in looks])
        ):
            self.assertEqual(status, want[0])
            for value, expected, delta in zip(values, want[1:], (0.11, 1, 1)):
                if expected is not None:
                    self.assertAlmostEqual(value, expected, delta=delta)
        checks = [
            (d, ripple, case("check", 125000, d - 108, ripple, noise=0, learned=-108))
            for ripple, limits in ((1700, (65, 85)), (300, (200, 320)))
            for d in (-limits[1], -limits[0], *limits)
        ]
        results = run([check[2] for check in checks])
        self.assertEqual([row[1] for row in results], [1, 0, 0, 1] * 2)

    def test_weak(self):
        for _, status, got, ripple, snr in run(
            [
                case("look", 125000, 100, 30, count=20),
                # The ripple reads about 1.3 times too high at 134.2 kHz
                case("look", 134200, 100, 23, count=20),
                case("look", 125000, 0, 0, noise=0),
                # The field goes in the last block
                case("look", 125000, 100, 400, off=384, count=20),
            ]
        ):
            self.assertEqual((status, got, snr), (WEAK, 0, 0))
            self.assertLess(ripple, 50)

    def test_crest(self):
        # In ticks of the 128 in a carrier cycle. A burst's phase has about 30 to spare.
        for ripple, limit, worst in ((1700, 1.0, 4), (400, 2.5, 9), (100, 9.0, 35)):
            for ppm in (-10448, -108.6, 0, 2068):
                with self.subTest(ripple=ripple, ppm=ppm):
                    rows = run(
                        [
                            # The trim can be some ppm off
                            case(
                                "crest",
                                125000,
                                ppm,
                                ripple,
                                12.5,
                                learned=ppm + 5,
                                count=500,
                            )
                        ]
                    )
                    self.assertTrue(all(row[1] for row in rows))
                    errors = [row[2] for row in rows]
                    self.assertLess(rms(errors), limit)
                    self.assertLess(max(map(abs, errors)), worst)
        rows = run([case("crest", 125000, 0, 30, count=20)])
        self.assertTrue(not any(row[1] for row in rows))

    def test_next(self):
        compile_and_run(
            HARNESS,
            sources=SOURCES,
            args=["next"],
            cflags=("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover"),
        )

    def test_no_carrier(self):
        # A unit's noise is usually enough ripple to pass the limit
        results = run(
            [case("look", 125000, 0, 0, noise=n, count=200) for n in (12.5, 100)]
        )
        self.assertLessEqual({row[1] for row in results}, {WEAK, NO_LINE})
        self.assertTrue(all(row[2] == 0 for row in results))
        self.assertGreater(sum(row[1] == NO_LINE for row in results), 380)
        checks = run([case("check", 125000, 0, 0, noise=12.5, count=200)])
        self.assertGreater(sum(row[1] for row in checks), 100)

    def test_unsteady(self):
        cases = []
        for nominal in (125000, 134200):
            for restart in range(96, 417, 32):
                for turns in (0.1, 0.25, 0.5, 0.75):
                    cases.append(
                        case("look", nominal, -108, 400, restart=restart, turns=turns)
                    )
        self.assertEqual({row[1] for row in run(cases)}, {UNSTEADY})

    def test_small_restart(self):
        # A restart that moves the phase by under 5 % of a cycle can pass, and so can any restart within about 30
        # samples of either end. The result is then up to 100 ppm off.
        cases = [
            case("look", 125000, -108, 400, restart=restart, turns=turns / 1000)
            for restart in range(16, 512, 8)
            for turns in range(-50, 51, 5)
        ]
        errors = [got - want for want, status, got, _, _ in run(cases) if status == OK]
        self.assertGreater(len(errors), 0)
        self.assertLess(max(map(abs, errors)), 105)

    def test_level_step(self):
        # A jump of the detector's level
        results = run([case("look", 125000, -108, 400, step=200, count=50)])
        for want, status, got, _, _ in results:
            if status == OK:
                self.assertLess(abs(got - want), 30)

    def test_far(self):
        cases = [
            case("look", nominal, ppm, 400, count=5)
            for nominal in (125000, 134200)
            for ppm in (-60000, -36000, -32100, 32100, 36000, 60000)
        ]
        cases.append(case("look", 125000, 73600, 400, count=5))  # 134.2 kHz
        cases.append(case("look", 134200, -68554, 400, count=5))  # 125 kHz
        self.assertEqual({row[1] for row in run(cases)}, {FAR})

    def test_differs(self):
        # Harmonics that fold near the line make the check answer "differs" for the learned reader too. The values here
        # keep clear of that.
        for nominal, values in (
            (125000, (-10400, -108, 0, 2068)),
            (134200, (-10400, -6500)),
        ):
            for learned in values:
                same = [
                    case("check", nominal, learned + d, ripple, learned=learned)
                    for ripple in (400, 1700)
                    for d in (-40, 0, 40)
                ]
                other = [
                    case("check", nominal, learned + d, 1700, learned=learned)
                    for d in (-10500, -2000, -300, 300, 2000, 10500)
                ]
                # 90,000 over a ripple of 300 is 300 ppm
                weaker = [
                    case("check", nominal, learned + 100, 300, learned=learned),
                    case("check", nominal, learned + 700, 300, learned=learned),
                    case("check", nominal, learned + 5000, 20, learned=learned),
                ]
                with self.subTest(nominal=nominal, learned=learned):
                    self.assertEqual([row[1] for row in run(same)], [0] * len(same))
                    self.assertEqual([row[1] for row in run(other)], [1] * len(other))
                    self.assertEqual([row[1] for row in run(weaker)], [0, 1, 0])

    @unittest.skipUnless(RECORDINGS, "LF_CARRIER_RECORDINGS is not set")
    def test_recordings(self):
        errors = []
        for name, count in (("q95", 24), ("q96", 12)):
            lines = Path(str(RECORDINGS), f"{name}.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), count)
            samples = " ".join(str(v) for line in lines for v in json.loads(line)["x"])
            out = compile_and_run(
                HARNESS, sources=SOURCES, args=["recordings"], stdin=samples
            )
            rows = [[float(v) for v in line.split()] for line in out.splitlines()]
            self.assertTrue(all(row[0] == OK for row in rows))
            # One reader and one unit made each file, so the recordings share a reference
            reference = sum(row[2] for row in rows) / count
            errors += [row[1] - reference for row in rows]
        print(
            f"\n{len(errors)} recordings: {rms(errors):.2f} ppm rms, {max(map(abs, errors)):.2f} at most"
        )
        self.assertLess(rms(errors), 1.05)
        self.assertLess(max(map(abs, errors)), 2.2)


if __name__ == "__main__":
    unittest.main()
