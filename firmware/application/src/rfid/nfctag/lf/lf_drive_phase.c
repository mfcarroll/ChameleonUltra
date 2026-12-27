#include "lf_drive_phase.h"

#include <math.h>

#include "lf_carrier_look.h"
#include "utils/lf_wave.h"

#define TICKS_PER_US (16u)
#define POLARITY (0x8000u)

#define SAMPLES (42u)
// From the start of the samples to the last one, with some room
#define SAMPLES_TICKS (SAMPLES * LF_CARRIER_SAADC_CC + 30u * TICKS_PER_US)
// The least time from one look to the next, for cards with short frames
#define EVERY_US (30000u)
// From the driver's edge to a sample that shows the reader alone
#define SETTLE_TICKS (320)
// A PWM edge comes this long after its count
#define LAG_TICKS (14)
// The least samples for a fit
#define MIN_SAMPLES (6u)

// With no reader, one Ultra gave a level of about 240 and a ripple of up to 216, from its own signal. A Proxmark3 gave
// 3800 and 1600 or more. If the reader's ripple is weaker than MIN_RIPPLE, the card's own rest moves the crest by more
// than TOLERANCE.
#define MIN_LEVEL (700.0f)
#define MIN_RIPPLE (650u)
#define TOLERANCE (8)
// The largest rms of what the fit leaves, over the ripple. A field that comes up between the samples leaves more.
#define MAX_REST (0.15f)

typedef enum { STEP_SAMPLE, STEP_FIT, STEP_RESTORE } step_t;

static struct {
    step_t step;
    uint16_t entries;
    uint32_t frame_ticks;
    uint32_t every_ticks;
    uint32_t frame;       // the count at the start of the frame that has the look
    int32_t ppm10;
    uint16_t changed;     // STEP_RESTORE: this entry was changed for one frame
    uint16_t top;         // and had this counter_top
} m_phase;

static lf_drive_phase_counters_t m_count;
static bool m_shifted;  // the last look ended in a shift

void lf_drive_phase_counters(lf_drive_phase_counters_t *c, bool clear) {
    *c = m_count;
    if (clear) {
        m_count = (lf_drive_phase_counters_t) {0};
    }
}

static int32_t ticks_until(uint32_t count) {
    return (int32_t)(count - lf_carrier_count());
}

static void next_step(step_t step, uint32_t at) {
    m_phase.step = step;
    lf_carrier_wake_at(at);
}

static void next_look(void) {
    do {
        m_phase.frame += m_phase.every_ticks;
    } while (ticks_until(m_phase.frame) < (int32_t)(100u * TICKS_PER_US));
    next_step(STEP_SAMPLE, m_phase.frame);
}

// How long the samples show the reader in the period of an entry, and from when on
static int32_t clear_ticks(const nrf_pwm_values_wave_form_t *v, int32_t *from) {
    const uint16_t compare = v->channel_0 & ~POLARITY;
    const bool low_first = !(v->channel_0 & POLARITY);
    *from = (low_first ? 0 : compare) + SETTLE_TICKS;
    return (low_first ? compare : v->counter_top) - *from;
}

void lf_drive_phase_begin(uint16_t entries, uint32_t frame_ticks, int32_t ppm10) {
    m_phase.entries = entries;
    m_phase.frame_ticks = frame_ticks;
    m_phase.every_ticks = (EVERY_US * TICKS_PER_US + frame_ticks - 1u) / frame_ticks * frame_ticks;
    m_phase.frame = lf_carrier_loop_start();
    m_phase.ppm10 = ppm10;
    next_look();
}

void lf_drive_phase_end(void) {
    lf_carrier_wake_stop();
    if (m_phase.step == STEP_RESTORE) {
        nrf_pwm_values_wave_form_t *v = &lf_wave_buffer()[m_phase.changed];
        v->counter_top = m_phase.top;
        m_phase.step = STEP_SAMPLE;
    }
}

