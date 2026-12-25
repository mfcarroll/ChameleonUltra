#include "idteck.h"

#include <stdlib.h>
#include <string.h>

#include "nordic_common.h"
#include "protocols.h"
#include "t55xx.h"
#include "tag_base_type.h"
#include "utils/lf_bits.h"

// IDTECK: 64-bit PSK1 frame at RF/32. The 32-bit fixed preamble 0x4944544B
// ("IDTK") occupies the first four bytes of the frame; the remaining four
// bytes are the card payload. The payload is scrambled: it holds a checksum
// and the card number, but not in the clear.

#define IDTECK_T55XX_BLOCK_COUNT  (3)   // config word + 2 data blocks


static idteck_codec *idteck_alloc(void) {
    idteck_codec *d = malloc(sizeof(idteck_codec));
    memset(d->data, 0, IDTECK_DATA_SIZE);
    return d;
}

static void idteck_free(idteck_codec *d) {
    free(d);
}

static uint8_t *idteck_get_data(idteck_codec *d) {
    return d->data;
}

// Checks the preamble only. Both IDTECK cards in Proxmark3's traces fail the byte sum that the CLI and Proxmark3 compute.
// A comment in Proxmark3's cmdlfidteck.c applies the sum to a descrambled payload. The descrambling isn't published.
static bool idteck_decode(const uint8_t *frame, uint8_t *data) {
    if (lf_bits_get(frame, 0, 32) != IDTECK_PREAMBLE) {
        return false;
    }
    memcpy(data, frame, IDTECK_DATA_SIZE);
    return true;
}

// PSK demodulation is not implemented. The tag-emulation ADC path runs at
// 125kHz and is envelope-filtered, so recovering subcarrier phase for read
// would require a dedicated decoder (edge-timing based). These stubs keep the
// protocol struct complete; a future change can fill them in without touching
// the struct layout.
static void idteck_decoder_start(idteck_codec *d, uint8_t format) {
    (void)d;
    (void)format;
}

static bool idteck_decoder_feed(idteck_codec *d, uint16_t val) {
    (void)d;
    (void)val;
    return false;
}

// data is the 8-byte frame to transmit, MSB first on air. For standard IDTECK
// the first four bytes are the fixed preamble and the last four are the card
// payload; the CLI layer is responsible for composing them.
static bool idteck_encode(const uint8_t *data, uint8_t *frame) {
    memcpy(frame, data, IDTECK_DATA_SIZE);
    return true;
}

static const uint8_t idteck_factory_data[IDTECK_DATA_SIZE] = {
    0x49, 0x44, 0x54, 0x4B,   // "IDTK" preamble (MSB first)
    0xDE, 0xAD, 0xBE, 0xEF,   // default card data
};

const protocol idteck = {
    .tag_type = TAG_TYPE_IDTECK,
    .data_size = IDTECK_DATA_SIZE,
    .alloc = (codec_alloc)idteck_alloc,
    .free = (codec_free)idteck_free,
    .get_data = (codec_get_data)idteck_get_data,
    .mod =
        {
            .modulation = LF_MODULATION_PSK,
            .coding = LF_PSK_1,
            .bit_cycles = 32,
            .sub_div_0 = 2,
            .frame_bits = IDTECK_BIT_COUNT,
        },
    .encode = idteck_encode,
    .factory_data = idteck_factory_data,
    .decoder =
        {
            .start = (decoder_start)idteck_decoder_start,
            .feed = (decoder_feed)idteck_decoder_feed,
        },
    .decode = idteck_decode,
};

// T5577 writer: block 0 holds the PSK1 RF/32 configuration, blocks 1-2 hold
// the 64-bit frame big-endian.
uint8_t idteck_t55xx_writer(uint8_t *uid, uint32_t *blks) {
    uint32_t hi = 0, lo = 0;
    for (int i = 0; i < 4; i++) hi = (hi << 8) | uid[i];
    for (int i = 4; i < 8; i++) lo = (lo << 8) | uid[i];
    blks[0] = T5577_IDTECK_CONFIG;
    blks[1] = hi;
    blks[2] = lo;
    return IDTECK_T55XX_BLOCK_COUNT;
}
