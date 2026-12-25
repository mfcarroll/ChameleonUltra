#include "bsp_time.h"
#include "bsp_wdt.h"
#include "lf_125khz_radio.h"
#include "lf_adc_stream.h"
#include "lf_fsk_demod.h"
#include "lf_reader_data.h"

static bool feed(void *demod, uint16_t sample, uint8_t *data) {
    return lf_fsk_demod_feed(demod, sample, data);
}

static void lost(void *demod) {
    lf_fsk_demod_break(demod);
}

bool lf_fsk_read(const protocol *p, uint8_t *data, uint32_t timeout_ms) {
    lf_fsk_demod_t demod;
    if (!lf_fsk_demod_start(&demod, p)) {
        lf_fsk_demod_stop(&demod);
        return false;
    }

    lf_adc_stream_t stream = {.demod = &demod, .feed = feed, .lost = lost};
    lf_adc_stream_start(&stream);
    start_lf_125khz_radio();

    bool found = false;
    autotimer *timer = bsp_obtain_timer(0);
    while (!found && NO_TIMEOUT_1MS(timer, timeout_ms)) {
        found = lf_adc_stream_poll(&stream, data);
        bsp_wdt_feed();
    }

    bsp_return_timer(timer);
    stop_lf_125khz_radio();
    lf_adc_stream_stop();
    lf_fsk_demod_stop(&demod);
    return found;
}