// Sets how many ticks later the frame should start. Returns false if the samples show no reader, or a weak one.
static bool phase_error(const int16_t *x, uint32_t last, int32_t *error) {
    const nrf_pwm_values_wave_form_t *v = lf_wave_buffer();
    lf_carrier_fit_t fit;
    lf_carrier_fit_begin(&fit, LF_CARRIER_LOOK_HZ, m_phase.ppm10);
    uint16_t i = 0;
    int32_t start = (int32_t)(m_phase.frame - last) + LAG_TICKS;  // of entry i
    for (uint32_t k = 0; k < SAMPLES; k++) {
        const int32_t t = -(int32_t)((SAMPLES - 1u - k) * LF_CARRIER_SAADC_CC);
        while (i < m_phase.entries && t >= start + v[i].counter_top) {
            start += v[i++].counter_top;
        }
        if (i == m_phase.entries) {
            break;
        }
        int32_t from;
        const int32_t ticks = clear_ticks(&v[i], &from);
        if (t >= start + from && t < start + from + ticks) {
            lf_carrier_fit_add(&fit, t, x[k]);
        }
    }
    float level, rest;
    uint16_t ripple;
    int32_t crest;
    if (fit.n < MIN_SAMPLES || !lf_carrier_fit_end(&fit, &level, &ripple, &crest, &rest)) {
        m_count.few++;
        return false;
    }
    m_count.last_level = (uint32_t)level;
    m_count.last_ripple = ripple;
    if (level < MIN_LEVEL || ripple < MIN_RIPPLE || rest > MAX_REST * (float)ripple) {
        if (level < MIN_LEVEL) {
            m_count.low_level++;
        } else if (ripple < MIN_RIPPLE) {
            m_count.low_ripple++;
        } else {
            m_count.rest++;
        }
        return false;
    }
    // The crest next to the frame's start, at the reader's own frequency
    const float cycle = 128.0f / (1.0f + (float)m_phase.ppm10 / 1e7f);
    const float late = (float)((int32_t)(last - m_phase.frame) + crest + (int32_t)LF_DRIVE_PHASE);
    *error = (int32_t)lroundf(late - cycle * roundf(late / cycle));
    return true;
}

// Makes one period later in this frame longer, or shorter, for one time
static void shift(int32_t ticks) {
    nrf_pwm_values_wave_form_t *v = lf_wave_buffer();
    // The PWM reads a period's values up to one period ahead
    const uint32_t now = lf_carrier_count();
    uint32_t start = m_phase.frame, before = start;
    uint16_t i = 0;
    while (i < m_phase.entries && (int32_t)(before - now) < (int32_t)(50u * TICKS_PER_US)) {
        before = start;
        start += v[i++].counter_top;
    }
    // Three periods more, in case the PWM reads its values earlier than that (the review of 2026-12-27, finding 1)
    for (uint8_t more = 0; more < 3 && i < m_phase.entries; more++) {
        before = start;
        start += v[i++].counter_top;
    }
    if (i == m_phase.entries) {
        m_count.no_room++;
        next_look();
        return;
    }
    // `start` is now the start of entry i, and `before` that of the one ahead of it
    m_phase.changed = i;
    m_phase.top = v[i].counter_top;
    v[i].counter_top = (uint16_t)(m_phase.top + ticks);
    if (ticks_until(before) <= 0) {
        // An interrupt came between, so the PWM may have read either value, and the count of the frames isn't known any
        // more. The next pause starts it again.
        v[i].counter_top = m_phase.top;
        lf_carrier_wake_stop();
        m_count.late++;
        return;
    }
    m_phase.frame += (uint32_t)ticks;
    m_count.shifts++;
    m_count.sum_abs += (uint32_t)(ticks < 0 ? -ticks : ticks);
    m_shifted = true;
    const uint32_t restore = start + m_phase.top / 2u;
    next_step(STEP_RESTORE, restore);
    if (ticks_until(restore) <= 0) {
        // The compare value came after its count and wouldn't fire (the review's finding 5). Put the period back now.
        v[i].counter_top = m_phase.top;
        m_phase.step = STEP_SAMPLE;
        lf_carrier_wake_stop();
        m_count.late++;
    }
}

void lf_drive_phase_step(void) {
    if (m_phase.step == STEP_SAMPLE) {
        // A late interrupt is fine as long as the samples end well within the frame
        if (ticks_until(m_phase.frame + m_phase.frame_ticks / 2u) > (int32_t)SAMPLES_TICKS &&
                lf_carrier_sample_start(SAMPLES)) {
            next_step(STEP_FIT, lf_carrier_count() + SAMPLES_TICKS);
        } else {
            m_count.unsampled++;
            next_look();
        }
        return;
    }
    if (m_phase.step == STEP_RESTORE) {
        lf_wave_buffer()[m_phase.changed].counter_top = m_phase.top;
        next_look();
        return;
    }
    static int16_t x[SAMPLES];
    uint32_t last;
    int32_t error;
    const bool after_shift = m_shifted;
    m_shifted = false;
    m_count.looks++;
    if (!lf_carrier_sample_end(x, SAMPLES, &last)) {
        m_count.unsampled++;
        next_look();
        return;
    }
    if (!phase_error(x, last, &error)) {
        next_look();
        return;
    }
    m_count.last_error = error;
    const bool off = error > TOLERANCE || error < -TOLERANCE;
    if (after_shift) {
        if (off) {
            m_count.after_bad++;
        } else {
            m_count.after_ok++;
        }
    }
    if (off) {
        shift(error);
    } else {
        m_count.in_tolerance++;
        next_look();
    }
}
