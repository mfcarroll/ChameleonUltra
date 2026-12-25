#include <string.h>

#include "protocols.h"
#include "t55xx.h"
#include "utils/lf_bits.h"
#include "utils/lf_modulation.h"
#include "utils/lf_wave.h"

#define T5577_BLOCK_BITS (32)
#define T5577_MAXBLOCK_MASK (0x07)
#define T5577_MODULATION_MASK (0x0001F000)
#define T5577_BITRATE_MASK (0x001C0000)
#define T5577_BITRATE_SHIFT (18)
#define T5577_PSKCF_MASK (0x00000C00)

// Carrier cycles per bit for each bit rate value in block 0
static const uint8_t t5577_bit_cycles[] = {8, 16, 32, 40, 50, 64, 100, 128};

static const struct {
    uint32_t bits;
    uint8_t div_0;
    uint8_t div_1;
} t5577_fsk[] = {
    {T5577_MODULATION_FSK1, 5, 8},
    {T5577_MODULATION_FSK1a, 8, 5},
    {T5577_MODULATION_FSK2, 10, 8},
    {T5577_MODULATION_FSK2a, 8, 10},
};

static const struct {
    uint32_t bits;
    uint8_t coding;
    uint8_t flags;
} t5577_ask[] = {
    {T5577_MODULATION_DIRECT, LF_ASK_NRZ, 0},
    {T5577_MODULATION_MANCHESTER, LF_ASK_MANCHESTER, 0},
    {T5577_MODULATION_BIPHASE, LF_ASK_BIPHASE, 0},
    {T5577_MODULATION_DIPHASE, LF_ASK_BIPHASE, LF_MODF_INVERT},
};

#define COUNT(array) (sizeof(array) / sizeof((array)[0]))

static bool modulation_bits(const lf_modulation_t *m, uint32_t *bits) {
    const bool invert = m->flags & LF_MODF_INVERT;
    switch (m->modulation) {
        case LF_MODULATION_ASK:
            for (size_t i = 0; i < COUNT(t5577_ask); i++) {
                if (m->coding == t5577_ask[i].coding && invert == (bool)(t5577_ask[i].flags & LF_MODF_INVERT)) {
                    *bits = t5577_ask[i].bits;
                    return true;
                }
            }
            return false;
        case LF_MODULATION_FSK:
            for (size_t i = 0; i < COUNT(t5577_fsk); i++) {
                if (t5577_fsk[i].div_0 == (invert ? m->sub_div_1 : m->sub_div_0) &&
                        t5577_fsk[i].div_1 == (invert ? m->sub_div_0 : m->sub_div_1)) {
                    *bits = t5577_fsk[i].bits;
                    return true;
                }
            }
            return false;
        case LF_MODULATION_PSK:
            if (m->coding < LF_PSK_1 || m->coding > LF_PSK_3) {
                return false;
            }
            *bits = (uint32_t)m->coding * T5577_MODULATION_PSK1;
            if (m->sub_div_0 == 2) {
                *bits |= T5577_PSKCF_RF_2;
            } else if (m->sub_div_0 == 4) {
                *bits |= T5577_PSKCF_RF_4;
            } else if (m->sub_div_0 == 8) {
                *bits |= T5577_PSKCF_RF_8;
            } else {
                return false;
            }
            return true;
        default:
            return false;
    }
}

uint32_t lf_modulation_to_t55xx(const lf_modulation_t *m) {
    uint32_t block0;
    if (m->frame_bits == 0 || m->frame_bits > LF_FRAME_MAX_BITS || m->frame_bits % T5577_BLOCK_BITS ||
            !modulation_bits(m, &block0)) {
        return 0;
    }
    if (m->flags & LF_MODF_TERMINATOR) {
        block0 |= T5577_ST_TERMINATOR;
    }
    block0 |= (uint32_t)(m->frame_bits / T5577_BLOCK_BITS) << T5577_MAXBLOCK_SHIFT;
    for (size_t i = 0; i < COUNT(t5577_bit_cycles); i++) {
        if (t5577_bit_cycles[i] == m->bit_cycles) {
            return block0 | (uint32_t)i << T5577_BITRATE_SHIFT;
        }
    }
    return 0;
}

