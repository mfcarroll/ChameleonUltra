#include "indala.h"

#include <stdlib.h>
#include <string.h>

#include "nordic_common.h"
#include "protocols.h"
#include "t55xx.h"
#include "tag_base_type.h"
#include "utils/lf_bits.h"

#define NRF_LOG_MODULE_NAME indala
#include "nrf_log.h"
#include "nrf_log_ctrl.h"
#include "nrf_log_default_backends.h"
NRF_LOG_MODULE_REGISTER();

#define INDALA_RAW_SIZE (64)  // 64-bit frame
#define INDALA_DATA_SIZE (8)  // 8 bytes stored

#define INDALA_T55XX_BLOCK_COUNT (3) // config + 2 data blocks


typedef struct {
    uint8_t data[INDALA_DATA_SIZE];
} indala_codec;

static indala_codec *indala_alloc(void) {
    indala_codec *d = malloc(sizeof(indala_codec));
    memset(d->data, 0, INDALA_DATA_SIZE);
    return d;
}

static void indala_free(indala_codec *d) {
    free(d);
}

static uint8_t *indala_get_data(indala_codec *d) {
    return d->data;
}

// The same checks as indala_psk_decode(): the preamble (1010, 28 zeros, 1), and bits 60 and 61 clear
static bool indala_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 32) != 0xA0000000 || !lf_bit_get(frame, 32) || lf_bits_get(frame, 60, 2) != 0) {
        return false;
    }
    memcpy(data, frame, INDALA_DATA_SIZE);
    return true;
}

// Reading is done by indala_read() (reader/lf/lf_indala_data.c), not through this decoder.
static void indala_decoder_start(indala_codec *d, uint8_t format) {
    (void)d;
    (void)format;
}

static bool indala_decoder_feed(indala_codec *d, uint16_t val) {
    (void)d;
    (void)val;
    return false;
}

// data is the 8-byte frame, MSB first on air
static bool indala_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, INDALA_DATA_SIZE);
    return true;
}

// 26-bit format, FC 123, card 1337
static const uint8_t indala_factory_data[INDALA_DATA_SIZE] = {0xA0, 0x00, 0x00, 0x00, 0x8F, 0x49, 0xD2, 0xA1};

const protocol indala = {
    .tag_type = TAG_TYPE_INDALA,
    .data_size = INDALA_DATA_SIZE,
    .alloc = (codec_alloc)indala_alloc,
    .free = (codec_free)indala_free,
    .get_data = (codec_get_data)indala_get_data,
    .mod =
        {
            .modulation = LF_MODULATION_PSK,
            .coding = LF_PSK_1,
            .bit_cycles = 32,
            .sub_div_0 = 2,
            .frame_bits = INDALA_RAW_SIZE,
        },
    .encode = indala_encode,
    .factory_data = indala_factory_data,
    .decoder =
        {
            .start = (decoder_start)indala_decoder_start,
            .feed = (decoder_feed)indala_decoder_feed,
        },
    .decode = indala_decode,
};

// Encode Indala 64-bit data to T55xx blocks
uint8_t indala_t55xx_writer(uint8_t *uid, uint32_t *blks) {
    blks[0] = T5577_INDALA_64_CONFIG;
    blks[1] = (uid[0] << 24) | (uid[1] << 16) | (uid[2] << 8) | uid[3];
    blks[2] = (uid[4] << 24) | (uid[5] << 16) | (uid[6] << 8) | uid[7];
    return INDALA_T55XX_BLOCK_COUNT;
}
