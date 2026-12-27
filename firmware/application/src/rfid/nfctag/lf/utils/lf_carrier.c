#include "lf_carrier.h"

#include <math.h>
#include <stdlib.h>

#include "line_fit.h"

#define SAMPLE_HZ (16000000.0f / LF_CARRIER_SAADC_CC)
#define TWO_PI_F (6.2831853f)
#define BLOCK_N (LF_CARRIER_LOOK_N / 4u)
#define FFT_N (LF_CARRIER_WORK_N)  // line_fit() needs one float for each point
#define MIN_LINE_HZ (2000.0f)

// The least ripple worth a result. Looks this weak can still be tens of ppm off. The SNR and spread limits refuse most
// of the bad ones.
#define MIN_RIPPLE (50u)
#define MIN_SNR_DB (20.0f)
// The largest spread of the four blocks' phases around their line, in 16 MHz ticks. Beyond it, the carrier changed
// during the look.
#define MAX_SPREAD_TICKS (2.0f)
// How far a carrier can be from the learned one and still count as the same: SAME_PPM, or SAME_PPM_COUNTS over the
// ripple if that is more. In a weak field, checks of one reader scatter by more than SAME_PPM.
#define SAME_PPM (75.0f)
#define SAME_PPM_COUNTS (90000.0f)

// The carrier's ripple in n samples, from the differences between neighbours, so that a slow change of the detector's
// level doesn't count. At the 23 to 25 kHz that 125 kHz readers fold to, a difference is about 4/3 of the ripple.
// At 134.2 kHz the result is about 1.3 times the ripple.
static uint16_t carrier_ripple(const int16_t *x, uint32_t n) {
    int32_t lo = x[1] - x[0], hi = lo;
    for (uint32_t k = 2; k < n; k++) {
        const int32_t d = x[k] - x[k - 1];
        lo = d < lo ? d : lo;
        hi = d > hi ? d : hi;
    }
    const int32_t v = (hi - lo) * 3 / 4;
    return (uint16_t)(v > UINT16_MAX ? UINT16_MAX : v);
}

static lf_carrier_status_t finish(lf_carrier_result_t *r, lf_carrier_status_t status) {
    r->status = (uint8_t)status;
    return status;
}

lf_carrier_status_t lf_carrier_estimate(const int16_t *x, uint32_t nominal_hz, float *work, lf_carrier_result_t *r) {
    r->ppm10 = 0;
    r->snr_db = 0;
    const uint16_t start = carrier_ripple(x, LF_CARRIER_CHECK_N);
    const uint16_t end = carrier_ripple(x + LF_CARRIER_LOOK_N - LF_CARRIER_CHECK_N, LF_CARRIER_CHECK_N);
    r->ripple = start < end ? start : end;
    if (r->ripple < MIN_RIPPLE) {
        return finish(r, LF_CARRIER_WEAK);
    }

    // A rough frequency from the first block
    float snr;
    const float hz = line_fit(x, BLOCK_N, FFT_N, SAMPLE_HZ, MIN_LINE_HZ, work, &snr);
    r->snr_db = (uint8_t)(snr < 0.0f ? 0.0f : snr > 255.0f ? 255.0f : snr);
    if (hz <= 0.0f || snr < MIN_SNR_DB) {
        return finish(r, LF_CARRIER_NO_LINE);
    }

    // The four blocks' phases at that frequency, in turns. The slope of a straight line through them corrects it.
    float u[4];
    for (uint32_t b = 0; b < 4; b++) {
        u[b] = line_phase(x + b * BLOCK_N, BLOCK_N, hz, SAMPLE_HZ) / TWO_PI_F - hz / SAMPLE_HZ * (float)(b * BLOCK_N);
        u[b] -= b == 0 ? 0.0f : roundf(u[b] - u[b - 1]);
    }
    const float slope = (3.0f * (u[3] - u[0]) + u[2] - u[1]) / 10.0f;
    const float mid = (u[0] + u[1] + u[2] + u[3]) / 4.0f;
    float lo = 0.0f, hi = 0.0f;
    for (uint32_t b = 0; b < 4; b++) {
        const float d = u[b] - mid - slope * ((float)b - 1.5f);
        lo = d < lo ? d : lo;
        hi = d > hi ? d : hi;
    }

    const double line_hz = (double)hz + (double)slope * (double)SAMPLE_HZ / BLOCK_N;
    r->ppm10 = (int32_t)lround((((double)SAMPLE_HZ + line_hz) / nominal_hz - 1.0) * 1e7);
    if ((hi - lo) * (16000000.0f / (float)nominal_hz) > MAX_SPREAD_TICKS) {
        return finish(r, LF_CARRIER_UNSTEADY);
    }
    if (labs((long)r->ppm10) > LF_CARRIER_MAX_PPM * 10L) {
        return finish(r, LF_CARRIER_FAR);
    }
    return finish(r, LF_CARRIER_OK);
}