bool lf_modulation_from_t55xx(uint32_t block0, lf_modulation_t *m) {
    const uint32_t bits = block0 & T5577_MODULATION_MASK;
    lf_modulation_t mod = {
        .bit_cycles = t5577_bit_cycles[(block0 & T5577_BITRATE_MASK) >> T5577_BITRATE_SHIFT],
        .frame_bits = ((block0 >> T5577_MAXBLOCK_SHIFT) & T5577_MAXBLOCK_MASK) * T5577_BLOCK_BITS,
    };
    // Extended mode gives the bit rate another meaning
    if (mod.frame_bits == 0 || (block0 & T5577_X_MODE)) {
        return false;
    }
    if (block0 & T5577_ST_TERMINATOR) {
        mod.flags |= LF_MODF_TERMINATOR;
    }

    for (size_t i = 0; i < COUNT(t5577_ask); i++) {
        if (bits == t5577_ask[i].bits) {
            mod.modulation = LF_MODULATION_ASK;
            mod.coding = t5577_ask[i].coding;
            mod.flags |= t5577_ask[i].flags;
        }
    }
    for (size_t i = 0; i < COUNT(t5577_fsk); i++) {
        if (bits == t5577_fsk[i].bits) {
            mod.modulation = LF_MODULATION_FSK;
            mod.sub_div_0 = t5577_fsk[i].div_0;
            mod.sub_div_1 = t5577_fsk[i].div_1;
        }
    }
    if (bits == T5577_MODULATION_PSK1 || bits == T5577_MODULATION_PSK2 || bits == T5577_MODULATION_PSK3) {
        const uint32_t subcarrier = block0 & T5577_PSKCF_MASK;
        if (subcarrier == T5577_PSKCF_MASK) {
            return false;
        }
        mod.modulation = LF_MODULATION_PSK;
        mod.coding = bits / T5577_MODULATION_PSK1;
        mod.sub_div_0 = subcarrier == T5577_PSKCF_RF_2 ? 2 : subcarrier == T5577_PSKCF_RF_4 ? 4 : 8;
    }
    if (mod.modulation == 0) {
        return false;
    }
    // The data can be anything, so the level or the phase can end a frame on the wrong side
    if ((mod.modulation == LF_MODULATION_ASK && mod.coding == LF_ASK_BIPHASE) ||
            (mod.modulation == LF_MODULATION_PSK && mod.coding != LF_PSK_1)) {
        mod.flags |= LF_MODF_TWICE;
    }
    *m = mod;
    return true;
}

static bool describe_and_encode(const protocol *p, const uint8_t *data, lf_modulation_t *mod, uint8_t *frame) {
    *mod = p->mod;
    memset(frame, 0, LF_FRAME_MAX_BYTES);
    return p->encode != NULL && (p->describe == NULL || p->describe(data, mod)) && p->encode(data, frame);
}

// What lf_protocol_load() loaded last, for lf_protocol_render(). frame_bits is 0 before the first load.
static struct {
    lf_modulation_t mod;
    uint8_t frame[LF_FRAME_MAX_BYTES];
} m_loaded;

// Without a buffer in `v`, the modulators only check the description and count the entries
static bool render(const lf_modulation_t *mod, const uint8_t *frame, nrf_pwm_values_wave_form_t *v, lf_wave_t *w) {
    *w = (lf_wave_t) {
        .v = v,
        .cap = LF_WAVE_MAX_ENTRIES,
        .ticks_per_cycle = lf_wave_ticks_per_cycle(mod, false),
    };
    return lf_wave_render(mod, frame, w);
}

bool lf_protocol_valid(const protocol *p, const uint8_t *data) {
    lf_modulation_t mod;
    uint8_t frame[LF_FRAME_MAX_BYTES];
    lf_wave_t w;
    return describe_and_encode(p, data, &mod, frame) && render(&mod, frame, NULL, &w);
}

