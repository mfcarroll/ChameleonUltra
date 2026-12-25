#include "hidprox.h"

#include <stdlib.h>
#include <string.h>

#include "hex_utils.h"
#include "nordic_common.h"
#include "parity.h"
#include "protocols.h"
#include "t55xx.h"
#include "tag_base_type.h"
#include "utils/lf_bits.h"
#include "wiegand.h"

#define HIDPROX_SOF (0x1d)
#define HIDPROX_T55XX_BLOCK_COUNT (4)
#define HIDPROX_RAW_SIZE (96)
#define HIDPROX_RAW_BITS (44)

void decoder_reset(hidprox_codec *d) {
    d->sof = 0;
    d->state = STATE_SOF;
    d->raw = 0;
    d->raw_length = 0;
    d->bit = false;
}

void hidprox_decoder_start(hidprox_codec *d, uint8_t format_hint) {
    memset(d->data, 0, HIDPROX_DATA_SIZE);
    decoder_reset(d);
    d->format_hint = format_hint;
}

hidprox_codec *hidprox_codec_alloc(void) {
    hidprox_codec *d = malloc(sizeof(hidprox_codec));
    d->card = NULL;
    d->modem = fsk_alloc(FSK_BITRATE_HID);
    if (d->modem) {
        // Subtract a running DC baseline before the Goertzel. The raw ADC DC
        // offset biases the fc/8 bin and, on weakly-coupled cards, pins every
        // bit to 0 so nothing decodes. This extends the usable coupling range.
        d->modem->dc_block = true;
    }
    return d;
}

void hidprox_codec_free(hidprox_codec *d) {
    if (d->modem) {
        fsk_free(d->modem);
        d->modem = NULL;
    }
    if (d->card) {
        free(d->card);
        d->card = NULL;
    }
    free(d);
}

// ref: https://github.com/RfidResearchGroup/proxmark3/blob/810eaeac250f35eca8819aa9c23cb57c5276b3e6/client/src/wiegand_formatutils.c#L131
static uint8_t hidprox_codec_get_length(hidprox_codec *d) {
    //! TODO direct XOR check
    if (!(d->raw >> 37) && 0x01) {
        return 37;
    }
    uint16_t bits = (d->raw >> 26) & 0x7ff;
    uint8_t length = 25;
    while (bits) {
        bits >>= 1;
        length++;
    }
    return length;
}

uint8_t *hidprox_get_data(hidprox_codec *d) {
    if (d->card == NULL) {
        return d->data;
    }
    // total 13 bytes
    d->data[0] = d->card->format;
    num_to_bytes(d->card->facility_code, 4, d->data + 1);  // 4 bytes
    num_to_bytes(d->card->card_number, 5, d->data + 5);    // 5 bytes
    num_to_bytes(d->card->issue_level, 1, d->data + 10);   // 1 bytes
    num_to_bytes(d->card->oem, 2, d->data + 11);           // 2 bytes
    return d->data;
};

bool hidprox_decode_feed(hidprox_codec *d, bool bit) {
    if (d->state == STATE_SOF) {
        d->sof <<= 1;
        if (bit) {
            SET_BIT(d->sof, 0);
        }
        if (d->sof == HIDPROX_SOF) {  // found start of frame
            d->state = STATE_DATA_LO;
        }
        return false;
    }

    if (d->state == STATE_DATA_LO) {
        d->bit = bit;
        d->state = STATE_DATA_HI;
        return false;
    }

    if (d->state == STATE_DATA_HI) {
        if (bit == d->bit) {  // invalid manchester bit
            decoder_reset(d);
            return false;
        }

        d->raw <<= 1;
        d->raw_length++;
        if (d->bit && !bit) {
            SET_BIT(d->raw, 0);
        }

        if (d->raw_length < 44) {
            d->state = STATE_DATA_LO;
            return false;
        }

        d->state = STATE_DONE;

        uint8_t length = hidprox_codec_get_length(d);
        wiegand_card_t *card = unpack(d->format_hint, length, 0, d->raw);
        if (card == NULL) {
            decoder_reset(d);
            return false;
        }
        d->card = card;
        return true;
    }

    return false;
}

bool hidprox_decoder_feed(hidprox_codec *d, uint16_t val) {
    bool bit = false;
    if (!fsk_feed(d->modem, val, &bit)) {
        return false;
    }
    return hidprox_decode_feed(d, bit);
}

