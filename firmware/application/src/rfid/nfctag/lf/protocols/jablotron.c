#include "jablotron.h"

#include <stdlib.h>
#include <string.h>

#include "hex_utils.h"
#include "nordic_common.h"
#include "protocols.h"
#include "t55xx.h"
#include "tag_base_type.h"
#include "utils/diphase.h"

/*
 * Jablotron LF tag protocol
 * Differential Biphase (inverted), RF/64, 64 bits total
 *
 * Frame layout (MSB first):
 *   Bits  0-15 : Preamble 0xFFFF (16 ones)
 *   Bits 16-55 : 40-bit data (5 bytes), bit 16 always 0
 *   Bits 56-63 : 8-bit checksum = (sum of 5 data bytes) ^ 0x3A
 *
 * Reference: Proxmark3 cmdlfjablotron.c
 */

#define JABLOTRON_RAW_SIZE (64)
#define JABLOTRON_DATA_SIZE (5)
#define JABLOTRON_T55XX_BLOCK_COUNT (3)

// Edge timing for RF/64, same thresholds as EM410x/64
#define JABLOTRON_READ_TIME1_BASE (0x40)
#define JABLOTRON_READ_TIME2_BASE (0x60)
#define JABLOTRON_READ_TIME3_BASE (0x80)
#define JABLOTRON_READ_JITTER_TIME_BASE (0x10)

#define NRF_LOG_MODULE_NAME jablotron_protocol
#include "nrf_log.h"
#include "nrf_log_ctrl.h"
#include "nrf_log_default_backends.h"
NRF_LOG_MODULE_REGISTER();

typedef struct {
    uint8_t data[JABLOTRON_DATA_SIZE];
    uint64_t raw;
    uint8_t raw_length;
    diphase *modem;
} jablotron_codec;

static uint64_t jablotron_raw_data(const uint8_t *uid) {
    uint64_t raw = (uint64_t)0xFFFF << 48;  // preamble

    // 40-bit data (5 bytes) at bits 47-8
    uint8_t chksum = 0;
    for (int i = 0; i < JABLOTRON_DATA_SIZE; i++) {
        raw |= ((uint64_t)uid[i]) << (40 - 8 * i);
        chksum += uid[i];
    }

    // 8-bit checksum at bits 7-0
    raw |= (uint64_t)((chksum ^ 0x3A) & 0xFF);

    return raw;
}

static bool jablotron_get_time(uint8_t interval, uint8_t base) {
    return interval >= (base - JABLOTRON_READ_JITTER_TIME_BASE) &&
           interval <= (base + JABLOTRON_READ_JITTER_TIME_BASE);
}

static uint8_t jablotron_period(uint8_t interval) {
    if (jablotron_get_time(interval, JABLOTRON_READ_TIME1_BASE)) {
        return 0;
    }
    if (jablotron_get_time(interval, JABLOTRON_READ_TIME2_BASE)) {
        return 1;
    }
    if (jablotron_get_time(interval, JABLOTRON_READ_TIME3_BASE)) {
        return 2;
    }
    return 3;
}

static jablotron_codec *jablotron_alloc(void) {
    jablotron_codec *codec = malloc(sizeof(jablotron_codec));
    codec->modem = malloc(sizeof(diphase));
    codec->modem->rp = jablotron_period;
    return codec;
}

static void jablotron_free(jablotron_codec *d) {
    if (d->modem) {
        free(d->modem);
        d->modem = NULL;
    }
    free(d);
}

static uint8_t *jablotron_get_data(jablotron_codec *d) {
    return d->data;
}

static void jablotron_decoder_start(jablotron_codec *d, uint8_t format) {
    memset(d->data, 0, JABLOTRON_DATA_SIZE);
    d->raw = 0;
    d->raw_length = 0;
    diphase_reset(d->modem);
}

static bool jablotron_decode_feed(jablotron_codec *d, bool bit) {
    d->raw <<= 1;
    d->raw_length++;
    if (bit) {
        d->raw |= 0x01;
    }
    if (d->raw_length < JABLOTRON_RAW_SIZE) {
        return false;
    }

    // Check preamble: upper 16 bits must be 0xFFFF
    if (((d->raw >> 48) & 0xFFFF) != 0xFFFF) {
        return false;
    }

    // Bit 47 (MSB of data) must be 0 for preamble detection
    if ((d->raw >> 47) & 0x01) {
        return false;
    }

    // Validate checksum: sum of 5 data bytes XOR 0x3A
    uint8_t chksum = 0;
    for (int i = 0; i < JABLOTRON_DATA_SIZE; i++) {
        chksum += (d->raw >> (40 - 8 * i)) & 0xFF;
    }
    chksum ^= 0x3A;

    if (chksum != (d->raw & 0xFF)) {
        return false;
    }

    // Extract 5-byte data
    for (int i = 0; i < JABLOTRON_DATA_SIZE; i++) {
        d->data[i] = (d->raw >> (40 - 8 * i)) & 0xFF;
    }

    return true;
}

static bool jablotron_decoder_feed(jablotron_codec *d, uint16_t interval) {
    bool bits[2] = {0};
    int8_t bitlen = 0;
    diphase_feed(d->modem, (uint8_t)interval, bits, &bitlen);
    if (bitlen == -1) {
        d->raw = 0;
        d->raw_length = 0;
        return false;
    }
    for (int i = 0; i < bitlen; i++) {
        if (jablotron_decode_feed(d, bits[i])) {
            return true;
        }
    }
    return false;
}

static bool jablotron_encode(const uint8_t *data, uint8_t *frame) {
    num_to_bytes(jablotron_raw_data(data), JABLOTRON_RAW_SIZE / 8, frame);
    return true;
}

// The top bit must be 0
static const uint8_t jablotron_factory_data[JABLOTRON_DATA_SIZE] = {0x01, 0xB6, 0x69, 0x00, 0x00};

const protocol jablotron = {
    .tag_type = TAG_TYPE_JABLOTRON,
    .data_size = JABLOTRON_DATA_SIZE,
    .alloc = (codec_alloc)jablotron_alloc,
    .free = (codec_free)jablotron_free,
    .get_data = (codec_get_data)jablotron_get_data,
    .mod =
        {
            .modulation = LF_MODULATION_ASK,
            .coding = LF_ASK_BIPHASE,
            // A slot plays 62 carrier cycles per bit. A real card has 64.
            .bit_cycles = 62,
            // A frame with an odd number of zeros ends at the level it started from, so the next one must start at
            // the other level
            .flags = LF_MODF_INVERT | LF_MODF_TWICE,
            .frame_bits = JABLOTRON_RAW_SIZE,
        },
    .encode = jablotron_encode,
    .factory_data = jablotron_factory_data,
    // `mod` has no T5577 bit rate
    .t55xx_block0 = T5577_JABLOTRON_CONFIG,
    .decoder =
        {
            .start = (decoder_start)jablotron_decoder_start,
            .feed = (decoder_feed)jablotron_decoder_feed,
        },
};

uint8_t jablotron_t55xx_writer(uint8_t *uid, uint32_t *blks) {
    uint64_t raw = jablotron_raw_data(uid);
    blks[0] = T5577_JABLOTRON_CONFIG;
    blks[1] = raw >> 32;
    blks[2] = raw & 0xFFFFFFFF;
    return JABLOTRON_T55XX_BLOCK_COUNT;
}