bool lf_carrier_differs(const int16_t *x, uint32_t nominal_hz, int32_t learned_ppm10, uint16_t *ripple) {
    *ripple = carrier_ripple(x, LF_CARRIER_CHECK_N);
    if (*ripple < MIN_RIPPLE) {
        return false;
    }
    const uint32_t half = LF_CARRIER_CHECK_N / 2u;
    const double carrier = nominal_hz * (1.0 + learned_ppm10 / 1e7);
    const float hz = (float)(carrier - (double)SAMPLE_HZ);
    // The differences between neighbours leave out a slow change of the detector's level. They move both halves'
    // phases by the same amount.
    int16_t d[LF_CARRIER_CHECK_N];
    for (uint32_t k = 0; k + 1 < LF_CARRIER_CHECK_N; k++) {
        d[k] = (int16_t)(x[k + 1] - x[k]);
    }
    d[LF_CARRIER_CHECK_N - 1] = 0;
    // How far the phase at the learned frequency moves from one half to the other, in turns
    float turn = (line_phase(d + half, half, hz, SAMPLE_HZ) - line_phase(d, half, hz, SAMPLE_HZ)) / TWO_PI_F -
                 hz / SAMPLE_HZ * (float)half;
    turn -= roundf(turn);
    const float ppm = turn * SAMPLE_HZ / (float)half / (float)carrier * 1e6f;
    const float limit = SAME_PPM_COUNTS / (float)*ripple;
    return fabsf(ppm) > (limit > SAME_PPM ? limit : SAME_PPM);
}

bool lf_carrier_crest(const int16_t *x, uint32_t nominal_hz, int32_t ppm10, uint32_t last, lf_carrier_crest_t *c) {
    if (carrier_ripple(x, LF_CARRIER_CREST_N) < MIN_RIPPLE) {
        return false;
    }
    const double carrier = nominal_hz * (1.0 + ppm10 / 1e7);
    const double period = 16000000.0 / carrier;
    // line_phase() gives the phase at this sample
    const uint32_t mid = (LF_CARRIER_CREST_N - 1u) / 2u;
    const float turns = line_phase(x, LF_CARRIER_CREST_N, (float)(carrier - (double)SAMPLE_HZ), SAMPLE_HZ) / TWO_PI_F;
    c->at = last - (LF_CARRIER_CREST_N - 1u - mid) * LF_CARRIER_SAADC_CC - (uint32_t)lroundf(turns * (float)period);
    c->period_q16 = (uint32_t)lround(period * 65536.0);
    return true;
}

void lf_carrier_fit_begin(lf_carrier_fit_t *f, uint32_t nominal_hz, int32_t ppm10) {
    *f = (lf_carrier_fit_t) {.turn = TWO_PI_F * (float)nominal_hz / 16e6f * (1.0f + (float)ppm10 / 1e7f)};
}

void lf_carrier_fit_add(lf_carrier_fit_t *f, int32_t t, int16_t y) {
    const float c = cosf(f->turn * (float)t), s = sinf(f->turn * (float)t);
    f->n++;
    f->c += c;
    f->s += s;
    f->cc += c * c;
    f->ss += s * s;
    f->cs += c * s;
    f->y += y;
    f->yc += (float)y * c;
    f->ys += (float)y * s;
    f->yy += (float)y * (float)y;
}

bool lf_carrier_fit_end(const lf_carrier_fit_t *f, float *level, uint16_t *ripple, int32_t *crest,
                        float *rest) {
    if (f->n < 3) {
        return false;
    }
    // Least squares for y = level + a * cos + b * sin, with the means taken out
    const float n = (float)f->n;
    const float cc = f->cc - f->c * f->c / n, ss = f->ss - f->s * f->s / n, cs = f->cs - f->c * f->s / n;
    const float yc = f->yc - f->y * f->c / n, ys = f->ys - f->y * f->s / n;
    const float det = cc * ss - cs * cs;
    if (det < 0.02f * n * n) {
        return false;
    }
    const float a = (yc * ss - ys * cs) / det, b = (ys * cc - yc * cs) / det;
    const float size = 2.0f * sqrtf(a * a + b * b);
    *level = (f->y - a * f->c - b * f->s) / n;
    *ripple = (uint16_t)(size > UINT16_MAX ? UINT16_MAX : size);
    *crest = (int32_t)lroundf(atan2f(b, a) / f->turn);
    const float left = f->yy - f->y * f->y / n - a * yc - b * ys;
    *rest = sqrtf(left > 0.0f ? left / n : 0.0f);
    return true;
}

uint32_t lf_carrier_next(const lf_carrier_crest_t *c, int32_t offset, uint32_t earliest) {
    const uint32_t first = c->at + (uint32_t)offset;
    const int32_t ahead = (int32_t)(earliest - first);
    if (ahead <= 0) {
        return first;
    }
    const uint64_t periods = (((uint64_t)ahead << 16) + c->period_q16 - 1u) / c->period_q16;
    // Rounded up, so that the result isn't before earliest
    return first + (uint32_t)((periods * c->period_q16 + 0xFFFFu) >> 16);
}

int32_t lf_carrier_drift(const lf_carrier_crest_t *c, uint32_t frame_ticks, uint16_t frames) {
    const uint32_t over = (uint32_t)(((uint64_t)frame_ticks << 16) % c->period_q16);
    const int64_t per_frame = over > c->period_q16 / 2u ? (int64_t)over - c->period_q16 : (int64_t)over;
    return (int32_t)(per_frame * frames / 65536);
}
