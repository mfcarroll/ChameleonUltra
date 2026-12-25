#include "lf_modulation.h"

#include <stddef.h>
#include <stdlib.h>

#include "lf_bits.h"

// The PWM's falling-edge polarity bit
#define POLARITY (0x8000u)
// The smallest counter_top the PWM accepts
#define COUNTER_TOP_MIN (3)
// The largest counter_top that leaves room for a compare value above it
#define COUNTER_TOP_MAX (POLARITY - 2)

#define PWM_TRIM_HZ (16000000u)
#define CARRIER_HZ (125000u)
#define CARRIER_134_HZ (134200u)

// The longest entry holds one level for a whole bit
_Static_assert(UINT8_MAX * LF_TICKS_PER_CYCLE_TRIM <= COUNTER_TOP_MAX, "a bit doesn't fit counter_top");

static bool terminator_ok(const lf_modulation_t *m) {
    if (!(m->flags & LF_MODF_TERMINATOR)) {
        return true;
    }
    if (m->flags & LF_MODF_TWICE) {
        return false;
    }
    const bool invert = m->flags & LF_MODF_INVERT;
    return m->modulation == LF_MODULATION_FSK ||
           (m->modulation == LF_MODULATION_ASK &&
            ((m->coding == LF_ASK_MANCHESTER && !invert) || (m->coding == LF_ASK_NRZ && invert)));
}

static bool wave_start(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    w->n = 0;
    w->repeats = 0;
    w->longest = 0;
    w->ticks = 0;
    // Starting at half rounds to the nearest tick, not down
    w->remainder = w->nominal_ticks / 2;
    if (w->trim_ticks != 0 && (uint32_t)abs(w->trim_ticks) >= w->nominal_ticks) {
        return false;
    }
    return frame != NULL && w->ticks_per_cycle != 0 && m->bit_cycles != 0 && m->frame_bits != 0 &&
           m->frame_bits <= LF_FRAME_MAX_BITS && terminator_ok(m);
}

// This entry's length with its share of the trim. The remainder runs on from entry to entry, so the rounding errors don't
// add up. lf_wave_trim_ticks() keeps the sum below 32 bits.
static uint16_t trim_entry(lf_wave_t *w, uint16_t counter_top) {
    w->remainder += (uint32_t)counter_top * (uint32_t)abs(w->trim_ticks);
    const uint16_t ticks = w->remainder / w->nominal_ticks;
    w->remainder %= w->nominal_ticks;
    return w->trim_ticks > 0 ? counter_top - ticks : counter_top + ticks;
}

// channel_0 has three kinds of compare value: 0 and any value above counter_top hold a level, and one in between changes it
// there
static bool put(lf_wave_t *w, uint16_t channel_0, uint16_t counter_top) {
    if (w->n >= w->cap) {
        return false;
    }
    if (w->trim_ticks != 0) {
        const uint16_t compare = channel_0 & ~POLARITY;
        const uint16_t nominal = counter_top;
        counter_top = trim_entry(w, counter_top);
        if (compare != 0) {
            // To the nearest tick, and half a tick goes down
            const uint32_t edge = (2u * compare * counter_top + nominal - 1u) / (2u * nominal);
            channel_0 = (channel_0 & POLARITY) | (compare > nominal ? counter_top + 1 : edge);
        }
    }
    if (counter_top < COUNTER_TOP_MIN || counter_top > COUNTER_TOP_MAX) {
        return false;
    }
    if (counter_top > w->longest) {
        w->longest = counter_top;
    }
    w->ticks += counter_top;
    if (w->v != NULL) {
        w->v[w->n] = (nrf_pwm_values_wave_form_t) {
            .channel_0 = channel_0,
            .counter_top = counter_top,
        };
    }
    w->n++;
    return true;
}

// The largest counter_top whose compare value, one more, stays below the polarity bit
#define COUNTER_TOP_MAX (POLARITY - 2)

// Holds one level for a whole entry. LF_MOD is low, which leaves the antenna undamped, until the counter reaches the
// compare value. For an undamped entry that value is above counter_top. If they were equal, the output could glitch for
// one tick.
static bool put_level(lf_wave_t *w, bool undamped, uint16_t counter_top) {
    return put(w, undamped ? counter_top + 1 : 0, counter_top);
}