void hidprox_raw_data(wiegand_card_t *card, uint32_t *hi, uint32_t *mid, uint32_t *bot) {
    *hi = 0;
    *mid = 0;
    *bot = 0;
    uint64_t data = pack(card);
    if (data == 0) {
        return;
    }
    *hi = HIDPROX_SOF;
    for (uint8_t i = 0; i < 44; i++) {
        uint32_t *blk;
        if (i < 12) {
            blk = hi;
        } else if (i < 28) {
            blk = mid;
        } else {
            blk = bot;
        }
        *blk <<= 2;
        if ((data >> (43 - i)) & 0x01) {
            *blk |= 0x02;
        } else {
            *blk |= 0x01;
        }
    }
}

static bool hidprox_encode(const uint8_t *data, uint8_t *frame) {
    wiegand_card_t card = {
        .format = data[0],
        .facility_code = lf_bits_get(data, 8, 32),
        .card_number = ((uint64_t)data[5] << 32) | lf_bits_get(data, 48, 32),
        .issue_level = data[10],
        .oem = lf_bits_get(data, 88, 16),
    };
    // A card that no format can pack isn't refused, so that a slot can still hold it. Its frame is all zeros.
    uint32_t blks[HIDPROX_T55XX_BLOCK_COUNT - 1];
    hidprox_raw_data(&card, &blks[0], &blks[1], &blks[2]);
    for (uint8_t i = 0; i < HIDPROX_T55XX_BLOCK_COUNT - 1; i++) {
        lf_bits_set(frame, i * 32, 32, blks[i]);
    }
    return true;
}

static bool hidprox_decode(const uint8_t *frame, uint8_t *data) {
    if (frame[0] != HIDPROX_SOF) {
        return false;
    }
    hidprox_codec d = {0};
    for (uint8_t i = 0; i < HIDPROX_RAW_BITS; i++) {
        const bool bit = lf_bit_get(frame, 8 + i * 2);
        if (lf_bit_get(frame, 9 + i * 2) == bit) {
            return false;
        }
        d.raw = d.raw << 1 | bit;
    }
    // pack() returns 0 for an invalid card, so slot data can't hold a card of zeros
    if (d.raw == 0) {
        return false;
    }
    // Some formats don't check every bit, and their fields can't hold the bits that they skip. Take the first format
    // that gives the same card back. If none does, a slot can't play this card, and it is refused.
    const uint8_t length = hidprox_codec_get_length(&d);
    for (uint8_t format = H10301; format <= ACTPHID; format++) {
        d.card = unpack(format, length, 0, d.raw);
        if (d.card == NULL) {
            continue;
        }
        const bool same = pack(d.card) == d.raw;
        if (same) {
            memcpy(data, hidprox_get_data(&d), HIDPROX_DATA_SIZE);
        }
        free(d.card);
        if (same) {
            return true;
        }
    }
    return false;
}

// Format H10301, facility code 100, card number 20805
static const uint8_t hidprox_factory_data[HIDPROX_DATA_SIZE] = {
    0x01, 0x00, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x51, 0x45, 0x00, 0x00, 0x00,
};

const protocol hidprox = {
    .tag_type = TAG_TYPE_HID_PROX,
    .data_size = HIDPROX_DATA_SIZE,
    .alloc = (codec_alloc)hidprox_codec_alloc,
    .free = (codec_free)hidprox_codec_free,
    .get_data = (codec_get_data)hidprox_get_data,
    .mod =
    {
        .modulation = LF_MODULATION_FSK,
        .bit_cycles = 50,
        .sub_div_0 = 8,
        .sub_div_1 = 10,
        .flags = LF_MODF_FSK_EDGE_SET(LF_FSK_NEAREST),
        .frame_bits = HIDPROX_RAW_SIZE,
    },
    .encode = hidprox_encode,
    .decode = hidprox_decode,
    .factory_data = hidprox_factory_data,
    .emu_flags = LF_EMU_DRIVE | LF_EMU_LATE,  // a Lite only has the late start
    .decoder =
    {
        .start = (decoder_start)hidprox_decoder_start,
        .feed = (decoder_feed)hidprox_decoder_feed,
    },
};

uint8_t hidprox_t55xx_writer(wiegand_card_t *card, uint32_t *blks) {
    blks[0] = T5577_HIDPROX_CONFIG;
    hidprox_raw_data(card, &blks[1], &blks[2], &blks[3]);
    return HIDPROX_T55XX_BLOCK_COUNT;
}
