#pragma once

// The frequency of a reader's carrier, from the ripple that the carrier leaves on LF_RSSI while LF_MOD is held on.
// Plain C with no SDK calls, so a host build can test it.

#include <stdbool.h>
#include <stdint.h>

// The SAADC must sample at 16 MHz / 158, about 101.3 kHz. The carrier is above half of that, so its ripple shows up at
// the carrier's frequency less the sample rate: 23.7 kHz for 125 kHz, 32.9 kHz for 134.2 kHz.
// Don't change this to 100 kHz. 125 kHz is 5/4 of that rate, and the carrier's odd harmonics would then fold onto its
// own line and pull the result.
// Some harmonics still fold close to the line: within about 3000 ppm of +12,660 and -27,850 ppm for 125 kHz, and within
// 4500 ppm of +6,120 ppm for 134.2 kHz. Results there can be tens of ppm off, over 100 at 134.2 kHz, or UNSTEADY.
#define LF_CARRIER_SAADC_CC (158u)
#define LF_CARRIER_LOOK_N (512u)   // samples for lf_carrier_estimate(), 5.06 ms
#define LF_CARRIER_CHECK_N (128u)  // samples for lf_carrier_differs(), 1.26 ms
#define LF_CARRIER_CREST_N (64u)   // samples for lf_carrier_crest(), 0.63 ms
#define LF_CARRIER_WORK_N (256u)   // floats of scratch for lf_carrier_estimate()
#define LF_CARRIER_MAX_PPM (32000)

typedef enum {
    LF_CARRIER_OK = 0,
    LF_CARRIER_WEAK,      // the ripple is too small to measure. Rare on a unit, because of its samples' own noise
    LF_CARRIER_NO_LINE,   // no line stands out of the noise. The usual answer without a carrier
    LF_CARRIER_UNSTEADY,  // the carrier's phase jumped during the look, such as a field that restarted
    LF_CARRIER_FAR,       // more than LF_CARRIER_MAX_PPM from nominal
} lf_carrier_status_t;
// If the field comes up or goes during the look, the status is mostly NO_LINE or UNSTEADY. A few of those looks are OK.

typedef struct {
    int32_t ppm10;    // the carrier against this unit's clock, in tenths of a ppm. Only valid with LF_CARRIER_OK
    uint16_t ripple;  // in ADC counts, of the look's start or its end, whichever is smaller. Noise adds to it, and reads
                      // about 50 to 90 on its own
    uint8_t snr_db;   // 0 if the ripple was too small to look for a line
    uint8_t status;   // lf_carrier_status_t
} lf_carrier_result_t;

// Measures the carrier from LF_CARRIER_LOOK_N samples at x. nominal_hz is 125000 or 134200. work holds
// LF_CARRIER_WORK_N floats. Fills in *r and returns its status.
lf_carrier_status_t lf_carrier_estimate(const int16_t *x, uint32_t nominal_hz, float *work, lf_carrier_result_t *r);

// Whether the carrier in LF_CARRIER_CHECK_N samples at x is too far from learned_ppm10 to be the same reader. Sets
// *ripple. If the ripple is under 50, returns false. Without a carrier, the noise alone usually returns true. If this
// returns true, take a long look and use lf_carrier_estimate()'s answer.
// It compares phases, so it can't tell carriers apart that differ by a multiple of 1582 Hz (12,660 ppm of 125 kHz).
// Its samples are too few to separate the line from a harmonic within about 3 kHz. In a strong field it can then return
// true for the same reader. That happens often from +10,000 to +15,000 ppm of 125 kHz, and mostly from -1000 to +13,000
// ppm of 134.2 kHz.
bool lf_carrier_differs(const int16_t *x, uint32_t nominal_hz, int32_t learned_ppm10, uint16_t *ripple);

// The carrier's crests in the samples of LF_RSSI, on a 16 MHz count that wraps at 32 bits
typedef struct {
    uint32_t at;          // the count at one of the crests
    uint32_t period_q16;  // from one crest to the next, in 1/65536 ticks
} lf_carrier_crest_t;

// Finds a crest in LF_CARRIER_CREST_N samples at x. last is the count at the last sample. ppm10 is the carrier's
// frequency, from lf_carrier_estimate(). If the ripple is under 50, returns false.
bool lf_carrier_crest(const int16_t *x, uint32_t nominal_hz, int32_t ppm10, uint32_t last, lf_carrier_crest_t *c);

// Fits the carrier to samples at any times: begin, add each one, end
typedef struct {
    float turn;  // radians in a tick
    uint32_t n;
    float c, s, cc, ss, cs, y, yc, ys, yy;
} lf_carrier_fit_t;
void lf_carrier_fit_begin(lf_carrier_fit_t *f, uint32_t nominal_hz, int32_t ppm10);
// t: the sample's time in 16 MHz ticks, within about 100000 of 0
void lf_carrier_fit_add(lf_carrier_fit_t *f, int32_t t, int16_t y);
// Sets the samples' level without the ripple, the ripple from peak to peak, the time of the crest next to 0, and the rms of
// what the fit leaves. Returns false if the samples' times can't tell a carrier from a level.
bool lf_carrier_fit_end(const lf_carrier_fit_t *f, float *level, uint16_t *ripple, int32_t *crest,
                        float *rest);

// The first count at or after earliest that is offset ticks after a crest. earliest must be less than 2^31 ticks after
// c->at.
uint32_t lf_carrier_next(const lf_carrier_crest_t *c, int32_t offset, uint32_t earliest);

// How many ticks after its first phase a burst ends. < 0: it ends early. A frame is a whole number of carrier cycles, but
// its trim is a whole number of ticks. A burst of half a second drifts by up to about 20 ticks for most cards,
// and 120 for the shortest raw frame.
int32_t lf_carrier_drift(const lf_carrier_crest_t *c, uint32_t frame_ticks, uint16_t frames);