static uint16_t total_bits(const lf_modulation_t *m) {
    return (m->flags & LF_MODF_TWICE) ? m->frame_bits * 2 : m->frame_bits;
}

bool lf_mod_ask(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    if (!wave_start(m, frame, w) || m->coding > LF_ASK_BIPHASE) {
        return false;
    }
    if (m->coding != LF_ASK_NRZ && m->bit_cycles % 2) {
        return false;
    }
    const bool invert = m->flags & LF_MODF_INVERT;
    const uint16_t bit_ticks = m->bit_cycles * w->ticks_per_cycle;
    const uint16_t half_ticks = bit_ticks / 2;
    bool level = false;

    if ((m->flags & LF_MODF_TERMINATOR) && m->coding == LF_ASK_NRZ) {
        // Damped, undamped, and both again. A reader can't tell this from the data bits 1010.
        for (uint8_t i = 0; i < LF_TERMINATOR_BITS; i++) {
            if (!put_level(w, i % 2, bit_ticks)) {
                return false;
            }
        }
    } else if (m->flags & LF_MODF_TERMINATOR) {
        // Four bit periods in front of the frame: a 1, a period held at the level that starts a 1, and both again.
        // With POLARITY set, a compare value above counter_top holds that level. put_level() would hold the other one.
        for (uint8_t i = 0; i < 2; i++) {
            if (!put(w, POLARITY | half_ticks, bit_ticks) ||
                    !put(w, POLARITY | (bit_ticks + 1), bit_ticks)) {
                return false;
            }
        }
    }

    for (uint16_t i = 0; i < total_bits(m); i++) {
        const bool bit = lf_bit_get(frame, i % m->frame_bits) != invert;
        bool ok;
        if (m->coding == LF_ASK_NRZ) {
            ok = put_level(w, bit, bit_ticks);
        } else if (m->coding == LF_ASK_MANCHESTER) {
            ok = put(w, (bit ? POLARITY : 0) | half_ticks, bit_ticks);
        } else {
            level = !level;
            ok = put_level(w, level, half_ticks);
            if (bit) {
                level = !level;
            }
            ok = ok && put_level(w, level, half_ticks);
        }
        if (!ok) {
            return false;
        }
    }
    return true;
}

// One subcarrier period. Its middle edge falls on a whole carrier cycle, also if `cycles` is odd. A card that drives the
// antenna needs that: at half a cycle, the edge would push the reader's level the other way.
static bool put_period(lf_wave_t *w, uint16_t cycles) {
    return put(w, cycles / 2 * w->ticks_per_cycle, cycles * w->ticks_per_cycle);
}

// Four bit periods in front of an FSK frame: the tone of a 1, an undamped period, and both again
static bool fsk_terminator(const lf_modulation_t *m, uint8_t div, lf_wave_t *w) {
    const uint8_t periods = (uint8_t)((m->bit_cycles + div / 2u) / div);
    const uint16_t tone_cycles = periods * div;
    if (periods == 0 || tone_cycles >= 2u * m->bit_cycles) {
        return false;
    }
    for (uint8_t i = 0; i < LF_TERMINATOR_BITS / 2; i++) {
        for (uint8_t period = 0; period < periods; period++) {
            if (!put_period(w, div)) {
                return false;
            }
        }
        // This also makes up for the tone's rounding, so the frame starts on a bit boundary. At 134.2 kHz, the slowest
        // bits don't fit one entry.
        const uint32_t undamped = (2u * m->bit_cycles - tone_cycles) * w->ticks_per_cycle;
        if (undamped > COUNTER_TOP_MAX || !put_level(w, true, (uint16_t)undamped)) {
            return false;
        }
    }
    return true;
}

static bool fsk_bit(const lf_modulation_t *m, const uint8_t *frame, uint16_t i) {
    return lf_bit_get(frame, i % m->frame_bits) != (bool)(m->flags & LF_MODF_INVERT);
}

