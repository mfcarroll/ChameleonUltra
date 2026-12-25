#!/usr/bin/env python3
"""
Host tests for the decode functions of the older card types.

Each test plays frames to the type's reader and gives the same bits to lf_protocol_search(). Both must find the same
card, or none. IDTECK has no reader in the firmware, so its test has a simple one.
"""

import unittest

from lf_host import compile_and_run

COMMON = r"""
#include <assert.h>
#include <stdlib.h>
#include <string.h>

#include "lf_host_wave.h"
#include "protocols/protocols.h"

static uint32_t seed = 1;
static uint8_t random_byte(void) {
    seed = seed * 1103515245u + 12345u;
    return (uint8_t)(seed >> 16);
}

// What the type's own reader reports for a card that repeats this frame
static bool read_card(const protocol *p, const lf_modulation_t *mod, const uint8_t *frame, uint8_t *data) {
    static nrf_pwm_values_wave_form_t v[1024];
    lf_wave_t w = {.v = v, .cap = 1024, .ticks_per_cycle = lf_wave_ticks_per_cycle(mod, false), .psk_periods = 1};
    assert(lf_wave_render(mod, frame, &w));
    uint8_t *levels = lf_host_wave_levels(&w);
    void *codec = p->alloc();
    p->decoder.start(codec, 0);
    const bool found = play(p, codec, levels, lf_host_wave_ticks(&w));
    if (found) {
        memcpy(data, p->get_data(codec), p->data_size);
    }
    p->free(codec);
    free(levels);
    return found;
}

// What decode() finds in two frame lengths of the repeating card, from a random bit on. `inverted` swaps the levels.
static bool search_card(const protocol *p, const lf_modulation_t *mod, const uint8_t *frame, bool inverted, uint8_t *data) {
    const protocol thin = {.data_size = p->data_size, .mod = *mod, .decode = p->decode};
    uint8_t window[2 * LF_FRAME_MAX_BYTES] = {0};
    const uint8_t start = random_byte();
    for (uint16_t i = 0; i < 2 * mod->frame_bits; i++) {
        lf_bit_set(window, i, lf_bit_get(frame, (start + i) % mod->frame_bits) != inverted);
    }
    return lf_protocol_search(&thin, window, 2 * mod->frame_bits, data);
}

// `free_bits` has a 1 for each bit that the type can't check, or is NULL if it checks them all. A change of a free bit gives
// another valid card.
static void check(const protocol *p, const lf_modulation_t *mod, const uint8_t *card, const uint32_t *blocks,
                  const uint8_t *free_bits) {
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    for (uint8_t i = 0; i < mod->frame_bits / 32; i++) {
        lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
    }
    assert(p->decode(frame, data) && memcmp(data, card, p->data_size) == 0);
    for (uint8_t inverted = 0; inverted < 2; inverted++) {
        memset(data, 0xA5, sizeof(data));
        assert(search_card(p, mod, frame, inverted, data) && memcmp(data, card, p->data_size) == 0);
        assert(data[p->data_size] == 0xA5);
    }
    memset(data, 0xA5, sizeof(data));
    assert(read_card(p, mod, frame, data) && memcmp(data, card, p->data_size) == 0);
    // Neither accepts a card with one wrong bit in a checked field
    for (uint16_t bit = 0; bit < mod->frame_bits; bit++) {
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
        memset(data, 0xA5, sizeof(data));
        if (free_bits != NULL && lf_bit_get(free_bits, bit)) {
            assert(p->decode(frame, data) && memcmp(data, card, p->data_size) != 0);
        } else {
            assert(!p->decode(frame, data) && data[0] == 0xA5);
            assert(!search_card(p, mod, frame, false, data) && !read_card(p, mod, frame, data));
        }
        lf_bit_set(frame, bit, !lf_bit_get(frame, bit));
    }
}
"""

VIKING = (
    r"""
#include <stdbool.h>
#include "protocols/viking.h"

// The reader gets the time between falling edges
static bool play(const protocol *p, void *codec, const uint8_t *levels, uint32_t cycles) {
    uint32_t last = 0;
    for (uint32_t t = 1; t < 5 * cycles; t++) {
        if (!levels[t % cycles] && levels[(t - 1) % cycles]) {
            if (p->decoder.feed(codec, (uint16_t)(t - last))) {
                return true;
            }
            last = t;
        }
    }
    return false;
}
"""
    + COMMON
    + r"""
int main(void) {
    const lf_modulation_t mod = {
        .modulation = LF_MODULATION_ASK, .coding = LF_ASK_MANCHESTER, .bit_cycles = 32, .frame_bits = 64,
    };
    for (uint16_t round = 0; round < 500; round++) {
        uint8_t card[4];
        uint32_t blocks[8];
        for (uint8_t i = 0; i < sizeof(card); i++) {
            card[i] = random_byte();
        }
        assert(viking_t55xx_writer(card, blocks) == 3);
        check(&viking, &mod, card, blocks, NULL);
    }
    return 0;
}
"""
)

