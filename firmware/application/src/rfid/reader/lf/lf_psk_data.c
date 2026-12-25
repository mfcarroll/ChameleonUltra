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
// Take the strongest point, not the first one that reads. A weak point can give the same wrong card in every frame.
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
    lf_125khz_radio_saadc_phase_set(point);
    lf_psk_demod_start(stream->demod, p);
    lf_adc_stream_start(stream);
}

bool lf_psk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    lf_psk_demod_t demod;
    if (!lf_psk_demod_supports(p)) {
        return false;
    }

    lf_adc_stream_t stream = {.demod = &demod, .feed = feed, .lost = lost};
    start_lf_125khz_radio();
    bsp_delay_ms(FIELD_START_MS);

    bool found = false;
    autotimer *timer = bsp_obtain_timer(0);
    // The tag may have moved, or it may have come later. So half the time goes to a second choice of the point.
    for (uint8_t attempt = 1; !found && attempt <= 2; attempt++) {
        const uint32_t end_ms = timeout_ms * attempt / 2;
        uint8_t best_point = sample_points[0];
        uint32_t best_strength = 0;
        for (uint8_t i = 0; !found && i < POINT_COUNT; i++) {
            start_at(&stream, p, sample_points[i]);
            // A lost batch sets demod.samples back to 0
            while (!found && demod.samples < POINT_SAMPLES && NO_TIMEOUT_1MS(timer, end_ms)) {
                bsp_wdt_feed();
                found = lf_adc_stream_poll(&stream, data);
            }
            const uint32_t strength = lf_psk_demod_strength(&demod);
            if (strength > best_strength) {
                best_strength = strength;
                best_point = sample_points[i];
            }
        }
        if (!found) {
            start_at(&stream, p, best_point);
        }
        while (!found && NO_TIMEOUT_1MS(timer, end_ms)) {
            bsp_wdt_feed();
            found = lf_adc_stream_poll(&stream, data);
        }
    }

    bsp_return_timer(timer);
    stop_lf_125khz_radio();
    lf_adc_stream_stop();
    // Every other reader expects the default point
    lf_125khz_radio_saadc_phase_set(0);
    return found;
}
