#include "lf_modulation.h"

#include <stddef.h>

#include "lf_bits.h"

// The PWM's falling-edge polarity bit
#define POLARITY (0x8000u)
// The smallest counter_top the PWM accepts
#define COUNTER_TOP_MIN (3)

// The longest entry holds one level for a whole bit, and its compare value is one more than the bit's ticks
_Static_assert(UINT8_MAX * LF_TICKS_PER_CYCLE_134 + 1 < POLARITY, "a bit doesn't fit counter_top");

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
    return frame != NULL && w->ticks_per_cycle != 0 && m->bit_cycles != 0 && m->frame_bits != 0 &&
           m->frame_bits <= LF_FRAME_MAX_BITS && terminator_ok(m);
}

static bool put(lf_wave_t *w, uint16_t channel_0, uint16_t counter_top) {
    if (w->n >= w->cap || counter_top < COUNTER_TOP_MIN) {
        return false;
    }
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

// Four bit periods in front of an FSK frame: the tone of a 1, an undamped period, and both again
static bool fsk_terminator(const lf_modulation_t *m, uint8_t div, lf_wave_t *w) {
    const uint16_t top = div * w->ticks_per_cycle;
    const uint8_t periods = (uint8_t)((m->bit_cycles + div / 2u) / div);
    const uint16_t tone_cycles = periods * div;
    if (periods == 0 || tone_cycles >= 2u * m->bit_cycles) {
        return false;
    }
    for (uint8_t i = 0; i < LF_TERMINATOR_BITS / 2; i++) {
        for (uint8_t period = 0; period < periods; period++) {
            if (!put(w, top / 2, top)) {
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

bool lf_mod_fsk(const lf_modulation_t *m, const uint8_t *frame, lf_wave_t *w) {
    if (!wave_start(m, frame, w) || m->sub_div_0 == 0 || m->sub_div_1 == 0) {
        return false;
    }
    const lf_fsk_edge_t edge = LF_MODF_FSK_EDGE(m->flags);
    if (edge > LF_FSK_FIXED) {
        return false;
    }
    const bool invert = m->flags & LF_MODF_INVERT;
    uint32_t cycles = 0;  // carrier cycles written since the frame started
    if ((m->flags & LF_MODF_TERMINATOR) && !fsk_terminator(m, invert ? m->sub_div_0 : m->sub_div_1, w)) {
        return false;
    }

    for (uint16_t i = 0; i < total_bits(m); i++) {
        const bool bit = lf_bit_get(frame, i % m->frame_bits) != invert;
        const uint8_t div = bit ? m->sub_div_1 : m->sub_div_0;
        const uint16_t top = div * w->ticks_per_cycle;
        const uint32_t boundary = (uint32_t)(i + 1) * m->bit_cycles;
        const uint8_t fixed_periods = (uint8_t)((m->bit_cycles + div / 2u) / div);

        for (uint8_t periods = 0;; periods++) {
            bool more;
            if (edge == LF_FSK_FIXED) {
                more = periods < fixed_periods;
            } else if (edge == LF_FSK_CEIL) {
                more = cycles < boundary;
            } else {
                more = 2 * cycles + div < 2 * boundary;
            }
            if (!more) {
                // A bit with no period of its own can't be read
                if (periods == 0) {
                    return false;
                }
                break;
            }
            if (!put(w, top / 2, top)) {
                return false;
            }
            cycles += div;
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
    const uint8_t entries_per_bit = w->allow_repeats ? 1 : periods;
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
    w->repeats = periods / entries_per_bit - 1;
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

uint8_t lf_wave_ticks_per_cycle(const lf_modulation_t *m) {
    if (m->flags & LF_MODF_CARRIER_134) {
        return LF_TICKS_PER_CYCLE_134;
    }
    return m->modulation == LF_MODULATION_PSK ? 8 : 1;
}
