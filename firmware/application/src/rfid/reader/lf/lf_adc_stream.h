#pragma once

#include <stdbool.h>
#include <stdint.h>

// Feeds a demodulator with the antenna's level, one ADC sample per carrier cycle. It reads the samples in the ADC
// driver's own two buffers, so it needs no memory for them. The caller must call lf_adc_stream_poll() at least once per
// batch of samples, every 16 ms, and one batch must take less time than that to demodulate.
typedef struct {
    void *demod;
    // Takes one sample. Returns true once it has a card, and writes the card to data.
    bool (*feed)(void *demod, uint16_t sample, uint8_t *data);
    // Tells the demodulator that an unknown number of samples is missing
    void (*lost)(void *demod);
    uint32_t batches;  // the number of the last batch that lf_adc_stream_poll() took
} lf_adc_stream_t;

// Starts the ADC. The field may be on or off. Only one stream can run at a time.
void lf_adc_stream_start(lf_adc_stream_t *s);
void lf_adc_stream_stop(void);

// Demodulates the newest batch, if there is one. Returns true once the demodulator has a card.
bool lf_adc_stream_poll(lf_adc_stream_t *s, uint8_t *data);
