#include <string.h>

#include "bsp_delay.h"
#include "bsp_time.h"
#include "bsp_wdt.h"
#include "lf_125khz_radio.h"
#include "lf_adc_stream.h"
#include "lf_psk_demod.h"
#include "lf_reader_data.h"

// The ADC takes one sample per carrier cycle, so it sees each fc/2 subcarrier period at two places. A tag counts the
// carrier's cycles, so these places stay the same for the whole read. If the signal crosses its middle there, the card
// can't be read. The points below, in 62.5 ns ticks, are 45 degrees of the subcarrier apart. One of them is always
// close enough to a peak to see 92 % of the subcarrier.
static const uint8_t sample_points[] = {24, 56, 88, 120};
#define POINT_COUNT (sizeof(sample_points) / sizeof(sample_points[0]))
// How many samples decide how strong a point is
#define POINT_SAMPLES (2048)
// The field and the tag need a few ms to start
#define FIELD_START_MS (5)

static bool feed(void *demod, uint16_t sample, uint8_t *data) {
    return lf_psk_demod_feed(demod, sample, data);
}

static void lost(void *demod) {
    lf_psk_demod_break(demod);
}

// Starts over at another sample point. The ADC loses count of the carrier cycles, and the field stays on.
static void start_at(lf_adc_stream_t *stream, const protocol *p, uint8_t point) {
    lf_adc_stream_stop();
    lf_125khz_radio_saadc_phase_set(sample_points[point]);
    lf_psk_demod_start(stream->demod, p);
    lf_adc_stream_start(stream);
}

// Measures how strong the card is at every point. Returns false if the time ends first.
static bool measure_points(lf_adc_stream_t *stream, const protocol *p, autotimer *timer, uint32_t end_ms,
                           uint32_t *strength) {
    const lf_psk_demod_t *demod = stream->demod;
    uint8_t unused[LF_PROTOCOL_DATA_MAX];
    for (uint8_t i = 0; i < POINT_COUNT; i++) {
        start_at(stream, p, i);
        // A lost batch sets demod->samples back to 0
        while (demod->samples < POINT_SAMPLES) {
            if (!NO_TIMEOUT_1MS(timer, end_ms)) {
                return false;
            }
            bsp_wdt_feed();
            lf_adc_stream_poll(stream, unused);
        }
        strength[i] = lf_psk_demod_strength(demod);
    }
    return true;
}

bool lf_psk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    lf_psk_demod_t demod;
    if (!lf_psk_demod_supports(p)) {
        return false;
    }

    lf_adc_stream_t stream = {.demod = &demod, .feed = feed, .lost = lost};
    start_lf_125khz_radio();
    bsp_delay_ms(FIELD_START_MS);

    bool have_card = false;
    bool found = false;
    uint8_t point = 0;
    bool have_last = false;
    uint8_t last[LF_PROTOCOL_DATA_MAX];
    uint32_t strength[POINT_COUNT];
    autotimer *timer = bsp_obtain_timer(0);
    // At a weak point, every frame can decode to the same wrong card, so equal frames prove nothing there. A point may be
    // weak because the card came after it was chosen. So measure again with the card present, and accept the card only
    // if one of these is true:
    // - Its point is still about as strong as the best one.
    // - The next choice of a point gives the same card. A card with its own clock needs this, because its strongest point
    //   keeps moving.
    while (!found && measure_points(&stream, p, timer, timeout_ms, strength)) {
        uint8_t best = 0;
        for (uint8_t i = 1; i < POINT_COUNT; i++) {
            best = strength[i] > strength[best] ? i : best;
        }
        if (have_card && strength[point] >= strength[best] / 4 * 3) {
            found = true;
            break;
        }
        // If no card comes in half the time, measure again, because the card may have moved
        have_card = false;
        point = best;
        start_at(&stream, p, point);
        const uint32_t read_end_ms = timer->time + timeout_ms / 2;
        while (!have_card && NO_TIMEOUT_1MS(timer, read_end_ms) && NO_TIMEOUT_1MS(timer, timeout_ms)) {
            bsp_wdt_feed();
            have_card = lf_adc_stream_poll(&stream, data);
        }
        if (have_card) {
            found = have_last && memcmp(data, last, p->data_size) == 0;
            memcpy(last, data, p->data_size);
            have_last = true;
        }
    }

    bsp_return_timer(timer);
    stop_lf_125khz_radio();
    lf_adc_stream_stop();
    // Every other reader expects the default point
    lf_125khz_radio_saadc_phase_set(0);
    return found;
}