// The subcarrier periods in bit i, after `cycles` carrier cycles of the frame
static uint16_t fsk_periods(const lf_modulation_t *m, uint16_t i, uint8_t div, uint32_t cycles) {
    const lf_fsk_edge_t edge = LF_MODF_FSK_EDGE(m->flags);
    if (edge == LF_FSK_FIXED) {
        return (m->bit_cycles + div / 2u) / div;
    }
    const int32_t left = (int32_t)((uint32_t)(i + 1) * m->bit_cycles) - (int32_t)cycles;
    const int32_t twice = edge == LF_FSK_CEIL ? 2 * left : 2 * left - div;
    return twice > 0 ? (uint16_t)((twice + 2 * div - 1) / (2 * div)) : 0;
}

// Which periods of an LF_FSK_WHOLE_FRAME frame change
typedef struct {
    uint32_t end;          // the frame's periods, less one that is left out
    uint32_t longer_from;  // the periods from this one on get one more carrier cycle
} fsk_end_t;

static fsk_end_t fsk_whole_frame(const lf_modulation_t *m, const uint8_t *frame) {
    uint32_t cycles = 0;
    uint32_t n = 0;
    uint32_t ones = 0;  // the periods of the 1 bits at the end
    for (uint16_t i = 0; i < total_bits(m); i++) {
        const bool bit = fsk_bit(m, frame, i);
        const uint8_t div = bit ? m->sub_div_1 : m->sub_div_0;
        const uint16_t periods = fsk_periods(m, i, div, cycles);
        cycles += (uint32_t)periods * div;
        n += periods;
        ones = bit ? ones + periods : 0;
    }
    int32_t missing = (int32_t)((uint32_t)total_bits(m) * m->bit_cycles) - (int32_t)cycles;
    if (missing < 0 && ones > 1) {
        n--;
        ones--;
        missing += m->sub_div_1;
    }
    const uint32_t longer = missing <= 0 ? 0 : (uint32_t)missing < ones ? (uint32_t)missing : ones;
    return (fsk_end_t) {.end = n, .longer_from = n - longer};
}

bool lf_mod_fsk(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    if (!wave_start(m, frame, w) || m->sub_div_0 == 0 || m->sub_div_1 == 0) {
        return false;
    }
    fsk_end_t end = {.end = UINT32_MAX, .longer_from = UINT32_MAX};
    if (LF_MODF_FSK_EDGE(m->flags) == LF_FSK_WHOLE_FRAME) {
        end = fsk_whole_frame(m, frame);
    }
    const bool invert = m->flags & LF_MODF_INVERT;
    uint32_t n = 0;       // periods written since the frame started
    uint32_t cycles = 0;  // carrier cycles written since the frame started
    if ((m->flags & LF_MODF_TERMINATOR) && !fsk_terminator(m, invert ? m->sub_div_0 : m->sub_div_1, w)) {
        return false;
    }

    for (uint16_t i = 0; i < total_bits(m); i++) {
        const uint8_t div = fsk_bit(m, frame, i) ? m->sub_div_1 : m->sub_div_0;
        const uint16_t periods = fsk_periods(m, i, div, cycles);
        // A bit with no period of its own can't be read
        if (periods == 0) {
            return false;
        }
        cycles += (uint32_t)periods * div;
        for (uint16_t period = 0; period < periods && n < end.end; period++, n++) {
            if (!put_period(w, div + (n >= end.longer_from))) {
                return false;
            }
        }
    }
    return true;
}

bool lf_mod_psk(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    if (!wave_start(m, frame, w) || m->coding < LF_PSK_1 || m->coding > LF_PSK_3 || m->sub_div_0 == 0 ||
            m->bit_cycles % m->sub_div_0) {
        return false;
    }
    const uint8_t periods = m->bit_cycles / m->sub_div_0;
    const uint16_t top = m->sub_div_0 * w->ticks_per_cycle;
    const uint8_t periods_per_entry = w->psk_periods != 0 ? w->psk_periods : periods;
    if (periods % periods_per_entry) {
        return false;
    }
    const uint8_t entries_per_bit = periods / periods_per_entry;
    bool phase = m->flags & LF_MODF_INVERT;
    // The waveform loops, so the bit before the first one is the frame's last
    bool last_bit = lf_bit_get(frame, m->frame_bits - 1);

    for (uint16_t i = 0; i < total_bits(m); i++) {
        const bool bit = lf_bit_get(frame, i % m->frame_bits);
        if ((m->coding == LF_PSK_1 && bit != last_bit) || (m->coding == LF_PSK_2 && bit) ||
                (m->coding == LF_PSK_3 && bit && !last_bit)) {
            phase = !phase;
        }
        last_bit = bit;
        for (uint8_t entry = 0; entry < entries_per_bit; entry++) {
            if (!put(w, (phase ? POLARITY : 0) | (top / 2), top)) {
                return false;
            }
        }
    }
    w->repeats = periods_per_entry - 1;
    w->ticks *= periods_per_entry;
    return true;
}