PAC = (
    r"""
#include <stdbool.h>
#include "protocols/pac.h"

// The reader gets one ADC sample per carrier cycle
static bool play(const protocol *p, void *codec, const uint8_t *levels, uint32_t cycles) {
    for (uint32_t t = 0; t < 4 * cycles; t++) {
        if (p->decoder.feed(codec, levels[t % cycles] ? 5000 : 1500)) {
            return true;
        }
    }
    return false;
}
"""
    + COMMON
    + r"""
int main(void) {
    const lf_modulation_t mod = {
        .modulation = LF_MODULATION_ASK, .coding = LF_ASK_NRZ, .bit_cycles = 32, .frame_bits = 128,
    };
    uint8_t card[8];
    uint32_t blocks[8];
    for (uint16_t round = 0; round < 50; round++) {
        for (uint8_t i = 0; i < sizeof(card); i++) {
            card[i] = random_byte() & 0x7F;
        }
        assert(pac_t55xx_writer(card, blocks) == 5);
        check(&pac, &mod, card, blocks, NULL);
    }

    // A '1' in place of the '0' in front of the card ID, with the right parity. A slot can't store it.
    uint8_t frame[LF_FRAME_MAX_BYTES] = {0};
    uint8_t data[LF_PROTOCOL_DATA_MAX];
    for (uint8_t i = 0; i < 4; i++) {
        lf_bits_set(frame, i * 32, 32, blocks[1 + i]);
    }
    assert(lf_bits_get(frame, 28, 10) == 0x01B);
    lf_bits_set(frame, 28, 10, 0x119);
    assert(read_card(&pac, &mod, frame, data) && memcmp(data, card, sizeof(card)) == 0);
    assert(!pac.decode(frame, data) && !search_card(&pac, &mod, frame, false, data));
    return 0;
}
"""
)

PYRAMID = (
    r"""
#include <stdbool.h>
#include "protocols/pyramid.h"

// The reader gets one ADC sample per carrier cycle
static bool play(const protocol *p, void *codec, const uint8_t *levels, uint32_t cycles) {
    for (uint32_t t = 0; t < 3 * cycles; t++) {
        if (p->decoder.feed(codec, levels[t % cycles] ? 3000 : 1000)) {
            return true;
        }
    }
    return false;
}
"""
    + COMMON
    + r"""
// CRC-8/Maxim
static uint8_t crc8(const uint8_t *data, uint8_t size) {
    uint8_t crc = 0;
    for (uint8_t i = 0; i < 8 * size; i++) {
        const uint8_t bit = (crc ^ (data[i / 8] >> (i % 8))) & 1;
        crc = (uint8_t)(crc >> 1 ^ (bit ? 0x8C : 0));
    }
    return crc;
}

int main(void) {
    const lf_modulation_t mod = {
        .modulation = LF_MODULATION_FSK, .bit_cycles = 50, .sub_div_0 = 8, .sub_div_1 = 10,
        .flags = LF_MODF_FSK_EDGE_SET(LF_FSK_CEIL), .frame_bits = 128,
    };
    for (uint8_t round = 0; round < 20; round++) {
        // The preamble, twelve bytes that each have odd parity, and a CRC that has it too
        uint8_t card[16] = {0x00, 0x01, 0x01};
        do {
            for (uint8_t i = 3; i < 15; i++) {
                card[i] = random_byte();
                card[i] ^= !(__builtin_popcount(card[i]) & 1);
            }
            card[15] = crc8(card + 2, 13);
        } while (!(__builtin_popcount(card[15]) & 1));
        uint32_t blocks[5];
        for (uint8_t i = 0; i < 4; i++) {
            blocks[1 + i] = lf_bits_get(card, i * 32, 32);
        }
        check(&pyramid, &mod, card, blocks, NULL);
    }
    return 0;
}
"""
)

