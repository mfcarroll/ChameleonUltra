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
#define T5577_X_BITRATE_MASK (0x00FC0000)
#define T5577_MASTER_KEY_SHIFT (28)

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
    // PAC's description has no LF_MODF_INVERT, although a T5577 damps the antenna for a 1. Only the first line is for
    // reading block 0.
    {T5577_MODULATION_DIRECT, LF_ASK_NRZ, LF_MODF_INVERT},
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
    const uint8_t master_key = block0 >> T5577_MASTER_KEY_SHIFT;
    const bool extended = (block0 & T5577_X_MODE) && (master_key == 6 || master_key == 9);
    const uint8_t max_block = (block0 >> T5577_MAXBLOCK_SHIFT) & T5577_MAXBLOCK_MASK;
    lf_modulation_t mod = {
        .bit_cycles = t5577_bit_cycles[(block0 & T5577_BITRATE_MASK) >> T5577_BITRATE_SHIFT],
        .frame_bits = (max_block ? max_block : 1) * T5577_BLOCK_BITS,
    };
    if (extended) {
        mod.bit_cycles = 2 * ((block0 & T5577_X_BITRATE_MASK) >> T5577_BITRATE_SHIFT) + 2;
        if (block0 & T5577_X_SEQUENCE_START_MARKER) {
            mod.frame_bits = 2 * (mod.frame_bits + 2);
            if (mod.frame_bits > LF_FRAME_MAX_BITS) {
                return false;
            }
        }
    } else if (block0 & T5577_ST_TERMINATOR) {
        mod.flags |= LF_MODF_TERMINATOR;
    }

    for (size_t i = 0; i < COUNT(t5577_ask) && mod.modulation == 0; i++) {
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
    if (extended && (block0 & T5577_X_INVERSE_DATA)) {
        if (mod.modulation == LF_MODULATION_ASK && mod.coding == LF_ASK_BIPHASE) {
            mod.flags ^= LF_MODF_INVERT;
        } else if (mod.modulation == LF_MODULATION_FSK) {
            const uint8_t div = mod.sub_div_0;
            mod.sub_div_0 = mod.sub_div_1;
            mod.sub_div_1 = div;
        } else if (mod.modulation != LF_MODULATION_PSK || mod.coding != LF_PSK_1) {
            return false;
        }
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

// Copies frame_bits bits from position start on. frame[1] gets them inverted. The rest of each last byte is 0.
static void copy_frame(const uint8_t *bits, uint16_t start, uint16_t frame_bits, uint8_t frame[2][LF_FRAME_MAX_BYTES]) {
    const uint8_t shift = start % 8;
    const uint16_t last_in = (uint16_t)((start + frame_bits - 1) / 8);
    const uint8_t last_out = (uint8_t)((frame_bits - 1) / 8);
    for (uint8_t i = 0; i <= last_out; i++) {
        const uint16_t in = start / 8 + i;
        // The byte after the window's last bit isn't the caller's
        const uint8_t next = in < last_in ? bits[in + 1] : 0;
        frame[0][i] = (uint8_t)(bits[in] << shift | next >> (8 - shift));
        frame[1][i] = (uint8_t)~frame[0][i];
    }
    const uint8_t mask = (uint8_t)(0xFF00u >> ((frame_bits - 1) % 8 + 1));
    frame[0][last_out] &= mask;
    frame[1][last_out] &= mask;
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
        copy_frame(bits, start, frame_bits, frame);
        if (p->decode(frame[0], data) || (try_inverted && p->decode(frame[1], data))) {
            return true;
        }
    }
    return false;
}

// Whether two descriptions send a frame the same way, apart from its length, the terminator and the carrier. If they do so
// only when one of the two frames has its bits inverted, `inverted` is true.
static bool same_air(const lf_modulation_t *a, const lf_modulation_t *b, bool *inverted) {
    if (a->modulation != b->modulation || a->coding != b->coding || a->bit_cycles != b->bit_cycles) {
        return false;
    }
    *inverted = (a->flags ^ b->flags) & LF_MODF_INVERT;
    if (a->modulation == LF_MODULATION_PSK) {
        *inverted = false;  // the flag only picks the phase that the frame starts with
        return a->sub_div_0 == b->sub_div_0;
    }
    if (a->sub_div_0 == b->sub_div_0 && a->sub_div_1 == b->sub_div_1) {
        return true;
    }
    *inverted = !*inverted;
    return a->sub_div_0 == b->sub_div_1 && a->sub_div_1 == b->sub_div_0;
}

// How playing a card as type p differs from the raw record that it was found in. `inverted` says whether the card's bits
// are the record's bits inverted.
static uint8_t signal_differences(const protocol *p, const lf_modulation_t *mod, bool inverted) {
    const uint8_t ignored = LF_MODF_INVERT | LF_MODF_TWICE | LF_MODF_FSK_EDGE_SET(0x03);
    uint8_t differences = (p->mod.flags ^ mod->flags) & ~ignored;
    // Inverted bits can make up for LF_MODF_INVERT, so comparing that flag isn't enough
    bool same_if_inverted;
    if (same_air(&p->mod, mod, &same_if_inverted) && same_if_inverted != inverted) {
        differences |= LF_MODF_INVERT;
    }
    return differences;
}

bool lf_protocol_identify(const protocol *p, const lf_modulation_t *mod, const uint8_t *frame, uint8_t *data,
                          uint8_t *differences) {
    const uint16_t loop_bits = mod->frame_bits;
    const uint16_t type_bits = p->mod.frame_bits;
    lf_modulation_t clone;
    bool inverted;
    if (p->decode == NULL || loop_bits == 0 || loop_bits > LF_FRAME_MAX_BITS || type_bits > LF_FRAME_MAX_BITS) {
        return false;
    }
    // A record for a 134.2 kHz reader plays faster than a 125 kHz type. The reverse is fine: a record from the T5577 clone
    // of a 134.2 kHz type never has the flag.
    if ((mod->flags & LF_MODF_CARRIER_134) && !(p->mod.flags & LF_MODF_CARRIER_134)) {
        return false;
    }
    // Some types play at a slightly different rate or level than their T5577 clone, and a raw record usually comes from a
    // T5577. So the clone's description goes first.
    const uint32_t block0 = p->t55xx_block0 ? p->t55xx_block0 : lf_modulation_to_t55xx(&p->mod);
    if (!(block0 != 0 && lf_modulation_from_t55xx(block0, &clone) && same_air(&clone, mod, &inverted)) &&
            !same_air(&p->mod, mod, &inverted)) {
        return false;
    }
    // Inverted bits send the same PSK1 signal
    const uint8_t polarities = mod->modulation == LF_MODULATION_PSK && mod->coding == LF_PSK_1 ? 2 : 1;
    // A terminator splits the loop, so a card can only start right after it
    const uint16_t starts = (mod->flags & LF_MODF_TERMINATOR) ? 1 : loop_bits;

    for (uint16_t start = 0; start < starts; start++) {
        for (uint8_t polarity = 0; polarity < polarities; polarity++) {
            const bool flip = inverted != (bool)polarity;
            uint8_t window[LF_FRAME_MAX_BYTES] = {0};
            for (uint16_t i = 0; i < type_bits; i++) {
                lf_bit_set(window, i, lf_bit_get(frame, (start + i) % loop_bits) != flip);
            }
            uint8_t card[LF_PROTOCOL_DATA_MAX] = {0};
            lf_modulation_t card_mod;
            uint8_t card_frame[LF_FRAME_MAX_BYTES];
            if (!p->decode(window, card) || !describe_and_encode(p, card, &card_mod, card_frame)) {
                continue;
            }
            // Two loops that agree for the sum of their lengths are the same
            uint16_t i = 0;
            while (i < loop_bits + card_mod.frame_bits &&
                    lf_bit_get(card_frame, i % card_mod.frame_bits) ==
                    (lf_bit_get(frame, (start + i) % loop_bits) != flip)) {
                i++;
            }
            if (i == loop_bits + card_mod.frame_bits) {
                memcpy(data, card, p->data_size);
                *differences = signal_differences(p, mod, inverted);
                return true;
            }
        }
    }
    return false;
}
