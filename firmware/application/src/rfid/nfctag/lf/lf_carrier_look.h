#pragma once

// Measures the reader's carrier while this device emulates an LF card. It holds LF_MOD on and samples the ripple that the
// carrier leaves on LF_RSSI.
//
// Stop the PWM first. The functions busy-wait, leave LF_MOD low and turn LPCOMP off. is_lf_field_exists() turns it on
// again. They run in the LPCOMP and PWM handlers, or in the
// main loop with both of those masked. They borrow the SAADC and its buffers for the time of the call (lf_adc_borrow()).

#include <stdbool.h>
#include <stdint.h>

#include "utils/lf_carrier.h"

// The carriers that these functions measure. See the note at LF_CARRIER_SAADC_CC for 134.2 kHz.
#define LF_CARRIER_LOOK_HZ (125000u)

// A long look: about 5.4 ms with LF_MOD on, then about 3 ms of arithmetic. Returns false if the SAADC is in use or the
// capture didn't finish. Otherwise *r has the answer, and r->status says whether it is any good.
bool lf_carrier_look(lf_carrier_result_t *r);

// A short check, about 1.6 ms with LF_MOD on: whether the carrier is too far from learned_ppm10 to be the same reader
// (lf_carrier_differs()). Returns false if the SAADC is in use or the capture didn't finish.
bool lf_carrier_check(int32_t learned_ppm10, bool *differs);

// The answers of the last long looks since the start, newest first. Returns how many there are.
#define LF_CARRIER_LOG_N (8)
uint8_t lf_carrier_log(lf_carrier_result_t looks[LF_CARRIER_LOG_N]);