bool lf_wave_render(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    switch (m->modulation) {
        case LF_MODULATION_ASK:
            return lf_mod_ask(m, frame, w);
        case LF_MODULATION_FSK:
            return lf_mod_fsk(m, frame, w);
        case LF_MODULATION_PSK:
            return lf_mod_psk(m, frame, w);
        default:
            return false;
    }
}

uint8_t lf_wave_ticks_per_cycle(const lf_modulation_t *m, bool trimmed) {
    if (m->flags & LF_MODF_CARRIER_134) {
        return LF_TICKS_PER_CYCLE_134;
    }
    if (trimmed) {
        return LF_TICKS_PER_CYCLE_TRIM;
    }
    return m->modulation == LF_MODULATION_PSK ? 8 : 1;
}

uint8_t lf_wave_psk_periods(const lf_modulation_t *m, uint16_t cap) {
    if (m->modulation != LF_MODULATION_PSK || m->sub_div_0 == 0 || m->bit_cycles % m->sub_div_0) {
        return 0;
    }
    const uint16_t periods = m->bit_cycles / m->sub_div_0;
    for (uint16_t p = 1; p < periods; p++) {
        const uint16_t copies = p > 1 ? p : 0;
        if (periods % p == 0 && (uint32_t)total_bits(m) * (periods / p) + copies <= cap) {
            return (uint8_t)p;
        }
    }
    return (uint8_t)periods;
}

int32_t lf_wave_trim_ticks(const lf_modulation_t *m, const lf_wave_t *nominal, int32_t ppm10) {
    if (nominal->ticks == 0 || nominal->longest == 0) {
        return 0;
    }
    if (ppm10 > LF_TRIM_MAX_PPM10) {
        ppm10 = LF_TRIM_MAX_PPM10;
    } else if (ppm10 < -LF_TRIM_MAX_PPM10) {
        ppm10 = -LF_TRIM_MAX_PPM10;
    }
    const uint32_t plays = nominal->repeats + 1u;
    const uint32_t hz = (m->flags & LF_MODF_CARRIER_134) ? CARRIER_134_HZ : CARRIER_HZ;
    // The waveform's carrier cycles, timed by the reader's carrier: cycles * 16 MHz / (hz * (1 + ppm10 / 10^7)). Both
    // sides are divided by 100 to fit 64 bits.
    const uint64_t scaled = (uint64_t)(nominal->ticks / nominal->ticks_per_cycle) * (PWM_TRIM_HZ / 100) * 10000000u;
    const uint64_t divisor = (uint64_t)(hz / 100) * (uint32_t)(10000000 + ppm10) * plays;
    const uint32_t target = (uint32_t)((scaled + divisor / 2) / divisor) * plays;

    // One entry's share of the trim is counter_top * trim / ticks, and the remainder can add one more tick
    const bool longer = target > nominal->ticks;
    uint32_t trim = longer ? target - nominal->ticks : nominal->ticks - target;
    uint32_t limit = (UINT32_MAX - nominal->ticks) / nominal->longest;
    if (longer) {
        const uint64_t room = COUNTER_TOP_MAX - nominal->longest;
        const uint64_t fits = room * nominal->ticks / nominal->longest;
        if (fits < limit) {
            limit = (uint32_t)fits;
        }
    }
    if (trim > limit) {
        trim = limit - limit % plays;
    }
    return longer ? -(int32_t)trim : (int32_t)trim;
}
