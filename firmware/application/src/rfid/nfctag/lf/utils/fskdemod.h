#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define FSK_BITRATE_HID   (50)
#define FSK_BITRATE_IOPROX (64)
#define FSK_MAX_BITRATE   (128)

typedef struct {
    uint8_t bitrate; // carrier cycles per bit, 1 to FSK_MAX_BITRATE
    uint8_t c;
    bool dc_block;   // subtract a running DC baseline before Goertzel (off by default)
    bool dc_seen;    // running-baseline initialised
    float dc_run;    // IIR-tracked DC baseline
    float contrast;  // of the newest bit: 1 if it holds only one of the two subcarriers, 0 if it holds as much of both
    uint16_t samples[FSK_MAX_BITRATE];
    float goertzel_fc_8;   // for a 0, fc/8 unless fsk_set_divisors() changes it
    float goertzel_fc_10;  // for a 1, fc/10 unless fsk_set_divisors() changes it
} fsk_t;

extern bool fsk_feed(fsk_t *m, uint16_t sample, bool *bit);
extern fsk_t *fsk_alloc(uint8_t bitrate);
extern void fsk_free(fsk_t *m);
// Sets the subcarrier of a 0 and of a 1, in carrier cycles per subcarrier period. fsk_alloc() sets 8 and 10.
extern void fsk_set_divisors(fsk_t *m, uint8_t div_0, uint8_t div_1);

#ifdef __cplusplus
}
#endif