INDALA = (
    r"""
#include <stdbool.h>
#include <string.h>
#include "protocols/indala.h"
#include "reader/lf/lf_indala_psk.h"

// The reader gets a whole capture, one ADC sample per carrier cycle. A PSK waveform has 8 ticks per cycle.
static bool play(const protocol *p, void *codec, const uint8_t *levels, uint32_t ticks) {
    static int16_t samples[INDALA_PSK_CAPTURE_SAMPLES];
    indala_psk_result_t result;
    for (uint32_t t = 0; t < INDALA_PSK_CAPTURE_SAMPLES; t++) {
        samples[t] = levels[(8 * t + 4) % ticks] ? 3000 : 1000;
    }
    if (!indala_psk_decode(samples, INDALA_PSK_CAPTURE_SAMPLES, &result)) {
        return false;
    }
    memcpy(p->get_data(codec), result.id, sizeof(result.id));
    return true;
}
"""
    + COMMON
    + r"""
int main(void) {
    const lf_modulation_t mod = {
        .modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 2, .frame_bits = 64,
    };
    // Bits 33 to 59, 62 and 63 hold the card's own data
    static const uint8_t free_bits[LF_FRAME_MAX_BYTES] = {0, 0, 0, 0, 0x7F, 0xFF, 0xFF, 0xF3};
    for (uint8_t round = 0; round < 50; round++) {
        // The first card is FC 123, card 1337
        uint8_t card[8] = {0xA0, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1};
        for (uint8_t i = 4; round > 0 && i < sizeof(card); i++) {
            card[i] = (random_byte() & free_bits[i]) | (i == 4 ? 0x80 : 0);
        }
        uint32_t blocks[3];
        assert(indala_t55xx_writer(card, blocks) == 3);
        check(&indala, &mod, card, blocks, free_bits);
    }
    return 0;
}
"""
)

IDTECK = (
    r"""
#include <stdbool.h>
#include <string.h>
#include "protocols/idteck.h"
#include "utils/lf_bits.h"

// Takes the subcarrier's level at the start of each bit, 256 ticks apart, and looks for the preamble
static bool play(const protocol *p, void *codec, const uint8_t *levels, uint32_t ticks) {
    for (uint16_t start = 0; start < 2 * IDTECK_BIT_COUNT; start++) {
        const bool inverted = start >= IDTECK_BIT_COUNT;
        uint8_t frame[IDTECK_DATA_SIZE] = {0};
        for (uint16_t i = 0; i < IDTECK_BIT_COUNT; i++) {
            lf_bit_set(frame, i, levels[(start + i) * 256 % ticks] != inverted);
        }
        if (memcmp(frame, "IDTK", 4) == 0) {
            memcpy(p->get_data(codec), frame, sizeof(frame));
            return true;
        }
    }
    return false;
}
"""
    + COMMON
    + r"""
int main(void) {
    const lf_modulation_t mod = {
        .modulation = LF_MODULATION_PSK, .coding = LF_PSK_1, .bit_cycles = 32, .sub_div_0 = 2, .frame_bits = 64,
    };
    // The checksum and the card number
    static const uint8_t free_bits[LF_FRAME_MAX_BYTES] = {0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF};
    for (uint16_t round = 0; round < 500; round++) {
        uint8_t card[8] = {'I', 'D', 'T', 'K'};
        for (uint8_t i = 5; i < sizeof(card); i++) {
            card[i] = random_byte();
        }
        // Every second card has the right checksum
        card[4] = round % 2 ? random_byte() : (uint8_t)(card[5] + card[6] + card[7]);
        uint32_t blocks[3];
        assert(idteck_t55xx_writer(card, blocks) == 3);
        check(&idteck, &mod, card, blocks, free_bits);
    }
    return 0;
}
"""
)

SOURCES = (
    "protocols/lf_protocol.c",
    "utils/lf_modulation.c",
    "utils/lf_wave.c",
    "utils/manchester.c",
    "../../hex_utils.c",
)
CFLAGS = ("-O2", "-Wno-unused-parameter", "-Wno-sign-compare")


class TestDecode(unittest.TestCase):
    def test_viking(self):
        compile_and_run(VIKING, sources=("protocols/viking.c", *SOURCES), cflags=CFLAGS)

    def test_pac(self):
        compile_and_run(PAC, sources=("protocols/pac.c", *SOURCES), cflags=CFLAGS)

    def test_pyramid(self):
        compile_and_run(
            PYRAMID,
            sources=(
                "protocols/pyramid.c",
                "utils/circular_buffer.c",
                "utils/fskdemod.c",
                *SOURCES,
            ),
            cflags=CFLAGS,
        )

    def test_indala(self):
        compile_and_run(
            INDALA,
            sources=(
                "protocols/indala.c",
                "../../reader/lf/lf_indala_psk.c",
                "utils/psk1.c",
                *SOURCES,
            ),
            cflags=CFLAGS,
        )

    def test_idteck(self):
        compile_and_run(
            IDTECK,
            sources=("protocols/idteck.c", "utils/psk1.c", *SOURCES),
            cflags=CFLAGS,
        )


if __name__ == "__main__":
    unittest.main()