const nrf_pwm_sequence_t *lf_protocol_load(const protocol *p, const uint8_t *data, uint8_t *ticks_per_cycle) {
    lf_modulation_t mod;
    uint8_t frame[LF_FRAME_MAX_BYTES];
    lf_wave_t w;
    if (!describe_and_encode(p, data, &mod, frame) || !render(&mod, frame, NULL, &w)) {
        return NULL;
    }
    render(&mod, frame, lf_wave_buffer(), &w);
    m_loaded.mod = mod;
    memcpy(m_loaded.frame, frame, sizeof(m_loaded.frame));
    *ticks_per_cycle = w.ticks_per_cycle;
    return lf_wave_sequence(w.n, w.repeats);
}

const nrf_pwm_sequence_t *lf_protocol_render(int32_t trim_ppm10, uint8_t *ticks_per_cycle) {
    const lf_modulation_t *mod = &m_loaded.mod;
    lf_wave_t w = {
        .cap = LF_WAVE_MAX_ENTRIES,
        .ticks_per_cycle = lf_wave_ticks_per_cycle(mod, true),
        .psk_periods = lf_wave_psk_periods(mod, LF_WAVE_MAX_ENTRIES),
    };
    if (!lf_wave_render(mod, m_loaded.frame, &w)) {
        return NULL;
    }
    w.trim_ticks = lf_wave_trim_ticks(mod, &w, trim_ppm10);
    w.nominal_ticks = w.ticks;
    w.v = lf_wave_buffer();
    if (!lf_wave_render(mod, m_loaded.frame, &w)) {
        return NULL;
    }
    *ticks_per_cycle = w.ticks_per_cycle;
    return lf_wave_sequence(w.n, w.repeats);
}

const lf_modulation_t *lf_protocol_loaded(void) {
    return &m_loaded.mod;
}

uint8_t lf_protocol_t55xx_blocks(const protocol *p, const uint8_t *data, uint32_t *blks) {
    lf_modulation_t mod;
    uint8_t frame[LF_FRAME_MAX_BYTES];
    if (!describe_and_encode(p, data, &mod, frame) || mod.frame_bits == 0 || mod.frame_bits > LF_FRAME_MAX_BITS ||
            mod.frame_bits % T5577_BLOCK_BITS) {
        return 0;
    }
    blks[0] = p->t55xx_block0 ? p->t55xx_block0 : lf_modulation_to_t55xx(&mod);
    if (blks[0] == 0) {
        return 0;
    }
    const uint8_t data_blocks = (uint8_t)(mod.frame_bits / T5577_BLOCK_BITS);
    for (uint8_t i = 0; i < data_blocks; i++) {
        blks[1 + i] = lf_bits_get(frame, i * T5577_BLOCK_BITS, T5577_BLOCK_BITS);
    }
    return data_blocks + 1;
}

bool lf_protocol_search(const protocol *p, const uint8_t *bits, uint16_t nbits, uint8_t *data) {
    const uint16_t frame_bits = p->mod.frame_bits;
    if (p->decode == NULL || frame_bits == 0 || frame_bits > LF_FRAME_MAX_BITS) {
        return false;
    }
    // Swapped levels don't change a biphase bit, so inverted bits would only find wrong cards
    const bool try_inverted = p->mod.modulation != LF_MODULATION_ASK || p->mod.coding != LF_ASK_BIPHASE;
    for (uint16_t start = 0; start + frame_bits <= nbits; start++) {
        uint8_t frame[2][LF_FRAME_MAX_BYTES] = {0};
        for (uint16_t i = 0; i < frame_bits; i++) {
            const bool bit = lf_bit_get(bits, start + i);
            lf_bit_set(frame[0], i, bit);
            lf_bit_set(frame[1], i, !bit);
        }
        if (p->decode(frame[0], data) || (try_inverted && p->decode(frame[1], data))) {
            return true;
        }
    }
    return false;
}
